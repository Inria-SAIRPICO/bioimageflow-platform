from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from pathlib import Path

import pytest
from pydantic import ValidationError

from bioimageflow_server.models.graph import GraphState
from bioimageflow_server.models.nested_workflow_snapshot import NestedSnapshotOwner
from bioimageflow_server.models.workflow import WorkflowCreate, WorkflowSaveBody
from bioimageflow_server.models.workflow_draft import WorkflowDraftResponse
from bioimageflow_server.models.tools import ToolMetadata
from bioimageflow_server.models.validation import ValidationResult
from bioimageflow_server.services.workflow_format import restore_omitted_migration_nulls
from bioimageflow_server.services.workflow_artifacts import artifact_hash
from bioimageflow_server.services.nested_workflow_snapshot import (
    NestedWorkflowSnapshotService,
)
from bioimageflow_server.services.tool_registry import ToolRegistryService
from bioimageflow_server.services.workflow_store import (
    WorkflowFormatPlanStaleError,
    WorkflowMoveRecoveryError,
    WorkflowStoreService,
)


def _store(tmp_path) -> WorkflowStoreService:
    return WorkflowStoreService(tmp_path / "workspace/workflows", ToolRegistryService())


def _downgrade(graph: dict) -> dict:
    graph = json.loads(json.dumps(graph))
    graph["schema_version"] = 1
    for node in graph["nodes"]:
        node.pop("viewer_additions", None)
        if node["type"] == "workflow":
            node["workflow"] = _downgrade(node["workflow"])
    for output in graph["interface"]["outputs"]:
        output.pop("viewer_addition", None)
        if isinstance(output.get("schema"), dict):
            output["schema"].pop("viewer", None)
    return graph


def _recursive_graph(base: GraphState) -> GraphState:
    grandchild = base.model_dump(mode="json", by_alias=True, exclude_none=True)
    grandchild.update(name="grandchild", display_name="Grandchild")
    child = deepcopy(grandchild)
    child.update(name="child", display_name="Child")
    child["nodes"] = [
        {
            "type": "workflow",
            "id": "grandchild-node",
            "name": "Grandchild node",
            "workflow": grandchild,
            "bindings": {},
            "position": [20, 30],
        }
    ]
    root = deepcopy(child)
    root.update(name="root", display_name="Root")
    root["nodes"] = [
        {
            "type": "workflow",
            "id": "child",
            "name": "Child node",
            "workflow": child,
            "bindings": {},
            "position": [40, 50],
        }
    ]
    return GraphState.model_validate(root)


def _assert_recursive_schema_v2(graph: dict) -> None:
    assert graph["schema_version"] == 2
    [child] = graph["nodes"]
    assert child["type"] == "workflow"
    assert child["workflow"]["schema_version"] == 2
    [grandchild] = child["workflow"]["nodes"]
    assert grandchild["type"] == "workflow"
    assert grandchild["workflow"]["schema_version"] == 2


def _write_draft(store, workflow_id, graph, base, *, dirty) -> None:
    path = store.workflow_dir(workflow_id) / ".bioimageflow/draft.json"
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            {
                "draft_version": 1,
                "workflow_id": workflow_id,
                "base_saved_revision": base,
                "draft_revision": 4,
                "updated_at": "2026-09-15T10:00:00Z",
                "updated_by": "frontend",
                "dirty_against_saved": dirty,
                "graph": graph,
                "validation": {
                    "valid": True, "node_statuses": {}, "errors": [],
                    "node_tools": {"files": _dataframe_metadata()},
                },
            }
        )
    )


def _dataframe_metadata() -> dict:
    return ToolMetadata(
        name="Files", display_name="Files", package="example", package_version="1",
        tool_type="DataFrameTool", row_consumption=None,
    ).model_dump(mode="json")


