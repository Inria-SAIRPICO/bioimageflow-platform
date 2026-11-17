"""Tests for workflow CRUD endpoints."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import contextmanager
import json
import shutil
from pathlib import Path
import threading
from typing import Any
import zipfile
from uuid import uuid4
from types import SimpleNamespace

import httpx
import pytest
from unittest.mock import MagicMock

from bioimageflow_server.app import create_app
from bioimageflow_server.models.graph import GraphState
from bioimageflow_server.models.tools import AppConfig
from bioimageflow_server.models.workflow import WorkflowCreate
from bioimageflow_server.routers.execution import (
    get_workflow_draft_service as execution_get_workflow_draft_service,
)
from bioimageflow_server.routers.workflow_drafts import (
    get_workflow_draft_service as drafts_get_workflow_draft_service,
)
from bioimageflow_server.routers.workflows import get_execution_registry, get_execution_coordinator
from bioimageflow_server.services import workflow_draft as workflow_draft_service
from bioimageflow_server.services.execution import ExecutionManager, NullEventBus
from bioimageflow_server.models.execution import ExecutionContext
from bioimageflow_server.models.execution_runtime import ExecutionSnapshot
from bioimageflow_server.services.execution_registry import ExecutionRegistry
from bioimageflow_server.services.execution_runtime import ExecutionCoordinator
from bioimageflow_server.services.distributed_execution_integration import LocalExecutionManagerAdapter
from bioimageflow_server.services.nested_workflow_snapshot import (
    NestedWorkflowSnapshotService,
    RootWorkflowSnapshotMove,
)
from bioimageflow_server.services.tool_registry import ToolRegistryService
from bioimageflow_server.services.workflow_store import WorkflowStoreService
from bioimageflow_server.services.workflow_exports import (
    FolderExport,
    PreparedDownload,
    WorkflowExportError,
)
from tests.graph_factory import graph_document, graph_state

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class _ExecutionManager:
    def __init__(self, *, is_running: bool = False) -> None:
        self.is_running = is_running


class _FakeArchiveAdapter:
    def __init__(self, library: dict | None = None) -> None:
        self.library = library or _library_graph()
        self.export_calls: list[tuple[dict[str, Any], Path]] = []
        self.import_payload: bytes | None = None
        self.extract_to: Path | None = None

    def export_archive(
        self,
        workflow: dict[str, Any],
        archive_path: Path,
        *,
        storage_path: Path,
    ) -> None:
        assert storage_path.name == "results"
        self.export_calls.append((workflow, archive_path))
        archive_path.write_bytes(b"fake zip")

    def read_archive(
        self,
        archive_path: Path,
        *,
        extract_to: Path | None = None,
        storage_path: Path,
    ) -> dict:
        assert storage_path.name == "results"
        self.import_payload = archive_path.read_bytes()
        self.extract_to = extract_to
        if extract_to is not None:
            extract_to.mkdir(parents=True, exist_ok=True)
        return self.library


def _library_graph(*, nodes: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {
        "schema_version": 2,
        "name": "imported",
        "display_name": "Imported",
        "interface": {"inputs": [], "outputs": []},
        "nodes": nodes or [],
        "edges": [],
        "config": {"engine": "direct", "execution": "parallel"},
    }


class _ConnectionManager:
    def __init__(self) -> None:
        self.workflow_tree_events: list[dict[str, str | int | None]] = []
        self.workflow_tree_paths: list[str | None] = []
        self.active_workflow_events: list[dict[str, str]] = []
        self.workflow_draft_events: list[dict[str, str | int | bool]] = []

    def publish_workflow_draft_changed(
        self,
        workflow_id: str,
        draft_revision: int,
        updated_by: str,
        updated_at: str,
        dirty_against_saved: bool,
    ) -> None:
        self.workflow_draft_events.append({
            "workflow_id": workflow_id,
            "draft_revision": draft_revision,
            "updated_by": updated_by,
            "updated_at": updated_at,
            "dirty_against_saved": dirty_against_saved,
        })

    def publish_workflow_tree_changed(
        self,
        *,
        action: str,
        workflow_id: str | None = None,
        identity_generation: int | None = None,
        relative_path: str | None = None,
    ) -> None:
        self.workflow_tree_paths.append(relative_path)
        self.workflow_tree_events.append(
            {
                "action": action,
                "workflow_id": workflow_id,
                "identity_generation": identity_generation,
            }
        )

    def publish_active_workflow_changed(
        self,
        *,
        workflow_id: str,
        updated_by: str,
    ) -> None:
        self.active_workflow_events.append({"workflow_id": workflow_id, "updated_by": updated_by})


async def _client(
    tmp_path: Path,
    *,
    is_running: bool = False,
    archive_adapter: _FakeArchiveAdapter | None = None,
    connection_manager: _ConnectionManager | None = None,
    deployment_mode: str = "desktop",
    execution_registry: Any | None = None,
    execution_coordinator: ExecutionCoordinator | None = None,
    execution_manager: ExecutionManager | None = None,
) -> AsyncIterator[httpx.AsyncClient]:
    registry = ToolRegistryService()
    store = WorkflowStoreService(
        root_dir=tmp_path / "workflows",
        tool_registry=registry,
        archive_adapter=archive_adapter,
    )
    app = create_app(
        AppConfig(
            tool_registry=registry,
            workflow_store=store,
            execution_manager=execution_manager or _ExecutionManager(is_running=is_running),
            storage_path=tmp_path / "bif_data",
            connection_manager=connection_manager,  # type: ignore[arg-type]
            deployment_mode=deployment_mode,
        )
    )
    if execution_registry is not None:
        app.dependency_overrides[get_execution_registry] = lambda: execution_registry
    if execution_coordinator is not None:
        app.dependency_overrides[get_execution_coordinator] = lambda: execution_coordinator
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


@pytest.fixture
async def client(tmp_path: Path) -> AsyncIterator[httpx.AsyncClient]:
    async for ac in _client(tmp_path):
        yield ac


@pytest.fixture
async def locked_client(tmp_path: Path) -> AsyncIterator[httpx.AsyncClient]:
    async for ac in _client(tmp_path, is_running=True):
        yield ac


async def _create_workflow(
    client: httpx.AsyncClient,
    identities: dict[str, str],
    *,
    body: dict[str, Any],
) -> httpx.Response:
    response = await client.post("/api/v1/workflows", json=body)
    if response.status_code == 201:
        identities[body["name"]] = response.json()["id"]
    return response


async def test_create_list_get_save_delete(client: httpx.AsyncClient) -> None:
    workflow_ids: dict[str, str] = {}
    create = await _create_workflow(client, workflow_ids, body={"name": "wf", "display_name": "Workflow"})
    assert create.status_code == 201
    assert create.json()["name"] == workflow_ids["wf"]
    assert create.json()["relative_path"] == "wf"
    assert create.json()["results_path"].endswith("/workflows/wf/results")
    assert create.json()["identity_generation"] == 1

    listing = await client.get("/api/v1/workflows")
    assert listing.status_code == 200
    assert [item["name"] for item in listing.json()] == [workflow_ids["wf"]]
    assert listing.json()[0]["identity_generation"] == 1

    graph = graph_document(
        name="wf",
        display_name="Workflow",
        nodes=[
            {
                "type": "tool",
                "id": "bad",
                "name": "Bad",
                "tool_name": "MissingTool",
                "position": [1, 2],
                "parameters": {"value": 1},
            }
        ],
    )
    save = await client.put(f"/api/v1/workflows/{workflow_ids['wf']}", json={"graph": graph})
    assert save.status_code == 200

    loaded = await client.get(f"/api/v1/workflows/{workflow_ids['wf']}")
    assert loaded.status_code == 200
    assert loaded.json()["info"]["name"] == workflow_ids["wf"]
    assert loaded.json()["graph"]["nodes"][0]["id"] == "bad"
    assert loaded.json()["graph"]["nodes"][0]["tool_name"] == "MissingTool"
    assert loaded.json()["graph"]["nodes"][0]["position"] == [1.0, 2.0]
    assert loaded.json()["graph"]["nodes"][0]["parameters"] == {"value": 1}
    assert loaded.json()["missing_packages"] == []
    assert [item["node_id"] for item in loaded.json()["missing_tools"]] == ["bad"]

    deleted = await client.delete(f"/api/v1/workflows/{workflow_ids['wf']}")
    assert deleted.status_code == 200
    assert deleted.json() == {"deleted": True, "identity_generation": 2}


async def test_creation_rejects_changed_workspace_or_missing_selected_folder(
    client: httpx.AsyncClient, tmp_path: Path,
) -> None:
    switched = await client.post("/api/v1/workflows", json={
        "name": "wrong-workspace", "expected_workspace_path": str(tmp_path / "elsewhere"),
    })
    assert switched.status_code == 409
    assert switched.json()["error"] == "workflow_destination_changed"
    missing = await client.post("/api/v1/workflows", json={
        "name": "missing/child", "expected_workspace_path": str(tmp_path),
        "expected_parent_path": "missing",
    })
    assert missing.status_code == 409
    assert missing.json()["error"] == "workflow_destination_changed"
    assert not (tmp_path / "workflows" / "wrong-workspace").exists()
    assert not (tmp_path / "workflows" / "missing").exists()


async def test_created_workflow_reports_the_canonical_workspace_owner(tmp_path: Path) -> None:
    actual = tmp_path / "actual"
    actual.mkdir()
    alias = tmp_path / "workspace-alias"
    alias.symlink_to(actual, target_is_directory=True)
    registry = ToolRegistryService()
    store = WorkflowStoreService(alias / "workflows", registry)
    store.root_dir.mkdir()
    app = create_app(AppConfig(
        workflow_store=store, tool_registry=registry,
        execution_manager=_ExecutionManager(), disable_hot_reload=True,
    ))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        workspace = (await client.get("/api/v1/workspace")).json()["workspace_path"]
        created = await client.post("/api/v1/workflows", json={
            "name": "workflow", "expected_workspace_path": workspace, "expected_parent_path": "",
        })
        assert created.status_code == 201
        assert created.json()["workspace_path"] == workspace == str(actual.resolve())
        status = (await client.get("/api/v1/workflows/format-status")).json()
        assert status["workspace_path"] == workspace


async def test_workspace_header_rejects_a_cloned_uuid_from_another_owner(
    client: httpx.AsyncClient, tmp_path: Path,
) -> None:
    created = await client.post("/api/v1/workflows", json={"name": "workflow"})
    workflow_id = created.json()["id"]
    before = (await client.get(f"/api/v1/workflows/{workflow_id}")).json()
    refused = await client.put(
        f"/api/v1/workflows/{workflow_id}",
        headers={"X-BioImageFlow-Workspace": str(tmp_path / "cloned-workspace")},
        json={"graph": {**before["graph"], "display_name": "Wrong owner"}},
    )
    assert refused.status_code == 409
    assert refused.json()["error"] == "workflow_workspace_conflict"
    assert (await client.get(f"/api/v1/workflows/{workflow_id}")).json() == before


async def test_pending_draft_keeps_its_request_workspace_across_a_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    first, second = tmp_path / "first", tmp_path / "second"
    registry = ToolRegistryService()
    app = create_app(AppConfig(
        workspace_path=first, tool_registry=registry,
        execution_manager=_ExecutionManager(), disable_hot_reload=True,
    ))
    entered, release = threading.Event(), threading.Event()
    original_validate = workflow_draft_service.WorkflowDraftService._validate

    def held_validate(service, store, workflow_id, graph):
        if graph.display_name == "Queued in first workspace":
            entered.set()
            assert release.wait(timeout=3)
        return original_validate(service, store, workflow_id, graph)

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        created = await client.post("/api/v1/workflows", json={"name": "workflow"})
        workflow_id = created.json()["id"]
        saved = (await client.get(f"/api/v1/workflows/{workflow_id}")).json()
        clone = second / "workflows" / "workflow" / "workflow.json"
        clone.parent.mkdir(parents=True)
        clone.write_bytes((first / "workflows" / "workflow" / "workflow.json").read_bytes())
        monkeypatch.setattr(workflow_draft_service.WorkflowDraftService, "_validate", held_validate)
        pending = asyncio.create_task(client.put(
            f"/api/v1/workflow-drafts/{workflow_id}",
            headers={"X-BioImageFlow-Workspace": str(first)},
            json={"expected_revision": 0, "graph": {**saved["graph"], "display_name": "Queued in first workspace"}},
        ))
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            switched = await client.patch("/api/v1/workspace", json={"workspace_path": str(second)})
            assert switched.status_code == 200
        finally:
            release.set()
            response = await asyncio.wait_for(pending, timeout=3)
        assert response.status_code == 200, response.text
        assert response.json()["graph"]["display_name"] == "Queued in first workspace"
        assert json.loads((first / "workflows/workflow/.bioimageflow/draft.json").read_text())["graph"]["display_name"] == "Queued in first workspace"
        assert not (clone.parent / ".bioimageflow/draft.json").exists()
        stale = await client.put(
            f"/api/v1/workflow-drafts/{workflow_id}",
            headers={"X-BioImageFlow-Workspace": str(first)},
            json={"expected_revision": 0, "graph": saved["graph"]},
        )
        assert stale.status_code == 409
        assert stale.json()["error"] == "workflow_workspace_conflict"


async def test_folder_move_preserves_dirty_draft_and_private_editor_revisions(
    client: httpx.AsyncClient,
) -> None:
    created = await client.post("/api/v1/workflows", json={"name": "project/workflow"})
    workflow_id = created.json()["id"]
    saved = (await client.get(f"/api/v1/workflows/{workflow_id}")).json()
    pending = await client.put(f"/api/v1/workflow-drafts/{workflow_id}", json={
        "expected_revision": 0,
        "graph": {**saved["graph"], "display_name": "Unsaved root"},
    })
    assert pending.status_code == 200
    private = await client.post("/api/v1/nested-workflow-snapshots/open", json={
        "owner": {"kind": "root", "canvas_id": f"workflow:{workflow_id}", "workflow_id": workflow_id},
        "parent_node_id": "child", "graph": graph_document(name="private"),
    })
    assert private.status_code == 201
    session_id = private.json()["session_id"]
    changed = await client.put(f"/api/v1/nested-workflow-snapshots/{session_id}", json={
        "expected_revision": private.json()["snapshot_revision"],
        "graph": graph_document(name="private", display_name="Unsaved private edit"),
    })
    assert changed.status_code == 200

    moved = await client.patch("/api/v1/workflows/folders/project", json={"new_path": "archive"})

    assert moved.status_code == 200, moved.text
    reopened = (await client.get(f"/api/v1/workflows/{workflow_id}")).json()
    assert reopened["info"]["id"] == workflow_id
    assert reopened["info"]["relative_path"] == "archive/workflow"
    assert reopened["info"]["identity_generation"] == created.json()["identity_generation"]
    assert reopened["graph"] == saved["graph"]
    assert reopened["artifact_hash"] == saved["artifact_hash"]
    assert (await client.get(f"/api/v1/workflow-drafts/{workflow_id}")).json() == pending.json()
    assert (await client.get(f"/api/v1/nested-workflow-snapshots/{session_id}")).json() == changed.json()


async def test_active_managed_run_prevents_directory_moves_and_deletion(tmp_path: Path) -> None:
    owners: list[Any] = []
    registry = SimpleNamespace(non_terminal=lambda: owners)
    async for client in _client(tmp_path, execution_registry=registry):
        created = await client.post("/api/v1/workflows", json={"name": "project/workflow"})
        workflow_id = created.json()["id"]
        owners.append(SimpleNamespace(execution_id="held-managed-run", workflow_id=workflow_id))
        move = await client.patch(f"/api/v1/workflows/{workflow_id}", json={"action": "update", "folder": "archive"})
        folder = await client.patch("/api/v1/workflows/folders/project", json={"new_path": "archive"})
        delete = await client.delete(f"/api/v1/workflows/{workflow_id}")
        assert move.status_code == folder.status_code == delete.status_code == 423
        assert move.json()["error"] == "workflow_storage_locked"
        assert (await client.get(f"/api/v1/workflows/{workflow_id}")).json()["info"]["relative_path"] == "project/workflow"
        assert (tmp_path / "workflows/project/workflow/workflow.json").is_file()
        assert not (tmp_path / "workflows/archive").exists()


@pytest.mark.parametrize("active_owner", ["local", "managed"])
async def test_identity_copy_resolution_refuses_active_storage_owner(
    tmp_path: Path, active_owner: str,
) -> None:
    store = WorkflowStoreService(tmp_path / "workflows", ToolRegistryService())
    created = store.create_workflow(WorkflowCreate(name="original"))
    shutil.copytree(store.workflow_dir(created.id), store.root_dir / "copy")
    conflict = store.workflow_format_status().identity_conflicts[0]
    copied = next(item for item in conflict.copies if item.relative_path == "copy")
    before = (store.root_dir / "copy" / "workflow.json").read_bytes()
    owners = ([SimpleNamespace(execution_id="held-managed", workflow_id=created.id)]
              if active_owner == "managed" else [])
    async for client in _client(
        tmp_path, is_running=active_owner == "local",
        execution_registry=SimpleNamespace(non_terminal=lambda: owners),
    ):
        response = await client.post("/api/v1/workflows/identity-copies/resolve", json={
            "relative_path": copied.relative_path, "expected_workflow_id": created.id,
            "expected_document_hash": copied.document_hash,
        })
    assert response.status_code == 423
    assert (store.root_dir / "copy" / "workflow.json").read_bytes() == before
    assert store.workflow_format_status().identity_conflicts


@pytest.mark.parametrize("operation", ["copy", "move", "folder_move", "delete", "folder_delete"])
async def test_storage_mutation_refreshes_completed_local_owner_before_veto(
    tmp_path: Path, operation: str,
) -> None:
    tools = ToolRegistryService()
    store = WorkflowStoreService(tmp_path / "workflows", tools)
    created = store.create_workflow(WorkflowCreate(name="project/original"))
    manager = ExecutionManager(NullEventBus(), tools)
    context = ExecutionContext(
        execution_id=f"run_{uuid4().hex}", workflow_id=created.id, draft_revision=4,
    )
    manager._retained_statuses[context.execution_id] = "running"
    registry = ExecutionRegistry(tmp_path)
    coordinator = ExecutionCoordinator(
        registry, reconnector=lambda snapshot: pytest.fail("Must not reconnect"),
        capability_provider=lambda: {}, poll_interval=3600,
    )
    await coordinator.register(
        ExecutionSnapshot(
            execution_id=context.execution_id, workflow_id=created.id,
            backend="direct", target_id="local", state="running",
        ),
        LocalExecutionManagerAdapter(manager, context, asyncio.get_running_loop(), tmp_path / "bundle"),
    )
    # Stop the background poll deterministically, then finish the local run.
    # A successful mutation must observe its adapter, not wait for a timer.
    await coordinator.close()
    manager._retained_statuses[context.execution_id] = "succeeded"
    assert registry.get(context.execution_id).state == "running"

    if operation == "copy":
        shutil.copytree(store.workflow_dir(created.id), store.root_dir / "copy")
        conflict = store.workflow_format_status().identity_conflicts[0]
        copied = next(item for item in conflict.copies if item.relative_path == "copy")
    async for client in _client(
        tmp_path, execution_registry=registry, execution_coordinator=coordinator,
        execution_manager=manager,
    ):
        if operation == "copy":
            response = await client.post("/api/v1/workflows/identity-copies/resolve", json={
                "relative_path": copied.relative_path, "expected_workflow_id": created.id,
                "expected_document_hash": copied.document_hash,
            })
        elif operation == "move":
            response = await client.patch(f"/api/v1/workflows/{created.id}", json={
                "action": "update", "folder": "archive",
            })
        elif operation == "folder_move":
            response = await client.patch("/api/v1/workflows/folders/project", json={"new_path": "archive"})
        elif operation == "delete":
            response = await client.delete(f"/api/v1/workflows/{created.id}")
        else:
            response = await client.request("DELETE", "/api/v1/workflows/folders/project", json={"policy": "delete_children"})
    assert response.status_code in {200, 204}, response.text
    assert registry.get(context.execution_id).state == "succeeded"
    assert registry.non_terminal() == []


async def test_identity_copy_resolution_fences_workspace_and_publishes_new_uuid(tmp_path: Path) -> None:
    store = WorkflowStoreService(tmp_path / "workflows", ToolRegistryService())
    created = store.create_workflow(WorkflowCreate(name="original"))
    shutil.copytree(store.workflow_dir(created.id), store.root_dir / "copy")
    copied = next(item for item in store.workflow_format_status().identity_conflicts[0].copies
                  if item.relative_path == "copy")
    body = {"relative_path": copied.relative_path, "expected_workflow_id": created.id,
            "expected_document_hash": copied.document_hash}
    before = (store.root_dir / "copy" / "workflow.json").read_bytes()
    manager = _ConnectionManager()
    async for client in _client(tmp_path, connection_manager=manager):
        refused = await client.post("/api/v1/workflows/identity-copies/resolve", json=body,
                                   headers={"X-BioImageFlow-Workspace": str(tmp_path / "other")})
        assert refused.status_code == 409
        assert refused.json()["error"] == "workflow_workspace_conflict"
        stale = await client.post("/api/v1/workflows/identity-copies/resolve",
                                  json={**body, "expected_document_hash": "sha256:" + "0" * 64})
        assert stale.status_code == 409
        assert (store.root_dir / "copy" / "workflow.json").read_bytes() == before
        resolved = await client.post("/api/v1/workflows/identity-copies/resolve", json=body,
                                    headers={"X-BioImageFlow-Workspace": str(tmp_path.resolve())})
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["id"] != created.id
    assert resolved.json()["relative_path"] == "copy"
    assert manager.workflow_tree_events[-1]["workflow_id"] == resolved.json()["id"]
    assert manager.workflow_tree_paths[-1] == "copy"
    assert store.get_workflow(created.id).info.relative_path == "original"


async def test_pending_copy_resolution_keeps_its_workspace_registry_after_switch(tmp_path: Path) -> None:
    from bioimageflow_server.models.execution_runtime import ExecutionSnapshot
    from bioimageflow_server.models.settings import Settings
    from bioimageflow_server.services.execution_registry import ExecutionRegistry

    workspace_a, workspace_b = tmp_path / "a", tmp_path / "b"
    store = WorkflowStoreService(workspace_a / "workflows", ToolRegistryService())
    created = store.create_workflow(WorkflowCreate(name="original"))
    shutil.copytree(store.workflow_dir(created.id), store.root_dir / "copy")
    shutil.copytree(workspace_a, workspace_b)
    copied = next(item for item in store.workflow_format_status().identity_conflicts[0].copies
                  if item.relative_path == "copy")
    ExecutionRegistry(workspace_a).save(ExecutionSnapshot(
        execution_id="held-owner-a", workflow_id=created.id,
        backend="direct", target_id="local", state="running",
    ))
    settings = Settings(deployment_mode="desktop", workspace_path=str(workspace_a))
    app = create_app(AppConfig(
        settings=settings, tool_registry=ToolRegistryService(), disable_hot_reload=True,
        execution_profile_store=MagicMock(),
    ))
    actual_registry = app.dependency_overrides[get_execution_registry]()

    async def switch_after_request_binding() -> Any:
        assert actual_registry.root == workspace_a / ".bioimageflow" / "executions"
        settings.workspace_path = str(workspace_b)
        return actual_registry

    app.dependency_overrides[get_execution_registry] = switch_after_request_binding
    before = (store.root_dir / "copy" / "workflow.json").read_bytes()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/api/v1/workflows/identity-copies/resolve", json={
            "relative_path": "copy", "expected_workflow_id": created.id,
            "expected_document_hash": copied.document_hash,
        }, headers={"X-BioImageFlow-Workspace": str(workspace_a)})
    assert settings.workspace_path == str(workspace_b)
    assert response.status_code == 423, response.text
    assert response.json()["error"] == "workflow_storage_locked"
    assert response.json()["details"]["execution_ids"] == ["held-owner-a"]
    assert (store.root_dir / "copy" / "workflow.json").read_bytes() == before
    assert (workspace_b / "workflows" / "copy" / "workflow.json").read_bytes() == before


@pytest.mark.parametrize("missing", ["manifest", "python", "legacy"])
@pytest.mark.parametrize("nested", [False, True])
async def test_open_workflow_reports_missing_owned_source(
    client: httpx.AsyncClient,
    tmp_path: Path,
    missing: str,
    nested: bool,
) -> None:
    workflow_ids: dict[str, str] = {}
    created = await _create_workflow(client, workflow_ids, body={"name": "folder/wf"})
    assert created.status_code == 201
    workflow_dir = tmp_path / "workflows/folder/wf"
    document_path = workflow_dir / "workflow.json"
    document = json.loads(document_path.read_text())
    graph = graph_document(
        nodes=[
            {
                "type": "tool",
                "id": "custom",
                "name": "Custom",
                "tool_name": "Custom",
                "tool_class": "Custom",
                "tool_module": "custom",
                "source_module": "owned_custom",
                "position": [0, 0],
                "parameters": {},
            }
        ]
    )
    if nested:
        graph = graph_document(
            nodes=[
                {
                    "type": "workflow",
                    "id": "child",
                    "name": "Child",
                    "position": [0, 0],
                    "workflow": graph,
                    "bindings": {},
                }
            ]
        )
    document["graph"] = graph
    document["owned_source_ids"] = ["owned_custom"]
    document_path.write_text(json.dumps(document))
    manifest = {"id": "owned_custom", "module": "custom", "filename": "custom.py"}
    source_dir = workflow_dir / "tools/owned_custom"
    if missing == "python":
        source_dir.mkdir()
        (source_dir / "module.json").write_text(json.dumps(manifest))
    legacy_path = workflow_dir / ".bioimageflow/dependencies/owned_custom/source.json"
    if missing == "legacy":
        legacy_path.parent.mkdir(parents=True)
        legacy_path.write_text(json.dumps({**manifest, "source": "# Custom tool source\n"}))

    listing = await client.get("/api/v1/workflows")
    assert listing.status_code == 200
    assert listing.json()[0]["id"] == workflow_ids["folder/wf"]
    response = await client.get(f"/api/v1/workflows/{workflow_ids['folder/wf']}")

    assert response.status_code == 409
    body = response.json()
    assert body["error"] == "workflow_source_missing"
    assert "workflow exists" in body["detail"]
    assert "owned_custom" in body["detail"]
    filename = "custom.py" if missing == "python" else "module.json"
    assert f"tools/owned_custom/{filename}" in body["detail"]
    assert str(tmp_path) not in body["detail"]
    assert "reimport" in body["detail"].lower()
    assert ("unsupported older storage format" in body["detail"]) == (missing == "legacy")
    assert document_path.read_text() == json.dumps(document)
    if missing == "legacy":
        assert ".bioimageflow/dependencies/owned_custom/source.json" in body["detail"]
        assert not source_dir.exists()
        # Manual conversion preserves the source ID and graph and extracts source text.
        record = json.loads(legacy_path.read_text())
        source_dir.mkdir()
        (source_dir / record["filename"]).write_text(record.pop("source"))
        (source_dir / "module.json").write_text(json.dumps(record))
        reopened = await client.get(f"/api/v1/workflows/{workflow_ids['folder/wf']}")
        assert reopened.status_code == 200
        assert reopened.json()["graph"] == graph


async def test_open_unknown_workflow_remains_not_found(client: httpx.AsyncClient) -> None:
    response = await client.get(f"/api/v1/workflows/{uuid4()}")
    assert response.status_code == 404
    assert response.json()["error"] == "not_found"
    assert response.json()["detail"] == "Workflow not found"


async def test_reveal_latest_outputs_opens_the_workflow_projection(
    client: httpx.AsyncClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow_ids: dict[str, str] = {}
    reveal = MagicMock()
    monkeypatch.setattr(
        "bioimageflow_server.routers.workflows.reveal_in_file_browser",
        reveal,
    )
    created = await _create_workflow(client, workflow_ids, body={"name": "folder/wf"})
    assert created.status_code == 201

    response = await client.post(f"/api/v1/workflows/{workflow_ids['folder/wf']}/outputs/latest/reveal")

    assert response.status_code == 200, response.text
    expected = tmp_path / "workflows" / "folder" / "wf" / "results" / "outputs" / "latest"
    assert response.json()["path"] == str(expected)
    assert expected.is_dir()
    reveal.assert_called_once_with(str(expected))


async def test_format_status_reports_hidden_invalid_workflows(
    client: httpx.AsyncClient, tmp_path: Path
) -> None:
    invalid = tmp_path / "workflows" / "broken" / "workflow.json"
    invalid.parent.mkdir(parents=True)
    invalid.write_text('{"not": "a workflow"}', encoding="utf-8")

    response = await client.get("/api/v1/workflows/format-status")

    assert response.status_code == 200
    assert response.json()["notices"][0]["workflow_id"] == "broken"
    assert response.json()["notices"][0]["status"] == "error"


async def test_format_preview_defers_without_writes_then_confirmation_updates(
    client: httpx.AsyncClient,
    tmp_path: Path,
) -> None:
    workflow_ids: dict[str, str] = {}
    created = await _create_workflow(client, workflow_ids, body={"name": "pending"})
    assert created.status_code == 201
    workflow_path = tmp_path / "workflows/pending/workflow.json"
    draft = (await client.get(f"/api/v1/workflow-drafts/{workflow_ids['pending']}")).json()
    saved_draft = await client.put(
        f"/api/v1/workflow-drafts/{workflow_ids['pending']}",
        json={
            "graph": draft["graph"],
            "expected_revision": draft["draft_revision"],
            "updated_by": "frontend",
        },
    )
    assert saved_draft.status_code == 200
    draft_path = tmp_path / "workflows/pending/.bioimageflow/draft.json"
    raw = json.loads(workflow_path.read_text())
    raw["graph"]["schema_version"] = 1
    workflow_path.write_text(json.dumps(raw))
    raw_draft = json.loads(draft_path.read_text())
    raw_draft["graph"]["schema_version"] = 1
    draft_path.write_text(json.dumps(raw_draft))
    originals = {
        workflow_path: workflow_path.read_bytes(),
        draft_path: draft_path.read_bytes(),
    }

    preview = await client.get("/api/v1/workflows/format-status")

    assert preview.status_code == 200
    plan_id = preview.json()["pending_plan_id"]
    assert plan_id.startswith("sha256:")
    assert preview.json()["notices"][0]["status"] == "pending"
    assert {path: path.read_bytes() for path in originals} == originals
    assert (await client.get("/api/v1/workflows")).json() == []
    unavailable = await client.get(f"/api/v1/workflows/{workflow_ids['pending']}")
    assert unavailable.status_code == 409
    assert unavailable.json()["error"] == "workflow_format_update_required"
    unavailable_draft = await client.get(f"/api/v1/workflow-drafts/{workflow_ids['pending']}")
    assert unavailable_draft.status_code == 409
    assert unavailable_draft.json()["error"] == "workflow_format_update_required"
    blocked_draft_save = await client.put(
        f"/api/v1/workflow-drafts/{workflow_ids['pending']}",
        json={
            "graph": raw_draft["graph"],
            "expected_revision": raw_draft["draft_revision"],
            "updated_by": "frontend",
        },
    )
    assert blocked_draft_save.status_code == 409
    blocked_saved_save = await client.put(
        f"/api/v1/workflows/{workflow_ids['pending']}",
        json={"graph": raw["graph"]},
    )
    assert blocked_saved_save.status_code == 409

    applied = await client.post(
        "/api/v1/workflows/format-migrations/apply",
        json={"pending_plan_id": plan_id},
    )

    assert applied.status_code == 200, applied.text
    assert applied.json()["pending_plan_id"] is None
    [notice] = applied.json()["notices"]
    assert notice["status"] == "migrated"
    assert notice["backup_paths"]
    assert {Path(path).read_bytes() for path in notice["backup_paths"]} == set(originals.values())
    assert json.loads(workflow_path.read_text())["graph"]["schema_version"] == 2
    assert json.loads(draft_path.read_text())["graph"]["schema_version"] == 2
    assert [workflow["id"] for workflow in (await client.get("/api/v1/workflows")).json()] == [
        workflow_ids["pending"]
    ]


async def test_format_apply_rejects_stale_preview(
    client: httpx.AsyncClient,
    tmp_path: Path,
) -> None:
    workflow_ids: dict[str, str] = {}
    assert (await _create_workflow(client, workflow_ids, body={"name": "pending"})).status_code == 201
    workflow_path = tmp_path / "workflows/pending/workflow.json"
    raw = json.loads(workflow_path.read_text())
    raw["graph"]["schema_version"] = 1
    workflow_path.write_text(json.dumps(raw))
    plan_id = (await client.get("/api/v1/workflows/format-status")).json()["pending_plan_id"]
    original = workflow_path.read_bytes()
    raw["graph"]["display_name"] = "Changed after preview"
    workflow_path.write_text(json.dumps(raw))

    stale = await client.post(
        "/api/v1/workflows/format-migrations/apply",
        json={"pending_plan_id": plan_id},
    )

    assert stale.status_code == 409
    assert stale.json()["error"] == "workflow_format_plan_stale"
    assert workflow_path.read_bytes() != original
    backup_root = tmp_path / ".bioimageflow/backups/workflow-format"
    assert not backup_root.exists()


async def test_empty_folder_promotion_needs_no_move_journal(
    client: httpx.AsyncClient,
) -> None:
    created = await client.post(
        "/api/v1/workflows/folders",
        json={"path": "empty"},
    )
    assert created.status_code == 201

    deleted = await client.request(
        "DELETE",
        "/api/v1/workflows/folders/empty",
        json={"policy": "move_children_up"},
    )

    assert deleted.status_code == 200
    assert deleted.json() == {"deleted": True}
    tree = await client.get("/api/v1/workflows/tree")
    assert all(folder["path"] != "empty" for folder in tree.json()["folders"])


async def test_delete_workflow_removes_its_retained_nested_snapshot_tree(
    client: httpx.AsyncClient,
) -> None:
    workflow_ids: dict[str, str] = {}
    created = await _create_workflow(client, workflow_ids, body={"name": "wf", "display_name": "Workflow"})
    assert created.status_code == 201
    parent = await client.post(
        "/api/v1/nested-workflow-snapshots/open",
        json={
            "owner": {
                "kind": "root",
                "canvas_id": f"workflow:{workflow_ids['wf']}",
                "workflow_id": workflow_ids["wf"],
            },
            "parent_node_id": "child_1",
            "graph": graph_document(name="child", display_name="Child"),
        },
    )
    assert parent.status_code == 201
    child = await client.post(
        "/api/v1/nested-workflow-snapshots/open",
        json={
            "owner": {
                "kind": "nested",
                "session_id": parent.json()["session_id"],
            },
            "parent_node_id": "child_2",
            "graph": graph_document(name="grandchild", display_name="Grandchild"),
        },
    )
    assert child.status_code == 201

    deleted = await client.delete(f"/api/v1/workflows/{workflow_ids['wf']}")

    assert deleted.status_code == 200
    for session_id in (parent.json()["session_id"], child.json()["session_id"]):
        response = await client.get(f"/api/v1/nested-workflow-snapshots/{session_id}")
        assert response.status_code == 404


async def test_delete_folder_children_removes_each_retained_snapshot_tree(
    client: httpx.AsyncClient,
) -> None:
    workflow_ids: dict[str, str] = {}
    session_ids: list[str] = []
    for workflow_id in ("project/a", "project/sub/b"):
        created = await _create_workflow(client, workflow_ids, body={"name": workflow_id, "display_name": workflow_id.split("/")[-1]})
        assert created.status_code == 201
        opened = await client.post(
            "/api/v1/nested-workflow-snapshots/open",
            json={
                "owner": {
                    "kind": "root",
                    "canvas_id": f"workflow:{workflow_ids[workflow_id]}",
                    "workflow_id": workflow_ids[workflow_id],
                },
                "parent_node_id": "child_1",
                "graph": graph_document(name="child", display_name="Child"),
            },
        )
        assert opened.status_code == 201
        session_ids.append(opened.json()["session_id"])

    deleted = await client.request(
        "DELETE",
        "/api/v1/workflows/folders/project",
        json={"policy": "delete_children"},
    )

    assert deleted.status_code == 200
    for session_id in session_ids:
        response = await client.get(f"/api/v1/nested-workflow-snapshots/{session_id}")
        assert response.status_code == 404


async def test_direct_workflow_move_preserves_snapshot_identity_and_generation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow_ids: dict[str, str] = {}
    move_calls: list[list[RootWorkflowSnapshotMove]] = []
    original_move = NestedWorkflowSnapshotService.move_root_workflows

    def observed_move(
        service: NestedWorkflowSnapshotService,
        moves: list[RootWorkflowSnapshotMove],
    ) -> list[Any]:
        move_calls.append(moves)
        return original_move(service, moves)

    monkeypatch.setattr(NestedWorkflowSnapshotService, "move_root_workflows", observed_move)
    async for client in _client(tmp_path):
        created = await _create_workflow(client, workflow_ids, body={"name": "project/wf"})
        moved = await client.patch(
            f"/api/v1/workflows/{workflow_ids['project/wf']}",
            json={"action": "update", "new_id": "archive/wf"},
        )

    assert moved.status_code == 200
    assert move_calls == [
        [
            RootWorkflowSnapshotMove(
                old_workflow_id=workflow_ids["project/wf"],
                old_identity_generation=created.json()["identity_generation"],
                new_workflow_id=workflow_ids["project/wf"],
                new_identity_generation=moved.json()["identity_generation"],
            )
        ]
    ]


async def test_folder_rename_preserves_each_snapshot_identity_and_generation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow_ids: dict[str, str] = {}
    move_calls: list[list[RootWorkflowSnapshotMove]] = []
    original_move = NestedWorkflowSnapshotService.move_root_workflows

    def observed_move(
        service: NestedWorkflowSnapshotService,
        moves: list[RootWorkflowSnapshotMove],
    ) -> list[Any]:
        move_calls.append(moves)
        return original_move(service, moves)

    monkeypatch.setattr(NestedWorkflowSnapshotService, "move_root_workflows", observed_move)
    async for client in _client(tmp_path):
        first = await _create_workflow(client, workflow_ids, body={"name": "project/a"})
        second = await _create_workflow(client, workflow_ids, body={"name": "project/nested/b"})
        renamed = await client.patch(
            "/api/v1/workflows/folders/project",
            json={"new_path": "archive"},
        )
        moved_first = await client.get(f"/api/v1/workflows/{workflow_ids['project/a']}")
        moved_second = await client.get(f"/api/v1/workflows/{workflow_ids['project/nested/b']}")

    assert renamed.status_code == 200
    assert move_calls == [
        [
            RootWorkflowSnapshotMove(
                old_workflow_id=workflow_ids["project/a"],
                old_identity_generation=first.json()["identity_generation"],
                new_workflow_id=workflow_ids["project/a"],
                new_identity_generation=moved_first.json()["info"]["identity_generation"],
            ),
            RootWorkflowSnapshotMove(
                old_workflow_id=workflow_ids["project/nested/b"],
                old_identity_generation=second.json()["identity_generation"],
                new_workflow_id=workflow_ids["project/nested/b"],
                new_identity_generation=moved_second.json()["info"]["identity_generation"],
            ),
        ]
    ]


async def test_folder_promotion_preserves_each_snapshot_identity_and_generation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow_ids: dict[str, str] = {}
    move_calls: list[list[RootWorkflowSnapshotMove]] = []
    original_move = NestedWorkflowSnapshotService.move_root_workflows

    def observed_move(
        service: NestedWorkflowSnapshotService,
        moves: list[RootWorkflowSnapshotMove],
    ) -> list[Any]:
        move_calls.append(moves)
        return original_move(service, moves)

    monkeypatch.setattr(NestedWorkflowSnapshotService, "move_root_workflows", observed_move)
    async for client in _client(tmp_path):
        first = await _create_workflow(client, workflow_ids, body={"name": "project/a"})
        second = await _create_workflow(client, workflow_ids, body={"name": "project/nested/b"})
        deleted = await client.request(
            "DELETE",
            "/api/v1/workflows/folders/project",
            json={"policy": "move_children_up"},
        )
        moved_first = await client.get(f"/api/v1/workflows/{workflow_ids['project/a']}")
        moved_second = await client.get(f"/api/v1/workflows/{workflow_ids['project/nested/b']}")

    assert deleted.status_code == 200
    assert move_calls == [
        [
            RootWorkflowSnapshotMove(
                old_workflow_id=workflow_ids["project/a"],
                old_identity_generation=first.json()["identity_generation"],
                new_workflow_id=workflow_ids["project/a"],
                new_identity_generation=moved_first.json()["info"]["identity_generation"],
            ),
            RootWorkflowSnapshotMove(
                old_workflow_id=workflow_ids["project/nested/b"],
                old_identity_generation=second.json()["identity_generation"],
                new_workflow_id=workflow_ids["project/nested/b"],
                new_identity_generation=moved_second.json()["info"]["identity_generation"],
            ),
        ]
    ]


async def test_non_identity_workflow_updates_do_not_move_snapshots(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow_ids: dict[str, str] = {}
    move_calls: list[list[RootWorkflowSnapshotMove]] = []

    def observed_move(
        _service: NestedWorkflowSnapshotService,
        moves: list[RootWorkflowSnapshotMove],
    ) -> list[Any]:
        move_calls.append(moves)
        return []

    monkeypatch.setattr(NestedWorkflowSnapshotService, "move_root_workflows", observed_move)
    async for client in _client(tmp_path):
        assert (await _create_workflow(client, workflow_ids, body={"name": "source"})).status_code == 201
        display = await client.patch(
            f"/api/v1/workflows/{workflow_ids['source']}",
            json={"action": "update", "display_name": "Renamed"},
        )
        duplicate = await client.patch(
            f"/api/v1/workflows/{workflow_ids['source']}",
            json={"action": "duplicate", "new_name": "copy"},
        )

    assert display.status_code == 200
    assert duplicate.status_code == 200
    assert move_calls == []


async def test_workflow_move_holds_snapshot_then_structure_boundaries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow_ids: dict[str, str] = {}
    snapshot_depth = 0
    structure_depth = 0
    preflight_complete = False
    original_snapshot_mutation = NestedWorkflowSnapshotService.snapshot_mutation
    original_preflight = NestedWorkflowSnapshotService.preflight_root_workflow_moves
    original_structure_mutation = WorkflowStoreService.workflow_structure_mutation
    original_patch = WorkflowStoreService.patch_workflow

    @contextmanager
    def observed_snapshot_mutation(service: NestedWorkflowSnapshotService):
        nonlocal snapshot_depth
        with original_snapshot_mutation(service):
            snapshot_depth += 1
            try:
                yield
            finally:
                snapshot_depth -= 1

    @contextmanager
    def observed_structure_mutation(store: WorkflowStoreService):
        nonlocal structure_depth
        with original_structure_mutation(store):
            structure_depth += 1
            try:
                yield
            finally:
                structure_depth -= 1

    def observed_patch(
        store: WorkflowStoreService,
        name: str,
        body: Any,
        *,
        move_operation_id: Any = None,
    ) -> Any:
        assert snapshot_depth > 0
        assert structure_depth > 0
        assert preflight_complete is True
        return original_patch(
            store,
            name,
            body,
            move_operation_id=move_operation_id,
        )

    def observed_preflight(service: NestedWorkflowSnapshotService) -> None:
        nonlocal preflight_complete
        assert snapshot_depth > 0
        assert structure_depth > 0
        original_preflight(service)
        preflight_complete = True

    def observed_move(
        _service: NestedWorkflowSnapshotService,
        _moves: list[RootWorkflowSnapshotMove],
    ) -> list[Any]:
        assert snapshot_depth > 0
        assert structure_depth > 0
        return []

    async for client in _client(tmp_path):
        assert (await _create_workflow(client, workflow_ids, body={"name": "old"})).status_code == 201
        monkeypatch.setattr(
            NestedWorkflowSnapshotService,
            "snapshot_mutation",
            observed_snapshot_mutation,
        )
        monkeypatch.setattr(
            WorkflowStoreService,
            "workflow_structure_mutation",
            observed_structure_mutation,
        )
        monkeypatch.setattr(WorkflowStoreService, "patch_workflow", observed_patch)
        monkeypatch.setattr(
            NestedWorkflowSnapshotService,
            "preflight_root_workflow_moves",
            observed_preflight,
        )
        monkeypatch.setattr(NestedWorkflowSnapshotService, "move_root_workflows", observed_move)

        moved = await client.patch(
            f"/api/v1/workflows/{workflow_ids['old']}",
            json={"action": "update", "new_id": "new"},
        )

    assert moved.status_code == 200
    assert snapshot_depth == 0
    assert structure_depth == 0


async def test_workflow_mutations_publish_tree_change_events(tmp_path: Path) -> None:
    workflow_ids: dict[str, str] = {}
    connection_manager = _ConnectionManager()
    async for client in _client(tmp_path, connection_manager=connection_manager):
        create = await _create_workflow(client, workflow_ids, body={"name": "wf", "display_name": "Workflow"})
        assert create.status_code == 201

        patch = await client.patch(
            f"/api/v1/workflows/{workflow_ids['wf']}",
            json={"action": "update", "display_name": "Renamed"},
        )
        assert patch.status_code == 200
        patched_id = patch.json()["id"]

        delete = await client.delete(f"/api/v1/workflows/{patched_id}")
        assert delete.status_code == 200

        recreate = await _create_workflow(client, workflow_ids, body={"name": "wf", "display_name": "Recreated"})
        assert recreate.status_code == 201

    assert connection_manager.workflow_tree_events == [
        {
            "action": "workflow_created",
            "workflow_id": create.json()["id"],
            "identity_generation": 1,
        },
        {
            "action": "workflow_updated",
            "workflow_id": patched_id,
            "identity_generation": 1,
        },
        {
            "action": "workflow_deleted",
            "workflow_id": patched_id,
            "identity_generation": 2,
        },
        {
            "action": "workflow_created",
            "workflow_id": recreate.json()["id"],
            "identity_generation": 1,
        },
    ]
    assert recreate.json()["id"] != create.json()["id"]
    assert connection_manager.workflow_tree_paths == ["wf", "wf", None, "wf"]


async def test_committed_move_ignores_tree_change_publish_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    workflow_ids: dict[str, str] = {}
    connection_manager = _ConnectionManager()
    original_publish = connection_manager.publish_workflow_tree_changed

    def fail_update_publish(
        *,
        action: str,
        workflow_id: str | None = None,
        identity_generation: int | None = None,
    ) -> None:
        if action == "workflow_updated":
            raise OSError("notification transport unavailable")
        original_publish(
            action=action,
            workflow_id=workflow_id,
            identity_generation=identity_generation,
        )

    monkeypatch.setattr(connection_manager, "publish_workflow_tree_changed", fail_update_publish)
    async for client in _client(tmp_path, connection_manager=connection_manager):
        assert (await _create_workflow(client, workflow_ids, body={"name": "old"})).status_code == 201
        with caplog.at_level("ERROR", logger="bioimageflow_server.routers.workflows"):
            moved = await client.patch(
                f"/api/v1/workflows/{workflow_ids['old']}",
                json={"action": "update", "new_id": "new"},
            )

    assert moved.status_code == 200
    assert (tmp_path / "workflows" / "new" / "workflow.json").exists()
    assert not (tmp_path / ".bioimageflow" / "workflow-move-journal.json").exists()
    assert "committed but could not be published" in caplog.text


async def test_interrupted_move_returns_recovery_required_and_keeps_journal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workflow_ids: dict[str, str] = {}
    def fail_snapshot_move(
        _service: NestedWorkflowSnapshotService,
        _moves: list[RootWorkflowSnapshotMove],
    ) -> list[Any]:
        raise OSError("snapshot storage unavailable")

    monkeypatch.setattr(NestedWorkflowSnapshotService, "move_root_workflows", fail_snapshot_move)
    async for client in _client(tmp_path):
        assert (await _create_workflow(client, workflow_ids, body={"name": "old"})).status_code == 201
        interrupted = await client.patch(
            f"/api/v1/workflows/{workflow_ids['old']}",
            json={"action": "update", "new_id": "new"},
        )
        blocked = await client.patch(
            "/api/v1/workflows/new",
            json={"action": "update", "new_id": "later"},
        )
        blocked_save = await client.put(
            "/api/v1/workflows/new",
            json={"graph": graph_document()},
        )
        blocked_delete = await client.delete("/api/v1/workflows/new")
        blocked_create = await _create_workflow(client, workflow_ids, body={"name": "other"})
        blocked_tool_create = await client.post(
            "/api/v1/tools",
            params={"workflow_name": "old"},
            json={"name": "UnsafeTool", "tool_type": "ProcessingTool"},
        )
        blocked_draft = await client.put(
            "/api/v1/workflow-drafts/new",
            json={
                "graph": graph_document(),
                "expected_revision": 0,
                "updated_by": "frontend",
            },
        )
        blocked_run = await client.post(
            "/api/v1/execution/run",
            json={
                "workflow_id": "new",
                "draft_revision": 0,
            },
        )

    assert interrupted.status_code == 503
    assert interrupted.json()["error"] == "workflow_move_recovery_required"
    assert blocked.status_code == 503
    assert blocked.json()["error"] == "workflow_move_recovery_required"
    for response in (
        blocked_save,
        blocked_delete,
        blocked_create,
        blocked_tool_create,
        blocked_draft,
        blocked_run,
    ):
        assert response.status_code == 503
        assert response.json()["error"] == "workflow_move_recovery_required"
    assert (tmp_path / "workflows" / "new" / "workflow.json").exists()
    assert not (tmp_path / "workflows" / "later").exists()
    assert not (tmp_path / "workflows" / "other").exists()
    assert not (tmp_path / "workflows" / "old").exists()
    assert (tmp_path / ".bioimageflow" / "workflow-move-journal.json").exists()


async def test_delete_rejects_stale_expected_identity_generation_without_event(
    tmp_path: Path,
) -> None:
    workflow_ids: dict[str, str] = {}
    from datetime import datetime
    from uuid import UUID

    from bioimageflow_server.services.workflow_draft import WorkflowDraftService

    connection_manager = _ConnectionManager()
    async for client in _client(tmp_path, connection_manager=connection_manager):
        create = await _create_workflow(client, workflow_ids, body={"name": "wf"})
        assert create.status_code == 201
        original_generation = create.json()["identity_generation"]
        removed = await client.delete(
            f"/api/v1/workflows/{workflow_ids['wf']}",
            params={"expected_identity_generation": original_generation},
        )
        assert removed.status_code == 200
        recreated = await _create_workflow(client, workflow_ids, body={"name": "wf"})
        assert recreated.status_code == 201
        generation = recreated.json()["identity_generation"]
        assert generation == original_generation
        assert recreated.json()["id"] != create.json()["id"]
        assert (await _create_workflow(client, workflow_ids, body={"name": "unrelated"})).status_code == 201
        private_ids = {}
        for workflow_id in ("wf", "unrelated"):
            graph = graph_document(name=f"{workflow_id}-definition", display_name=f"Saved {workflow_id}")
            saved = await client.put(f"/api/v1/workflows/{workflow_ids[workflow_id]}", json={"graph": graph})
            assert saved.status_code == 200
            pending = {**graph, "display_name": f"Pending {workflow_id}"}
            draft = await client.put(
                f"/api/v1/workflow-drafts/{workflow_ids[workflow_id]}",
                json={"graph": pending, "expected_revision": 0, "validate": False},
            )
            assert draft.status_code == 200
            private = await client.post(
                "/api/v1/nested-workflow-snapshots/open",
                json={
                    "owner": {"kind": "root", "canvas_id": f"canvas:{workflow_id}", "workflow_id": workflow_ids[workflow_id]},
                    "parent_node_id": "child",
                    "graph": graph_document(name=f"{workflow_id}-private"),
                },
            )
            assert private.status_code == 201
            private_ids[workflow_id] = private.json()["session_id"]
            # These files are retention sentinels, not scientific/source records.
            directory = tmp_path / "workflows" / workflow_id
            (directory / "tools").mkdir(exist_ok=True)
            (directory / "tools/retained.txt").write_bytes(f"source sentinel: {workflow_id}".encode())
            (directory / "results").mkdir(exist_ok=True)
            (directory / "results/retained.bin").write_bytes(f"result sentinel: {workflow_id}".encode())
        (tmp_path / "unmanaged.bin").write_bytes(b"unmanaged sentinel")

        async def authority(current_client):
            captured = {}
            for workflow_id in ("wf", "unrelated"):
                saved = await current_client.get(f"/api/v1/workflows/{workflow_ids[workflow_id]}")
                draft = await current_client.get(f"/api/v1/workflow-drafts/{workflow_ids[workflow_id]}")
                private = await current_client.get(
                    f"/api/v1/nested-workflow-snapshots/{private_ids[workflow_id]}",
                )
                assert saved.status_code == draft.status_code == private.status_code == 200
                captured[workflow_id] = (saved.json(), draft.json(), private.json())
            return captured

        def files():
            return {
                path.relative_to(tmp_path).as_posix(): path.read_bytes()
                for path in tmp_path.rglob("*") if path.is_file()
            }

        retained = await authority(client)
        retained_files = files()
        agent_state_path = ".bioimageflow/agent-state.json"
        retained_agent_state = json.loads(retained_files[agent_state_path])

        def assert_public_read_effects(*, new_server_owner: bool = False):
            observed_files = files()
            assert observed_files.keys() == retained_files.keys()
            for path, content in retained_files.items():
                if path != agent_state_path:
                    assert observed_files[path] == content, path
            observed_state = json.loads(observed_files[agent_state_path])
            assert datetime.fromisoformat(observed_state["generated_at"]) >= datetime.fromisoformat(
                retained_agent_state["generated_at"],
            )
            boot_id = observed_state["server_boot_id"]
            assert UUID(hex=boot_id).hex == boot_id
            if new_server_owner:
                assert boot_id != retained_agent_state["server_boot_id"]
            else:
                assert boot_id == retained_agent_state["server_boot_id"]
            # Public draft GET republishes agent context for the final observed
            # workflow. Only its generation time and a new app's boot ID vary.
            assert observed_state == {
                **retained_agent_state,
                "generated_at": observed_state["generated_at"],
                "server_boot_id": boot_id,
            }
            assert observed_state["active_workflow_id"] == workflow_ids["unrelated"]
            assert observed_state["current_draft_revision"] == retained["unrelated"][1]["draft_revision"]

        retained_events = list(connection_manager.workflow_tree_events)
        retained_active_events = list(connection_manager.active_workflow_events)
        retained_draft_events = [
            {key: draft[key] for key in (
                "workflow_id", "draft_revision", "updated_by", "updated_at", "dirty_against_saved",
            )}
            for _saved, draft, _private in retained.values()
        ]
        assert connection_manager.workflow_draft_events == retained_draft_events

        orphaned = await client.delete(
            f"/api/v1/workflows/{create.json()['id']}",
            params={"expected_identity_generation": original_generation},
        )
        assert orphaned.status_code == 404
        stale = await client.delete(
            f"/api/v1/workflows/{workflow_ids['wf']}",
            params={"expected_identity_generation": generation - 1},
        )
        assert stale.status_code == 409
        assert stale.json() == {
            "error": "workflow_identity_generation_conflict",
            "detail": f"Workflow '{workflow_ids['wf']}' generation is {generation}, not expected {generation - 1}",
            "field": None,
        }
        # Check the refusal's complete byte authority before public draft GET
        # deliberately republishes request-specific agent context.
        assert files() == retained_files
        assert connection_manager.workflow_tree_events == retained_events
        assert connection_manager.active_workflow_events == retained_active_events
        assert connection_manager.workflow_draft_events == retained_draft_events
        assert await authority(client) == retained
        assert_public_read_effects()

        # Fresh public service owners reconstruct the retained durable authority.
        reopened = WorkflowStoreService(tmp_path / "workflows", ToolRegistryService())
        reopened_drafts = WorkflowDraftService(lambda: reopened)
        for workflow_id, (saved, draft, _private) in retained.items():
            assert reopened.read_workflow_document(workflow_ids[workflow_id]).model_dump(mode="json")["graph"] == saved["graph"]
            assert reopened.workflow_generation(workflow_ids[workflow_id]) == saved["info"]["identity_generation"]
            assert reopened_drafts.get_draft_authority_snapshot(workflow_ids[workflow_id]).model_dump(mode="json") == draft
        async for fresh_client in _client(tmp_path):
            assert await authority(fresh_client) == retained
        assert_public_read_effects(new_server_owner=True)

        deleted = await client.delete(
            f"/api/v1/workflows/{workflow_ids['wf']}",
            params={"expected_identity_generation": generation},
        )
        assert deleted.status_code == 200
        assert deleted.json()["identity_generation"] > generation
        assert (await client.get(f"/api/v1/workflows/{workflow_ids['wf']}")).status_code == 404
        assert (await client.get(f"/api/v1/workflow-drafts/{workflow_ids['wf']}")).status_code == 404
        assert (await client.get(
            f"/api/v1/nested-workflow-snapshots/{private_ids['wf']}",
        )).status_code == 404
        assert connection_manager.workflow_tree_events == [
            *retained_events,
            {"action": "workflow_deleted", "workflow_id": workflow_ids["wf"], "identity_generation": deleted.json()["identity_generation"]},
        ]
        assert connection_manager.workflow_draft_events == retained_draft_events
        unrelated = await client.get(f"/api/v1/workflows/{workflow_ids['unrelated']}")
        assert unrelated.json() == retained["unrelated"][0]
        unrelated_draft = await client.get(f"/api/v1/workflow-drafts/{workflow_ids['unrelated']}")
        assert unrelated_draft.json() == retained["unrelated"][1]
        unrelated_private = await client.get(
            f"/api/v1/nested-workflow-snapshots/{private_ids['unrelated']}",
        )
        assert unrelated_private.json() == retained["unrelated"][2]
        remaining_files = files()
        assert all(
            content == remaining_files.get(path)
            for path, content in retained_files.items()
            if path.startswith("workflows/unrelated/") or path == "unmanaged.bin"
        )


async def test_delete_removes_workflow_local_results(
    tmp_path: Path,
) -> None:
    workflow_ids: dict[str, str] = {}
    connection_manager = _ConnectionManager()
    async for client in _client(tmp_path, connection_manager=connection_manager):
        create = await _create_workflow(client, workflow_ids, body={"name": "wf"})
        assert create.status_code == 201
        results_path = Path(create.json()["results_path"])
        results_path.mkdir(parents=True)
        (results_path / "result.txt").write_text("result", encoding="utf-8")

        deleted = await client.delete(f"/api/v1/workflows/{workflow_ids['wf']}")

        assert deleted.status_code == 200
        assert (await client.get(f"/api/v1/workflows/{workflow_ids['wf']}")).status_code == 404
        assert not results_path.exists()

    assert connection_manager.workflow_tree_events[-1] == {
        "action": "workflow_deleted",
        "workflow_id": workflow_ids["wf"],
        "identity_generation": 2,
    }


async def test_committed_delete_ignores_nested_snapshot_cleanup_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    workflow_ids: dict[str, str] = {}
    connection_manager = _ConnectionManager()

    def fail_snapshot_cleanup(
        _service: NestedWorkflowSnapshotService,
        _workflow_id: str,
    ) -> list[Any]:
        raise OSError("snapshot cleanup failed")

    monkeypatch.setattr(
        NestedWorkflowSnapshotService,
        "delete_for_root_workflow",
        fail_snapshot_cleanup,
    )
    async for client in _client(tmp_path, connection_manager=connection_manager):
        create = await _create_workflow(client, workflow_ids, body={"name": "wf"})
        assert create.status_code == 201

        with caplog.at_level(
            "ERROR",
            logger="bioimageflow_server.routers.workflows",
        ):
            deleted = await client.delete(f"/api/v1/workflows/{workflow_ids['wf']}")

        assert deleted.status_code == 200
        assert (await client.get(f"/api/v1/workflows/{workflow_ids['wf']}")).status_code == 404

    assert connection_manager.workflow_tree_events[-1] == {
        "action": "workflow_deleted",
        "workflow_id": workflow_ids["wf"],
        "identity_generation": 2,
    }
    assert "retained nested snapshot cleanup failed" in caplog.text


async def test_committed_folder_delete_ignores_nested_snapshot_cleanup_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    workflow_ids: dict[str, str] = {}
    connection_manager = _ConnectionManager()

    def fail_snapshot_cleanup(
        _service: NestedWorkflowSnapshotService,
        _workflow_ids: list[str],
    ) -> list[Any]:
        raise OSError("folder snapshot cleanup failed")

    monkeypatch.setattr(
        NestedWorkflowSnapshotService,
        "delete_for_root_workflows",
        fail_snapshot_cleanup,
    )
    async for client in _client(tmp_path, connection_manager=connection_manager):
        create = await _create_workflow(client, workflow_ids, body={"name": "project/wf"})
        assert create.status_code == 201

        with caplog.at_level(
            "ERROR",
            logger="bioimageflow_server.routers.workflows",
        ):
            deleted = await client.request(
                "DELETE",
                "/api/v1/workflows/folders/project",
                json={"policy": "delete_children"},
            )

        assert deleted.status_code == 200
        assert (await client.get(f"/api/v1/workflows/{workflow_ids['project/wf']}")).status_code == 404

    assert connection_manager.workflow_tree_events[-1] == {
        "action": "folder_deleted",
        "workflow_id": None,
        "identity_generation": None,
    }
    assert "retained nested snapshot cleanup failed" in caplog.text


async def test_activate_workflow_publishes_active_workflow_event(tmp_path: Path) -> None:
    workflow_ids: dict[str, str] = {}
    connection_manager = _ConnectionManager()
    async for client in _client(tmp_path, connection_manager=connection_manager):
        create = await _create_workflow(client, workflow_ids, body={"name": "folder/wf", "display_name": "Workflow"})
        assert create.status_code == 201

        response = await client.post(f"/api/v1/workflows/{workflow_ids['folder/wf']}/activate")
        assert response.status_code == 200

    assert connection_manager.active_workflow_events == [
        {"workflow_id": workflow_ids["folder/wf"], "updated_by": "agent"}
    ]


async def test_export_workflow_download_response(tmp_path: Path) -> None:
    workflow_ids: dict[str, str] = {}
    archive_adapter = _FakeArchiveAdapter()
    async for client in _client(tmp_path, archive_adapter=archive_adapter):
        assert (
            await _create_workflow(client, workflow_ids, body={"name": "wf", "display_name": "Workflow"})
        ).status_code == 201

        response = await client.post(f"/api/v1/workflows/{workflow_ids['wf']}/export")

    assert archive_adapter.export_calls[0][0]["name"] == "wf"
    assert archive_adapter.export_calls[0][1].name == "wf.bioimageflow.zip"
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/zip")
    assert response.headers["content-disposition"] == 'attachment; filename="wf.bioimageflow.zip"'
    assert response.content == b"fake zip"


async def test_export_unknown_workflow_returns_404(
    client: httpx.AsyncClient,
) -> None:
    response = await client.post(f"/api/v1/workflows/{uuid4()}/export")

    assert response.status_code == 404


async def test_export_nested_workflow_uses_safe_flat_filename(tmp_path: Path) -> None:
    workflow_ids: dict[str, str] = {}
    archive_adapter = _FakeArchiveAdapter()
    async for client in _client(tmp_path, archive_adapter=archive_adapter):
        assert (
            await _create_workflow(client, workflow_ids, body={"name": "folder/wf", "display_name": "Workflow"})
        ).status_code == 201

        response = await client.post(f"/api/v1/workflows/{workflow_ids['folder/wf']}/export")

    assert response.status_code == 200
    disposition = response.headers["content-disposition"]
    assert disposition.startswith('attachment; filename="folder--wf-')
    assert disposition.endswith('.bioimageflow.zip"')
    assert archive_adapter.export_calls[0][1].parent.name
    assert "/" not in archive_adapter.export_calls[0][1].name


@pytest.mark.parametrize(
    ("endpoint", "service_method", "filename"),
    [
        (
            "latest-results",
            "prepare_latest_results",
            "wf-latest-results.zip",
        ),
        (
            "workflow-run-bundle",
            "prepare_workflow_run_bundle",
            "wf-workflow-and-results.zip",
        ),
        (
            "successful-run-results",
            "prepare_successful_run_results",
            "wf-successful-run-results.zip",
        ),
    ],
)
async def test_results_download_streams_and_cleans_temporary_archive(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    endpoint: str,
    service_method: str,
    filename: str,
) -> None:
    expected_workflow_id = str(uuid4())
    cleanup_root = tmp_path / f"temporary-{endpoint}"
    cleanup_root.mkdir()
    archive_path = cleanup_root / filename
    archive_path.write_bytes(b"download")

    def prepare(service: Any, workflow_id: str) -> PreparedDownload:
        del service
        assert workflow_id == expected_workflow_id
        return PreparedDownload(
            path=archive_path,
            filename=filename,
            cleanup_root=cleanup_root,
        )

    monkeypatch.setattr(
        f"bioimageflow_server.routers.workflows.WorkflowExportService.{service_method}",
        prepare,
    )
    async for client in _client(tmp_path):
        response = await client.post(f"/api/v1/workflows/{expected_workflow_id}/exports/{endpoint}")

    assert response.status_code == 200
    assert response.content == b"download"
    assert response.headers["content-type"].startswith("application/zip")
    assert filename in response.headers["content-disposition"]
    assert not cleanup_root.exists()


async def test_results_download_unknown_workflow_returns_stable_404(
    client: httpx.AsyncClient,
) -> None:
    response = await client.post(f"/api/v1/workflows/{uuid4()}/exports/latest-results")

    assert response.status_code == 404
    assert response.json()["error"] == "workflow_not_found"


async def test_results_download_maps_stable_export_conflict(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expected_workflow_id = str(uuid4())
    def unavailable(service: Any, workflow_id: str) -> PreparedDownload:
        del service, workflow_id
        raise WorkflowExportError(
            "results_not_available",
            "No results",
            status_code=409,
        )

    monkeypatch.setattr(
        "bioimageflow_server.routers.workflows.WorkflowExportService.prepare_latest_results",
        unavailable,
    )
    async for client in _client(tmp_path):
        response = await client.post(f"/api/v1/workflows/{expected_workflow_id}/exports/latest-results")

    assert response.status_code == 409
    assert response.json() == {
        "error": "results_not_available",
        "detail": "No results",
        "field": None,
    }


async def test_desktop_results_folder_export_response(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expected_workflow_id = str(uuid4())
    destination = tmp_path / "chosen" / "wf-latest-results"

    def export(
        service: Any,
        workflow_id: str,
        *,
        destination_parent: str,
        replace: bool,
    ) -> FolderExport:
        del service
        assert workflow_id == expected_workflow_id
        assert destination_parent == str(destination.parent)
        assert replace is True
        return FolderExport(destination=destination, exported_items=5)

    monkeypatch.setattr(
        "bioimageflow_server.routers.workflows.WorkflowExportService.export_latest_results_folder",
        export,
    )
    async for client in _client(tmp_path):
        response = await client.post(
            f"/api/v1/workflows/{expected_workflow_id}/exports/latest-results-folder",
            json={
                "destination_parent": str(destination.parent),
                "replace": True,
            },
        )

    assert response.status_code == 200
    assert response.json() == {
        "destination": str(destination),
        "exported_items": 5,
    }


async def test_results_folder_export_is_always_forbidden_in_webapp(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expected_workflow_id = str(uuid4())
    export = MagicMock()
    monkeypatch.setattr(
        "bioimageflow_server.routers.workflows.WorkflowExportService.export_latest_results_folder",
        export,
    )
    async for client in _client(tmp_path, deployment_mode="webapp"):
        response = await client.post(
            f"/api/v1/workflows/{expected_workflow_id}/exports/latest-results-folder",
            json={"destination_parent": str(tmp_path), "replace": False},
        )

    assert response.status_code == 403
    assert response.json()["error"] == "desktop_export_required"
    export.assert_not_called()


async def test_import_workflow_zip_upload_success(tmp_path: Path) -> None:
    archive_adapter = _FakeArchiveAdapter(
        library=_library_graph(
            nodes=[
                {
                    "type": "tool",
                    "name": "n1",
                    "tool_module": "missing_module",
                    "tool_class": "ExistingTool",
                    "tool_package": None,
                    "tool_package_version": None,
                    "constants": {"threshold": {"__type__": "int", "value": 3}},
                }
            ]
        )
    )
    async for client in _client(tmp_path, archive_adapter=archive_adapter):
        response = await client.post(
            "/api/v1/workflows/import",
            files={
                "file": (
                    "imported.bioimageflow.zip",
                    b"fake zip",
                    "application/zip",
                )
            },
        )

    assert response.status_code == 201
    body = response.json()
    assert body["info"]["name"] == body["info"]["id"]
    assert body["info"]["relative_path"] == "imported"
    assert archive_adapter.import_payload == b"fake zip"
    assert archive_adapter.extract_to is None


async def test_import_workflow_rejects_json_upload(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/api/v1/workflows/import",
        files={"file": ("imported.bioimageflow.json", b"{}", "application/json")},
    )

    assert response.status_code == 415
    assert response.json()["detail"] == "Workflow imports must be .bioimageflow.zip archives"


async def test_import_rejects_renamed_results_bundle_before_archive_adapter(
    tmp_path: Path,
) -> None:
    bundle_path = tmp_path / "bundle.zip"
    with zipfile.ZipFile(bundle_path, "w") as archive:
        archive.writestr(
            "bioimageflow-results-bundle.json",
            json.dumps({"schema": "bioimageflow-results-bundle/v1"}),
        )
        archive.writestr("workflow/wf.bioimageflow.zip", b"nested")
    archive_adapter = _FakeArchiveAdapter()
    async for client in _client(tmp_path, archive_adapter=archive_adapter):
        response = await client.post(
            "/api/v1/workflows/import",
            files={
                "file": (
                    "renamed.bioimageflow.zip",
                    bundle_path.read_bytes(),
                    "application/zip",
                )
            },
        )

    assert response.status_code == 415
    assert response.json()["error"] == "results_bundle_not_importable"
    assert "export artifacts" in response.json()["detail"]
    assert archive_adapter.import_payload is None


@pytest.mark.parametrize("new_id", ["Renamed Workflow", "QA/Renamed Workflow"])
async def test_import_workflow_archive_conflict_and_name_override(
    tmp_path: Path,
    new_id: str,
) -> None:
    workflow_ids: dict[str, str] = {}
    child = {**_library_graph(), "name": "child", "display_name": "Nested Child"}
    archive_adapter = _FakeArchiveAdapter(
        library=_library_graph(
            nodes=[
                {
                    "type": "workflow",
                    "name": "child_node",
                    "workflow": child,
                    "bindings": {},
                }
            ]
        )
    )
    async for client in _client(tmp_path, archive_adapter=archive_adapter):
        assert (await _create_workflow(client, workflow_ids, body={"name": "wf"})).status_code == 201
        conflict = await client.post(
            "/api/v1/workflows/import",
            files={"file": ("wf.bioimageflow.zip", b"fake zip", "application/zip")},
        )

        assert conflict.status_code == 409
        assert conflict.json()["suggested_name"] == "wf_2"

        renamed = await client.post(
            "/api/v1/workflows/import",
            data={"name_override": new_id},
            files={"file": ("wf.bioimageflow.zip", b"fake zip", "application/zip")},
        )

        assert renamed.status_code == 201
        assert renamed.json()["info"]["relative_path"] == new_id
        assert renamed.json()["info"]["id"] != workflow_ids["wf"]
        assert renamed.json()["info"]["display_name"] == "Renamed Workflow"
        reopened = await client.get(f"/api/v1/workflows/{renamed.json()['info']['id']}")
        assert reopened.status_code == 200
        assert reopened.json()["graph"]["name"] == "Renamed Workflow"
        assert reopened.json()["graph"]["display_name"] == "Renamed Workflow"
        assert reopened.json()["info"]["display_name"] == "Renamed Workflow"
        nested = reopened.json()["graph"]["nodes"][0]["workflow"]
        assert nested["name"] == "child"
        assert nested["display_name"] == "Nested Child"
        original = await client.get(f"/api/v1/workflows/{workflow_ids['wf']}")
        assert original.json()["info"]["display_name"] == "wf"
        # The portable archive remains the authority when no rename is requested.
        unchanged = await client.post(
            "/api/v1/workflows/import",
            files={"file": ("another.bioimageflow.zip", b"fake zip", "application/zip")},
        )
        assert unchanged.status_code == 201
        assert unchanged.json()["info"]["display_name"] == "Imported"


async def test_import_workflow_invalid_archive_payload(
    client: httpx.AsyncClient,
) -> None:
    invalid = await client.post(
        "/api/v1/workflows/import",
        files={"file": ("bad.bioimageflow.zip", b"not a zip", "application/zip")},
    )
    assert invalid.status_code == 422


async def test_create_conflict_preserves_suggested_name(
    client: httpx.AsyncClient,
) -> None:
    workflow_ids: dict[str, str] = {}
    assert (await _create_workflow(client, workflow_ids, body={"name": "wf"})).status_code == 201
    conflict = await _create_workflow(client, workflow_ids, body={"name": "wf"})
    assert conflict.status_code == 409
    assert conflict.json()["error"] == "conflict"
    assert conflict.json()["suggested_name"] == "wf_2"


async def test_patch_duplicate_conflict_preserves_suggested_name(
    client: httpx.AsyncClient,
) -> None:
    workflow_ids: dict[str, str] = {}
    assert (await _create_workflow(client, workflow_ids, body={"name": "wf"})).status_code == 201
    assert (await _create_workflow(client, workflow_ids, body={"name": "copy"})).status_code == 201

    conflict = await client.patch(
        f"/api/v1/workflows/{workflow_ids['wf']}",
        json={"action": "duplicate", "new_name": "copy"},
    )

    assert conflict.status_code == 409
    assert conflict.json()["suggested_name"] == "copy_2"


async def test_patch_display_name_keeps_identity_when_canonical_slug_exists(
    client: httpx.AsyncClient,
) -> None:
    workflow_ids: dict[str, str] = {}
    assert (await _create_workflow(client, workflow_ids, body={"name": "wf"})).status_code == 201
    assert (
        await _create_workflow(client, workflow_ids, body={"name": "new_workflow"})
    ).status_code == 201

    response = await client.patch(
        f"/api/v1/workflows/{workflow_ids['wf']}",
        json={"action": "update", "display_name": "New workflow"},
    )

    assert response.status_code == 200
    assert response.json()["id"] == workflow_ids["wf"]
    assert response.json()["display_name"] == "New workflow"


async def test_patch_explicit_rename_conflict_suggests_alternative(
    client: httpx.AsyncClient,
) -> None:
    workflow_ids: dict[str, str] = {}
    assert (await _create_workflow(client, workflow_ids, body={"name": "wf"})).status_code == 201
    assert (
        await _create_workflow(client, workflow_ids, body={"name": "new_workflow"})
    ).status_code == 201

    conflict = await client.patch(
        f"/api/v1/workflows/{workflow_ids['wf']}",
        json={"action": "update", "new_name": "new_workflow"},
    )

    assert conflict.status_code == 409
    assert conflict.json()["suggested_name"] == "new_workflow_2"


async def test_patch_invalid_explicit_new_name_returns_400(
    client: httpx.AsyncClient,
) -> None:
    workflow_ids: dict[str, str] = {}
    assert (await _create_workflow(client, workflow_ids, body={"name": "wf"})).status_code == 201

    response = await client.patch(
        f"/api/v1/workflows/{workflow_ids['wf']}",
        json={"action": "update", "new_name": "bad name!"},
    )

    assert response.status_code == 400
    assert "Workflow name must start" in response.json()["detail"]


@pytest.mark.parametrize(
    "method,path",
    [
        ("put", "/api/v1/workflows/wf"),
        ("patch", "/api/v1/workflows/wf"),
        ("delete", "/api/v1/workflows/wf"),
    ],
)
async def test_mutations_return_423_while_execution_running(
    locked_client: httpx.AsyncClient,
    method: str,
    path: str,
) -> None:
    workflow_ids: dict[str, str] = {}
    assert (await _create_workflow(locked_client, workflow_ids, body={"name": "wf"})).status_code == 201

    path = path.replace("/wf", f"/{workflow_ids['wf']}")
    if method == "put":
        response = await locked_client.put(path, json={"graph": graph_document()})
    elif method == "patch":
        response = await locked_client.patch(path, json={"action": "update", "display_name": "x"})
    else:
        response = await locked_client.delete(path)

    assert response.status_code == 423


async def test_save_waits_for_admitted_draft_validation_then_succeeds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = ToolRegistryService()
    store = WorkflowStoreService(
        root_dir=tmp_path / "workspace" / "workflows",
        tool_registry=registry,
    )
    created = store.create_workflow(WorkflowCreate(name="wf"))
    workflow_ids = {"wf": created.id}
    drafts = workflow_draft_service.WorkflowDraftService(lambda: store)
    manager = ExecutionManager(
        NullEventBus(),
        registry,
    )
    draft_graph = graph_state(name="draft")
    saved_graph = graph_document(name="saved")
    validation_entered = threading.Event()
    release_validation = threading.Event()

    def blocking_validate(
        _store: WorkflowStoreService,
        _workflow_id: str,
        graph: GraphState,
    ) -> Any:
        if graph == draft_graph:
            validation_entered.set()
            assert release_validation.wait(timeout=2)
        return drafts._default_validation(graph)

    monkeypatch.setattr(drafts, "_validate", blocking_validate)
    app = create_app(
        AppConfig(
            tool_registry=registry,
            workflow_store=store,
            execution_manager=manager,
            storage_path=tmp_path / "outputs",
            disable_hot_reload=True,
        )
    )
    app.dependency_overrides[drafts_get_workflow_draft_service] = lambda: drafts
    app.dependency_overrides[execution_get_workflow_draft_service] = lambda: drafts
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        draft_write = asyncio.create_task(
            client.put(
                f"/api/v1/workflow-drafts/{workflow_ids['wf']}",
                json={
                    "graph": draft_graph.model_dump(mode="json"),
                    "expected_revision": 0,
                    "updated_by": "frontend",
                },
            )
        )
        try:
            async with asyncio.timeout(2):
                while not validation_entered.is_set():
                    await asyncio.sleep(0)

            save = asyncio.create_task(
                client.put(f"/api/v1/workflows/{workflow_ids['wf']}", json={"graph": saved_graph})
            )
            await asyncio.sleep(0)
            run = await client.post(
                "/api/v1/execution/run",
                json={
                    "workflow_id": workflow_ids["wf"],
                    "draft_revision": 0,
                },
            )

            assert save.done() is False
            assert run.status_code == 409
            assert manager.get_status().state == "idle"
            assert manager.context is None
        finally:
            release_validation.set()

        committed_draft, committed_save = await asyncio.gather(draft_write, save)

    assert committed_draft.status_code == 200
    assert committed_save.status_code == 200
    assert manager.is_running is False


async def test_import_returns_423_while_execution_running(
    locked_client: httpx.AsyncClient,
) -> None:
    response = await locked_client.post(
        "/api/v1/workflows/import",
        files={"file": ("imported.bioimageflow.zip", b"fake zip", "application/zip")},
    )

    assert response.status_code == 423