def test_old_confirmed_journal_restores_only_backup_proven_nulls_and_resumes(
    tmp_path, monkeypatch,
) -> None:
    store = _store(tmp_path)
    info = store.create_workflow(WorkflowCreate(name="demo"))
    path = Path(info.path)
    graph = store.get_workflow(info.id).graph
    snapshot = NestedWorkflowSnapshotService(lambda: store).open_snapshot(
        NestedSnapshotOwner(kind="root", canvas_id=f"workflow:{info.id}", workflow_id=info.id),
        "child", graph,
    )
    snapshot_path = store.workspace_dir / ".bioimageflow/nested-workflow-snapshots" / f"{snapshot.session_id}.json"
    raw_snapshot = json.loads(snapshot_path.read_text())
    raw_snapshot["graph"] = _downgrade(raw_snapshot["graph"])
    raw_snapshot["validation"]["node_tools"] = {"files": _dataframe_metadata()}
    snapshot_path.write_text(json.dumps(raw_snapshot))
    raw = json.loads(path.read_text())
    raw.pop("workflow_id")
    raw["platform_document_version"] = 1
    draft_graph = graph.model_dump(mode="json")
    draft_graph["display_name"] = "Unsaved edit"
    _write_draft(store, info.id, draft_graph, raw["artifact_hash"], dirty=True)
    path.write_text(json.dumps(raw))
    draft_path = path.parent / ".bioimageflow/draft.json"
    old_draft = json.loads(draft_path.read_text())
    old_draft["workflow_id"] = "demo"
    draft_path.write_text(json.dumps(old_draft))
    originals = {p: p.read_bytes() for p in (path, draft_path, snapshot_path)}

    _plan, targets, _pending, _errors = store._plan_schema_v2_workflows()
    # Reproduce the old serializer's confirmed transaction, including its digest.
    for target in targets:
        if target["kind"] in {"root_draft", "nested_snapshot"}:
            target["target_payload"]["validation"]["node_tools"]["files"].pop("row_consumption")
            serialized = json.dumps(target["target_payload"], indent=2, sort_keys=True) + "\n"
            target["target_digest"] = "sha256:" + hashlib.sha256(serialized.encode()).hexdigest()
    plan_id = store._prepare_format_targets(targets)
    store._create_schema_v2_backups(plan_id, targets)
    journal = {"version": 2, "confirmed": True, "plan_id": plan_id, "targets": targets}
    store._write_schema_v2_json(store._schema_v2_migration_journal_path, journal)
    journal_bytes = store._schema_v2_migration_journal_path.read_bytes()
    saved = next(t for t in targets if t["kind"] == "saved_workflow")
    store._write_schema_v2_json(path, saved["target_payload"])
    identity = saved["target_payload"]["workflow_id"]

    writer = store._write_schema_v2_json

    def interrupt(destination, payload):
        if destination == snapshot_path:
            raise OSError("interrupted after repaired draft")
        writer(destination, payload)

    monkeypatch.setattr(store, "_write_schema_v2_json", interrupt)
    with pytest.raises(OSError, match="interrupted after repaired draft"):
        store.recover_workflow_format_migration()
    repaired_draft = draft_path.read_bytes()
    assert store._schema_v2_migration_journal_path.read_bytes() == journal_bytes
    restarted = _store(tmp_path)
    restarted.recover_workflow_format_migration()

    assert not restarted._schema_v2_migration_journal_path.exists()
    assert draft_path.read_bytes() == repaired_draft
    draft = json.loads(repaired_draft)
    assert draft["workflow_id"] == identity
    assert draft["graph"]["display_name"] == "Unsaved edit"
    assert draft["draft_revision"] == 4
    assert draft["dirty_against_saved"] is True
    assert draft["validation"]["node_tools"]["files"]["row_consumption"] is None
    assert json.loads(snapshot_path.read_text())["validation"]["node_tools"]["files"]["row_consumption"] is None
    for source, content in originals.items():
        target = next(t for t in targets if store.workspace_dir / t["path"] == source)
        backup = store.workspace_dir / target["backup_path"]
        assert backup.read_bytes() == content
    assert restarted.workflow_format_status().pending_plan_id is None


def test_invalid_late_target_is_diagnosed_before_any_migration_write(tmp_path) -> None:
    store = _store(tmp_path)
    info = store.create_workflow(WorkflowCreate(name="demo"))
    path = Path(info.path)
    raw = json.loads(path.read_text())
    raw["graph"] = _downgrade(raw["graph"])
    path.write_text(json.dumps(raw))
    _write_draft(store, info.id, raw["graph"], raw["artifact_hash"], dirty=False)
    _plan, targets, _pending, _errors = store._plan_schema_v2_workflows()
    draft = next(t for t in targets if t["kind"] == "root_draft")
    draft["target_payload"]["validation"]["node_tools"]["files"]["row_consumption"] = "mapped"
    serialized = json.dumps(draft["target_payload"], indent=2, sort_keys=True) + "\n"
    draft["target_digest"] = "sha256:" + hashlib.sha256(serialized.encode()).hexdigest()
    plan_id = store._prepare_format_targets(targets)
    original = {store.workspace_dir / t["path"]: (store.workspace_dir / t["path"]).read_bytes() for t in targets}

    with pytest.raises(WorkflowMoveRecoveryError) as caught:
        store._commit_format_targets(plan_id, targets)

    message = str(caught.value)
    assert "demo/.bioimageflow/draft.json" in message
    assert "validation.node_tools.files" in message
    assert "DataFrameTool metadata must use null row_consumption" in message
    assert plan_id in message
    assert {p: p.read_bytes() for p in original} == original
    assert not store._schema_v2_migration_journal_path.exists()
    assert not (store.workspace_dir / ".bioimageflow/backups/workflow-format").exists()


@pytest.mark.parametrize("unproven", ["absent", "processing", "other_error"])
def test_old_journal_null_repair_refuses_unproven_or_unrelated_failure(unproven):
    metadata = _dataframe_metadata()
    source = {"validation": {"valid": True, "node_tools": {"files": metadata}}}
    payload = deepcopy(source)
    payload["validation"]["node_tools"]["files"].pop("row_consumption")
    if unproven == "absent":
        metadata.pop("row_consumption")
    elif unproven == "processing":
        metadata.update(tool_type="ProcessingTool", row_consumption="mapped")
    else:
        payload["validation"].pop("valid")
    with pytest.raises(ValidationError) as failure:
        ValidationResult.model_validate(payload["validation"])
    # The editing-document error includes the outer validation location.
    issues = [{**issue, "loc": ("validation", *issue["loc"])} for issue in failure.value.errors()]
    error = ValidationError.from_exception_data(WorkflowDraftResponse.__name__, issues)
    before = deepcopy(payload)
    with pytest.raises(ValidationError):
        restore_omitted_migration_nulls(payload, source, error)
    assert payload == before


def test_migrates_recursive_saved_clean_dirty_and_nested_snapshot_truth(tmp_path) -> None:
    identities: dict[str, str] = {}
    store = _store(tmp_path)
    for workflow_id in ("clean", "dirty"):
        identities[workflow_id] = store.create_workflow(WorkflowCreate(name=workflow_id)).id
        store.save_workflow(
            identities[workflow_id],
            WorkflowSaveBody(graph=_recursive_graph(store.get_workflow(identities[workflow_id]).graph)),
        )

    clean_graph = store.get_workflow(identities["clean"]).graph
    clean_child = clean_graph.nodes[0].workflow
    private_child = clean_child.model_dump(mode="json", by_alias=True, exclude_none=True)
    private_child["nodes"][0]["workflow"]["display_name"] = "Private grandchild"
    private_child_graph = GraphState.model_validate(private_child)
    snapshots = NestedWorkflowSnapshotService(lambda: store)
    opened = snapshots.open_snapshot(
        NestedSnapshotOwner(
            kind="root",
            canvas_id="workflow:clean",
            workflow_id=identities["clean"],
            identity_generation=store.workflow_generation(identities["clean"]),
        ),
        "child",
        clean_child,
    )
    assert opened.snapshot_revision == 0
    opened = snapshots.put_snapshot(
        opened.session_id,
        expected_revision=opened.snapshot_revision,
        graph=private_child_graph,
    )
    assert opened.snapshot_revision == 1
    assert opened.validation.valid is True
    assert store.get_workflow(identities["clean"]).graph == clean_graph
    snapshot_path = (
        store.workspace_dir
        / ".bioimageflow/nested-workflow-snapshots"
        / f"{opened.session_id}.json"
    )
    generation_before = {
        workflow_id: store.workflow_generation(identities[workflow_id]) for workflow_id in ("clean", "dirty")
    }
    snapshot_identity_before = (
        opened.session_id,
        opened.owner,
        opened.parent_node_id,
        opened.snapshot_revision,
    )
    saved_graphs = {
        workflow_id: store.get_workflow(identities[workflow_id]).graph.model_dump(
            mode="json", by_alias=True, exclude_none=True
        )
        for workflow_id in ("clean", "dirty")
    }
    expected_draft_graphs = deepcopy(saved_graphs)
    expected_draft_graphs["dirty"]["nodes"][0]["workflow"]["nodes"][0]["workflow"][
        "display_name"
    ] = "Draft grandchild"

    for workflow_id in ("clean", "dirty"):
        path = store.workflow_dir(identities[workflow_id]) / "workflow.json"
        raw = json.loads(path.read_text())
        raw["graph"] = _downgrade(raw["graph"])
        raw["artifact_hash"] = "sha256:" + ("1" if workflow_id == "clean" else "2") * 64
        path.write_text(json.dumps(raw))
        draft_graph = _downgrade(expected_draft_graphs[workflow_id])
        _write_draft(
            store,
            identities[workflow_id],
            draft_graph,
            raw["artifact_hash"],
            dirty=workflow_id == "dirty",
        )

    raw_snapshot = json.loads(snapshot_path.read_text())
    raw_snapshot["graph"] = _downgrade(private_child)
    snapshot_path.write_text(json.dumps(raw_snapshot))

    migration_sources = [
        *(store.workflow_dir(identities[workflow_id]) / "workflow.json" for workflow_id in ("clean", "dirty")),
        *(
            store.workflow_dir(identities[workflow_id]) / ".bioimageflow/draft.json"
            for workflow_id in ("clean", "dirty")
        ),
        snapshot_path,
    ]
    before = {path: path.read_bytes() for path in migration_sources}
    preview = store.workflow_format_status()
    assert preview.pending_plan_id is not None
    assert {notice.workflow_id for notice in preview.notices if notice.status == "pending"} == {
        "clean",
        "dirty",
    }
    assert {path: path.read_bytes() for path in before} == before
    assert [workflow.id for workflow in store.list_workflows()] == []

    applied = store.apply_workflow_format_migrations(preview.pending_plan_id)
    backup_paths = [Path(path) for notice in applied.notices for path in notice.backup_paths]
    expected_backup_root = (
        store.workspace_dir
        / ".bioimageflow/backups/workflow-format"
        / preview.pending_plan_id.replace(":", "-")
    )
    assert set(backup_paths) == {
        expected_backup_root / path.relative_to(store.workspace_dir) for path in before
    }
    for source, original_bytes in before.items():
        backup = expected_backup_root / source.relative_to(store.workspace_dir)
        assert backup.read_bytes() == original_bytes

    restarted = _store(tmp_path)
    for workflow_id, expected_dirty in (("clean", False), ("dirty", True)):
        document = json.loads((store.workflow_dir(identities[workflow_id]) / "workflow.json").read_text())
        draft = json.loads(
            (store.workflow_dir(identities[workflow_id]) / ".bioimageflow/draft.json").read_text()
        )
        _assert_recursive_schema_v2(document["graph"])
        _assert_recursive_schema_v2(draft["graph"])
        assert document["graph"] == saved_graphs[workflow_id]
        assert draft["graph"] == expected_draft_graphs[workflow_id]
        assert draft["dirty_against_saved"] is expected_dirty
        assert draft["base_saved_revision"] == document["artifact_hash"]
        assert draft["draft_revision"] == 4
        assert document["artifact_hash"] == artifact_hash(
            GraphState.model_validate(saved_graphs[workflow_id]), []
        )
        assert restarted.workflow_generation(identities[workflow_id]) == generation_before[workflow_id]
        reopened_document = restarted.get_workflow(identities[workflow_id])
        assert reopened_document.artifact_hash == document["artifact_hash"]
        reopened_draft = json.loads(
            (restarted.workflow_dir(identities[workflow_id]) / ".bioimageflow/draft.json").read_text()
        )
        assert reopened_draft == draft
        draft_hash = artifact_hash(GraphState.model_validate(draft["graph"]), [])
        if expected_dirty:
            assert draft_hash != document["artifact_hash"]
        else:
            assert draft["graph"] == document["graph"]
            assert draft_hash == document["artifact_hash"]
    reopened_snapshot = NestedWorkflowSnapshotService(lambda: restarted).get_snapshot(
        opened.session_id
    )
    reopened_snapshot_graph = reopened_snapshot.graph.model_dump(
        mode="json", by_alias=True, exclude_none=True
    )
    assert reopened_snapshot_graph == private_child
    assert reopened_snapshot_graph["nodes"][0]["workflow"]["schema_version"] == 2
    assert (
        reopened_snapshot.session_id,
        reopened_snapshot.owner,
        reopened_snapshot.parent_node_id,
        reopened_snapshot.snapshot_revision,
    ) == snapshot_identity_before


def test_interrupted_migration_forward_recovers_and_rejects_forged_target(
    tmp_path, monkeypatch
) -> None:
    identities: dict[str, str] = {}
    store = _store(tmp_path)
    identities["wf"] = store.create_workflow(WorkflowCreate(name="wf")).id
    store.save_workflow(
        identities["wf"], WorkflowSaveBody(graph=_recursive_graph(store.get_workflow(identities["wf"]).graph))
    )
    generation = store.workflow_generation(identities["wf"])
    graph = store.get_workflow(identities["wf"]).graph
    opened = NestedWorkflowSnapshotService(lambda: store).open_snapshot(
        NestedSnapshotOwner(
            kind="root",
            canvas_id="workflow:wf",
            workflow_id=identities["wf"],
            identity_generation=generation,
        ),
        "child",
        graph.nodes[0].workflow,
    )
    snapshot_path = (
        store.workspace_dir
        / ".bioimageflow/nested-workflow-snapshots"
        / f"{opened.session_id}.json"
    )
    path = store.workflow_dir(identities["wf"]) / "workflow.json"
    raw = json.loads(path.read_text())
    raw["graph"] = _downgrade(raw["graph"])
    path.write_text(json.dumps(raw))
    draft_path = store.workflow_dir(identities["wf"]) / ".bioimageflow/draft.json"
    _write_draft(store, identities["wf"], raw["graph"], raw["artifact_hash"], dirty=False)
    raw_snapshot = json.loads(snapshot_path.read_text())
    raw_snapshot["graph"] = _downgrade(raw_snapshot["graph"])
    snapshot_path.write_text(json.dumps(raw_snapshot))
    original_bytes = {
        authority: authority.read_bytes() for authority in (path, draft_path, snapshot_path)
    }
    plan_id = store.workflow_format_status().pending_plan_id
    assert plan_id is not None
    real_apply = store._apply_schema_v2_targets

    def interrupt(targets, *, plan_id):
        assert len(targets) == 3
        [draft_target] = [target for target in targets if target["kind"] == "root_draft"]
        real_apply([draft_target], plan_id=plan_id)
        raise OSError("crash after draft target")

    monkeypatch.setattr(store, "_apply_schema_v2_targets", interrupt)
    with pytest.raises(OSError, match="crash after draft target"):
        store.apply_workflow_format_migrations(plan_id)
    assert store._schema_v2_migration_journal_path.is_file()
    assert path.read_bytes() == original_bytes[path]
    migrated_draft_bytes = draft_path.read_bytes()
    migrated_draft_digest = hashlib.sha256(migrated_draft_bytes).hexdigest()
    _assert_recursive_schema_v2(json.loads(migrated_draft_bytes)["graph"])
    assert snapshot_path.read_bytes() == original_bytes[snapshot_path]
    backup_root = (
        store.workspace_dir / ".bioimageflow/backups/workflow-format" / plan_id.replace(":", "-")
    )
    for authority, content in original_bytes.items():
        assert (backup_root / authority.relative_to(store.workspace_dir)).read_bytes() == content

    restarted = _store(tmp_path)
    restarted.recover_workflow_format_migration()
    assert not restarted._schema_v2_migration_journal_path.exists()
    assert draft_path.read_bytes() == migrated_draft_bytes
    assert hashlib.sha256(draft_path.read_bytes()).hexdigest() == migrated_draft_digest
    document = json.loads(path.read_text())
    draft = json.loads(draft_path.read_text())
    snapshot = NestedWorkflowSnapshotService(lambda: restarted).get_snapshot(opened.session_id)
    _assert_recursive_schema_v2(document["graph"])
    _assert_recursive_schema_v2(draft["graph"])
    assert snapshot.graph.schema_version == 2
    assert snapshot.graph.nodes[0].workflow.schema_version == 2
    assert draft["base_saved_revision"] == document["artifact_hash"]
    assert draft["dirty_against_saved"] is False
    assert draft["draft_revision"] == 4
    assert restarted.workflow_generation(identities["wf"]) == generation
    assert restarted.get_workflow(identities["wf"]).artifact_hash == document["artifact_hash"]
    assert (snapshot.session_id, snapshot.owner, snapshot.snapshot_revision) == (
        opened.session_id,
        opened.owner,
        opened.snapshot_revision,
    )

    forged = {
        "version": 2,
        "confirmed": True,
        "plan_id": "sha256:" + "0" * 64,
        "targets": [
            {
                "kind": "saved_workflow",
                "path": "settings.json",
                "source_digest": "sha256:" + "0" * 64,
                "backup_path": ".bioimageflow/backups/workflow-format/bad/settings.json",
                "target_payload": {},
                "target_digest": "sha256:" + "0" * 64,
            }
        ],
    }
    restarted._schema_v2_migration_journal_path.write_text(json.dumps(forged))
    with pytest.raises(WorkflowMoveRecoveryError, match="not an authorized"):
        restarted.recover_workflow_format_migration()


def test_changed_draft_refuses_preview_without_replacing_any_authority(tmp_path) -> None:
    identities: dict[str, str] = {}
    store = _store(tmp_path)
    identities["pending"] = store.create_workflow(WorkflowCreate(name="pending")).id
    identities["current"] = store.create_workflow(WorkflowCreate(name="current")).id
    pending_path = store.workflow_dir(identities["pending"]) / "workflow.json"
    current_path = store.workflow_dir(identities["current"]) / "workflow.json"
    raw = json.loads(pending_path.read_text())
    raw["graph"] = _downgrade(raw["graph"])
    pending_path.write_text(json.dumps(raw))
    _write_draft(store, identities["pending"], raw["graph"], raw["artifact_hash"], dirty=False)
    draft_path = store.workflow_dir(identities["pending"]) / ".bioimageflow/draft.json"
    plan_id = store.workflow_format_status().pending_plan_id
    assert plan_id is not None
    current_bytes = current_path.read_bytes()
    changed_draft = json.loads(draft_path.read_text())
    changed_draft["updated_at"] = "2026-09-15T10:01:00Z"
    draft_path.write_text(json.dumps(changed_draft))
    pending_bytes = pending_path.read_bytes()
    draft_bytes = draft_path.read_bytes()

    with pytest.raises(WorkflowFormatPlanStaleError, match="review again"):
        store.apply_workflow_format_migrations(plan_id)

    assert pending_path.read_bytes() == pending_bytes
    assert draft_path.read_bytes() == draft_bytes
    assert current_path.read_bytes() == current_bytes
    assert store.get_workflow(identities["current"]).info.id == identities["current"]
    assert store.workflow_format_status().pending_plan_id != plan_id
    assert not (store.workspace_dir / ".bioimageflow/backups/workflow-format").exists()


def test_invalid_editing_artifact_is_reported_separately_from_pending_updates(
    tmp_path,
) -> None:
    identities: dict[str, str] = {}
    store = _store(tmp_path)
    identities["pending"] = store.create_workflow(WorkflowCreate(name="pending")).id
    identities["bad-draft"] = store.create_workflow(WorkflowCreate(name="bad-draft")).id
    pending_path = store.workflow_dir(identities["pending"]) / "workflow.json"
    raw_pending = json.loads(pending_path.read_text())
    raw_pending["graph"] = _downgrade(raw_pending["graph"])
    pending_path.write_text(json.dumps(raw_pending))
    bad_draft_path = store.workflow_dir(identities["bad-draft"]) / ".bioimageflow/draft.json"
    bad_draft_path.parent.mkdir()
    bad_draft_path.write_text("{not json")

    preview = store.workflow_format_status()

    assert preview.pending_plan_id is not None
    assert {(notice.status, notice.workflow_id) for notice in preview.notices} == {
        ("pending", "pending"),
        ("error", "bad-draft"),
    }
    error = next(notice for notice in preview.notices if notice.status == "error")
    assert error.path == str(bad_draft_path)
    assert "editing draft" in error.detail

    applied = store.apply_workflow_format_migrations(preview.pending_plan_id)

    assert {(notice.status, notice.workflow_id) for notice in applied.notices} == {
        ("migrated", "pending"),
        ("error", "bad-draft"),
    }
    assert bad_draft_path.read_text() == "{not json"
