"""FastAPI application factory."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager, nullcontext
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Callable, cast

from bioimageflow.env_manager import configure_wetlands, get_shared_environment_manager
from bioimageflow.paths import get_wetlands_path
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException
from starlette.responses import FileResponse
from starlette.staticfiles import StaticFiles

from bioimageflow_server.models.errors import ErrorResponse, exception_was_logged
from bioimageflow_server.models.settings import Settings, _DEFAULT_MAX_UPLOAD_SIZE
from bioimageflow_server.models.tools import AppConfig
from bioimageflow_server.routers.dev import (
    get_result_store as dev_get_result_store,
    get_tool_registry as dev_get_tool_registry,
    router as dev_router,
)
from bioimageflow_server.routers.datasets import (
    get_datasets_root,
    get_max_upload_size,
    router as datasets_router,
)
from bioimageflow_server.routers.demo_workflows import (
    get_connection_manager as demo_workflows_get_connection_manager,
    get_demo_workflow_service,
    get_execution_manager as demo_workflows_get_execution_manager,
    router as demo_workflows_router,
)
from bioimageflow_server.routers.filesystem import router as filesystem_router
from bioimageflow_server.routers.fiji import (
    get_fiji_launcher,
    get_result_store as fiji_get_result_store,
    get_settings as fiji_get_settings,
    get_workflow_store as fiji_get_workflow_store,
    router as fiji_router,
)
from bioimageflow_server.routers.editor import (
    get_editor_service,
    router as editor_router,
)
from bioimageflow_server.routers.graph import (
    get_execution_manager as graph_get_execution_manager,
    get_storage_path as graph_get_storage_path,
    get_tool_registry as graph_get_tool_registry,
    get_workflow_store as graph_get_workflow_store,
    router as graph_router,
)
from bioimageflow_server.routers.execution import (
    get_execution_manager as execution_get_manager,
    get_storage_path as execution_get_storage_path,
    get_tool_registry as execution_get_tool_registry,
    get_workflow_draft_service as execution_get_workflow_draft_service,
    get_workflow_store as execution_get_workflow_store,
    router as execution_router,
)
from bioimageflow_server.routers.execution_profiles import (
    get_execution_profile_store,
    get_settings as execution_profiles_get_settings,
    router as execution_profiles_router,
)
from bioimageflow_server.routers.executions import (
    get_download_destination_resolver,
    get_execution_coordinator,
    get_preflight_service,
    get_prepared_run_registrar,
    preflight_router as execution_preflight_router,
    router as executions_router,
)
from bioimageflow_server.routers.health import router as health_router
from bioimageflow_server.routers.data_table import router as data_table_router
from bioimageflow_server.routers.napari import (
    get_deployment_mode as napari_get_deployment_mode,
    get_napari_launcher,
    get_result_store as napari_get_result_store,
    get_workflow_store as napari_get_workflow_store,
    router as napari_router,
)
from bioimageflow_server.routers.napari_environments import (
    get_napari_environment_service,
    get_napari_resolver_service,
    get_viewer_preference_store as napari_get_viewer_preference_store,
    router as napari_environments_router,
)
from bioimageflow_server.routers.nested_workflow_snapshots import (
    get_execution_manager as nested_snapshots_get_execution_manager,
    get_nested_workflow_snapshot_service,
    get_workflow_draft_service as nested_get_workflow_draft_service,
    get_viewer_preference_store as nested_get_viewer_preference_store,
    get_workflow_store as nested_get_workflow_store,
    router as nested_workflow_snapshots_router,
)
from bioimageflow_server.routers.nodes import (
    get_result_store,
    get_thumbnail_manager,
    get_workflow_store as nodes_get_workflow_store,
    router as nodes_router,
)
from bioimageflow_server.routers.settings import (
    get_output_view_probe_path as settings_get_output_view_probe_path,
    get_resolved_workspace_path as settings_get_resolved_workspace_path,
    get_settings_store as settings_get_store,
    router as settings_router,
)
from bioimageflow_server.routers.tools import (
    get_deployment_mode,
    get_package_catalog,
    get_known_packages,
    get_package_installer,
    get_tool_environment_service,
    get_tool_registry,
    get_unsafe_webapp_features_enabled,
    get_workflow_root,
    get_workflow_store as tools_get_workflow_store,
    router as tools_router,
)
from bioimageflow_server.routers.workflows import (
    get_connection_manager as workflows_get_connection_manager,
    get_execution_manager as workflows_get_execution_manager,
    get_execution_registry as workflows_get_execution_registry,
    get_execution_coordinator as workflows_get_execution_coordinator,
    get_workflow_store as workflows_get_workflow_store,
    get_workflow_source_service,
    get_viewer_preference_store as workflows_get_viewer_preference_store,
    get_nested_workflow_snapshot_service as workflows_get_nested_snapshot_service,
    get_settings as workflows_get_settings,
    router as workflows_router,
)
from bioimageflow_server.routers.workflow_drafts import (
    get_connection_manager as workflow_drafts_get_connection_manager,
    get_execution_manager as workflow_drafts_get_execution_manager,
    get_workflow_draft_service,
    router as workflow_drafts_router,
)
from bioimageflow_server.routers.workflow_draft_operations import (
    get_connection_manager as workflow_draft_operations_get_connection_manager,
    get_execution_manager as workflow_draft_operations_get_execution_manager,
    get_tool_registry as workflow_draft_operations_get_tool_registry,
    get_workflow_draft_service as get_workflow_draft_operations_service,
    router as workflow_draft_operations_router,
)
from bioimageflow_server.routers.workspace import (
    get_workspace_service,
    router as workspace_router,
)
from bioimageflow_server.services.execution import (
    ExecutionManager,
)
from bioimageflow_server.services.execution_profiles import ExecutionProfileStore
from bioimageflow_server.services.distributed_execution_integration import (
    AuthorizedUploadResolver,
    DraftWorkflowResolver,
    ExecutionDownloadDestinationResolver,
    PlatformExecutionProfileResolver,
    PlatformPreparedRunRegistrar,
    create_preflight_service,
)
from bioimageflow_server.services.execution_preflight import PreparedSubmissionTokenManager
from bioimageflow_server.services.execution_registry import ExecutionRegistry
from bioimageflow_server.services.workflow_identity_migration import (
    workflow_identity_reference_artifacts,
)
from bioimageflow_server.services.execution_runtime import (
    ExecutionCoordinator,
    open_public_submitted_run,
)
from bioimageflow_server.services.agent_workspace_context import ensure_agent_workspace_context
from bioimageflow_server.services.editor import EditorService
from bioimageflow_server.services.fiji_launcher import FijiLauncher
from bioimageflow_server.services.demo_workflows import DemoWorkflowService
from bioimageflow_server.services.known_packages import KnownPackagesService
from bioimageflow_server.services.napari_launcher import NapariLauncher, NapariLauncherPool
from bioimageflow_server.services.napari_environments import NapariEnvironmentService
from bioimageflow_server.services.napari_resolver import NapariResolverService
from bioimageflow_server.services.nested_workflow_snapshot import (
    NestedWorkflowSnapshotService,
)
from bioimageflow_server.services.package_catalog import PackageCatalogService
from bioimageflow_server.services.package_installer import (
    PackageNetworkError,
    PypiPackageInstaller,
)
from bioimageflow_server.services.pypi_versions import PyPIVersionService
from bioimageflow_server.services.result_store import ResultStoreService
from bioimageflow_server.services.settings_store import SettingsStore
from bioimageflow_server.services.thumbnail_manager import ThumbnailManager
from bioimageflow_server.services.tool_environments import ToolEnvironmentService
from bioimageflow_server.services.tool_hot_reload import ToolHotReloadService
from bioimageflow_server.services.tool_registry import ToolRegistryService
from bioimageflow_server.services.workflow_store import (
    WorkflowFormatRecoveryError,
    WorkflowIdentityConflictError,
    WorkflowMoveRecoveryError,
    WorkflowStoreService,
)
from bioimageflow_server.services.workflow_sources import WorkflowSourceService
from bioimageflow_server.services.workflow_move_recovery import WorkflowMoveRecoveryService
from bioimageflow_server.services.workflow_draft import WorkflowDraftService
from bioimageflow_server.services.workflow_context import normalize_workflow_storage_path
from bioimageflow_server.services.viewer_preferences import ViewerPreferenceStore
from bioimageflow_server.services.workspace import WorkspaceService
from bioimageflow_server.version import get_application_version
from bioimageflow_server.ws import (
    ConnectionManager,
    attach_ws_log_handler,
    register_ws,
)

APPLICATION_VERSION = get_application_version()

_STATUS_TO_ERROR: dict[int, str] = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    413: "file_too_large",
    415: "unsupported_media_type",
    422: "validation_error",
    423: "locked",
    500: "internal_server_error",
    502: "bad_gateway",
    503: "service_unavailable",
}

_logger = logging.getLogger(__name__)


def _log_http_exception(request: Request, exc: HTTPException, body: ErrorResponse) -> None:
    """Log HTTP errors that represent operational failures or security-relevant rejects."""
    if exception_was_logged(exc):
        return
    status = exc.status_code
    if status >= 500:
        level = logging.ERROR
    elif status in {400, 403, 413, 415} and body.error in {
        "path_traversal",
        "file_too_large",
        "unsupported_media_type",
    }:
        level = logging.WARNING
    else:
        return

    cause = exc.__cause__
    _logger.log(
        level,
        "HTTP %s returned for %s %s: error=%s detail=%s",
        status,
        request.method,
        request.url.path,
        body.error,
        body.detail,
        exc_info=cause,
    )


def create_app(config: AppConfig | None = None) -> FastAPI:
    if config is None:
        config = AppConfig(settings_store=SettingsStore.default())

    _deployment_mode = (
        config.deployment_mode if config.deployment_mode in ("desktop", "webapp") else "desktop"
    )
    settings_store = config.settings_store
    if settings_store is not None and settings_store.deployment_mode != _deployment_mode:
        raise ValueError("SettingsStore deployment mode must match AppConfig deployment mode")

    from bioimageflow.paths import get_tool_store_path

    tool_store_path = get_tool_store_path()
    tool_store_path.mkdir(parents=True, exist_ok=True)

    # Configure the process-wide BioImageFlow/Wetlands manager before any
    # service can initialize it through a direct get_shared_environment_manager()
    # call. Plain Wetlands defaults to cwd-relative ./wetlands; BioImageFlow
    # state must instead follow bioimageflow.paths.
    configure_wetlands(root=get_wetlands_path())

    # Build the package services graph up front so the lifespan hook can
    # close owned resources (e.g. the PyPI httpx client).
    registry = config.tool_registry or ToolRegistryService()
    if config.tool_registry is None:
        registry.scan_tool_store(tool_store_path)

    # Resolve Settings once: a loaded SettingsStore wins, then caller-supplied
    # settings, then a minimal default. Used for the initial services graph;
    # request-time settings still go through _live_settings().
    try:
        store_settings = settings_store.get() if settings_store is not None else None
    except RuntimeError:
        store_settings = None
    resolved_settings: Settings = (
        store_settings or config.settings or Settings(deployment_mode=_deployment_mode)
    )
    resolved_settings.deployment_mode = _deployment_mode
    execution_profile_store = config.execution_profile_store
    if execution_profile_store is None and settings_store is not None:
        execution_profile_store = ExecutionProfileStore(
            settings_store.path.parent / "execution_profiles.json",
            editable=_deployment_mode == "desktop",
        )
    napari_environment_service = config.napari_environment_service
    viewer_preference_store = config.viewer_preference_store
    if viewer_preference_store is None and settings_store is not None:
        viewer_preference_store = ViewerPreferenceStore(
            settings_store.path.with_name("viewer-preferences.json")
        )
    if napari_environment_service is None and settings_store is not None:
        wetlands_root = get_wetlands_path()
        napari_environment_service = NapariEnvironmentService(
            settings_store,
            managed_singleton_roots=(
                wetlands_root / "environments" / "napari",
                wetlands_root / "pixi" / "workspaces" / "napari",
            ),
            preference_store=viewer_preference_store,
            environment_manager_provider=(
                config.napari_environment_manager_provider or get_shared_environment_manager
            ),
            reference_cleanup=(
                config.napari_environment_reference_cleanup
                or (
                    viewer_preference_store.clear_environment
                    if viewer_preference_store is not None
                    else None
                )
            ),
        )
    elif napari_environment_service is not None:
        if (
            napari_environment_service.preference_store is None
            and viewer_preference_store is not None
        ):
            napari_environment_service.preference_store = viewer_preference_store
        if napari_environment_service.reference_cleanup is None:
            napari_environment_service.reference_cleanup = (
                config.napari_environment_reference_cleanup
                or (
                    viewer_preference_store.clear_environment
                    if viewer_preference_store is not None
                    else None
                )
            )

    def _live_settings() -> Settings:
        if settings_store is not None:
            return settings_store.get()
        resolved_settings.deployment_mode = _deployment_mode
        return resolved_settings

    # Always provide a ConnectionManager in the default app. Production launch
    # paths use create_app() directly, so leaving this optional silently drops
    # progress / node_state / execution_complete events.
    ws_manager = config.connection_manager or ConnectionManager()
    event_bus: Any = ws_manager
    workspace_service = WorkspaceService(
        settings=resolved_settings,
        deployment_mode=cast(Any, _deployment_mode),
        workspace_path=config.workspace_path,
        workspaces_root=config.workspaces_root,
        user_id=config.user_id,
        workflow_root=(
            config.workflow_store.root_dir
            if config.workflow_store is not None
            else config.workflow_root
        ),
    )
    workspace_path = workspace_service.workspace_path()
    stateless_storage_path = normalize_workflow_storage_path(
        config.storage_path or workspace_path / ".bioimageflow" / "runtime"
    )
    assert stateless_storage_path is not None

    result_store = config.result_store or ResultStoreService(
        storage_path=stateless_storage_path,
        tool_registry=registry,
    )
    workflow_root = config.workflow_root or workspace_path / "workflows"
    workflow_store = config.workflow_store or WorkflowStoreService(
        root_dir=workflow_root,
        tool_registry=registry,
        new_workflow_execution=lambda: _live_settings().new_workflow_execution,
    )

    def _configure_workflow_identity_migration(store: WorkflowStoreService) -> None:
        preferences_path = (
            viewer_preference_store.path if viewer_preference_store is not None else None
        )
        store.configure_identity_migration_artifacts(
            lambda identities: workflow_identity_reference_artifacts(
                store.workspace_dir,
                identities,
                viewer_preferences_path=preferences_path,
            ),
            {"viewer_preferences": preferences_path} if preferences_path is not None else {},
        )

    _configure_workflow_identity_migration(workflow_store)
    workflow_store_cache: dict[str, WorkflowStoreService] = {str(workflow_root): workflow_store}
    request_workflow_store: ContextVar[WorkflowStoreService | None] = ContextVar(
        "bioimageflow_request_workflow_store", default=None,
    )
    workflow_store_initializer: Callable[[WorkflowStoreService], None] | None = None

    def _register_workflow_custom_tools(store: WorkflowStoreService) -> None:
        for workflow_info in store.list_workflows():
            custom_tools_root = store.workflow_tools_dir(workflow_info.id or workflow_info.name)
            if custom_tools_root.exists():
                registry.register_custom_tools_directory(custom_tools_root)

    def _current_workspace_service() -> WorkspaceService:
        workspace_service.settings = _live_settings()
        return workspace_service

    def _current_workflow_root() -> Path:
        current_workspace = _current_workspace_service().workspace_path()
        return config.workflow_root or current_workspace / "workflows"

    def _current_stateless_storage_path() -> Path:
        live_storage_path = normalize_workflow_storage_path(
            config.storage_path
            or _current_workspace_service().workspace_path() / ".bioimageflow" / "runtime"
        )
        assert live_storage_path is not None
        return live_storage_path

    def _current_workflow_store() -> WorkflowStoreService:
        bound = request_workflow_store.get()
        if bound is not None:
            return bound
        if config.workflow_store is not None:
            return workflow_store
        current_root = _current_workflow_root()
        cache_key = str(current_root)
        cached = workflow_store_cache.get(cache_key)
        if cached is None:
            cached = WorkflowStoreService(
                root_dir=current_root,
                tool_registry=registry,
                new_workflow_execution=lambda: _live_settings().new_workflow_execution,
            )
            _configure_workflow_identity_migration(cached)
            workflow_store_cache[cache_key] = cached
            try:
                if workflow_store_initializer is not None:
                    workflow_store_initializer(cached)
            except Exception:
                workflow_store_cache.pop(cache_key, None)
                raise
            if hot_reload is not None:
                hot_reload.add_watch_root(current_root)
        return cached

    configure_workflow_event_owner = getattr(ws_manager, "set_workflow_workspace_provider", None)
    if callable(configure_workflow_event_owner):
        configure_workflow_event_owner(
            lambda: str(_current_workflow_store().workspace_dir.resolve(strict=False))
        )

    workflow_draft_service = WorkflowDraftService(
        _current_workflow_store,
    )
    nested_workflow_snapshot_service = NestedWorkflowSnapshotService(
        _current_workflow_store,
        fallback_storage_path_provider=_current_stateless_storage_path,
    )
    distributed_tokens: PreparedSubmissionTokenManager | None = None
    distributed_coordinator: ExecutionCoordinator | None = None
    distributed_registry: ExecutionRegistry | None = None
    distributed_preflight: Any | None = None
    distributed_registrar: PlatformPreparedRunRegistrar | None = None
    distributed_downloads: ExecutionDownloadDestinationResolver | None = None
    if execution_profile_store is not None:

        def managed_execution_results() -> Path:
            return (
                _current_workflow_store().workspace_dir
                / ".bioimageflow"
                / "execution_exports"
            )

        profile_resolver = PlatformExecutionProfileResolver(
            execution_profile_store,
            local_storage_path=lambda workflow_id: _current_workflow_store().get_storage_path(
                workflow_id
            ),
        )
        distributed_tokens = PreparedSubmissionTokenManager()
        distributed_registry = ExecutionRegistry(
            lambda: _current_workflow_store().workspace_dir
        )
        execution_profile_store.set_reference_checker(
            lambda profile_id: any(
                snapshot.profile_id == profile_id
                for snapshot in distributed_registry.non_terminal()
            )
        )
        distributed_coordinator = ExecutionCoordinator(
            distributed_registry,
            reconnector=open_public_submitted_run,
            publisher=ws_manager,
        )
        distributed_preflight = create_preflight_service(
            workflows=DraftWorkflowResolver(
                workflow_draft_service,
                registry,
            ),
            profiles=profile_resolver,
            uploads=AuthorizedUploadResolver(
                deployment_mode=_deployment_mode,
                datasets_root=config.datasets_root or workspace_path / "datasets",
            ),
            tokens=distributed_tokens,
        )
        distributed_downloads = ExecutionDownloadDestinationResolver(managed_execution_results)
        distributed_registrar = PlatformPreparedRunRegistrar(
            distributed_coordinator,
            profile_resolver,
            distributed_downloads,
        )
    workflow_source_service = WorkflowSourceService(
        _current_workflow_store,
        deployment_mode_provider=lambda: _deployment_mode,
        unsafe_webapp_features_provider=lambda: bool(_live_settings().unsafe_webapp_features),
        has_open_nested_editor=nested_workflow_snapshot_service.has_open_at_or_below,
    )
    workflow_move_recovery_service = WorkflowMoveRecoveryService(
        _current_workflow_store,
        nested_workflow_snapshot_service,
        viewer_preference_store,
    )
    napari_resolver_service = config.napari_resolver_service
    if (
        napari_resolver_service is None
        and napari_environment_service is not None
        and viewer_preference_store is not None
    ):
        napari_resolver_service = NapariResolverService(
            napari_environment_service,
            viewer_preference_store,
            result_store,
            _current_workflow_store,
        )
    initialized_workflow_stores: set[str] = set()
    pending_demo_installs: dict[str, WorkflowStoreService] = {}
    demo_initialization_lock = asyncio.Lock()

    def _initialize_workflow_store(store: WorkflowStoreService) -> None:
        key = str(store.root_dir)
        if key in initialized_workflow_stores:
            return
        is_new_workspace = not store.root_dir.exists()
        workflow_move_recovery_service.recover_pending_move()
        store.recover_workflow_format_migration()
        store.workflow_format_status()
        try:
            nested_workflow_snapshot_service.cleanup_orphaned_snapshots()
        except Exception as exc:  # noqa: BLE001
            _logger.warning(
                "Retained nested snapshot orphan cleanup failed at startup: %r",
                exc,
                exc_info=exc,
            )
        if is_new_workspace:
            # Persist the new-root decision even if first-time package setup
            # fails offline. Explicit Install demos remains available to retry.
            store.root_dir.mkdir(parents=True, exist_ok=True)
            pending_demo_installs[key] = store
        _register_workflow_custom_tools(store)
        initialized_workflow_stores.add(key)

    workflow_store_initializer = _initialize_workflow_store

    # Keep factory-only consumers compatible without exposing tools from an
    # identity whose durable move still needs startup recovery. The lifespan
    # path always performs the full recovery/cleanup/registration sequence.
    if workflow_store.pending_workflow_move() is None:
        _register_workflow_custom_tools(workflow_store)

    thumbnail_manager = config.thumbnail_manager or ThumbnailManager(
        cache_dir=stateless_storage_path / ".thumbnails",
        connection_manager=ws_manager,
    )

    known = config.known_packages or KnownPackagesService.default()
    pypi = config.pypi_versions or PyPIVersionService()
    _owns_pypi = config.pypi_versions is None

    if config.disable_hot_reload:
        hot_reload: ToolHotReloadService | None = None
    else:
        hot_reload = ToolHotReloadService(
            registry=registry,
            connection_manager=ws_manager,
        )

    if config.package_installer is not None:
        installer = config.package_installer
    else:
        installer = PypiPackageInstaller(
            tool_store=tool_store_path,
            registry=registry,
            pypi=pypi,
            hot_reload=hot_reload,
        )

    catalog = config.package_catalog or PackageCatalogService(
        registry=registry, known=known, pypi=pypi
    )

    async def _install_pending_demos(
        store: WorkflowStoreService, *, refresh_catalog: bool = True,
    ) -> None:
        key = str(store.root_dir)
        if key not in pending_demo_installs:
            return
        async with demo_initialization_lock:
            if key not in pending_demo_installs:
                return
            try:
                await DemoWorkflowService(store, registry).install_with_packages(installer)
            except Exception as exc:  # noqa: BLE001 — first-time demos must not prevent startup
                _logger.warning(
                    "Demo setup failed for %s; retry Install demos in Storage preferences: %s",
                    store.root_dir, exc, exc_info=exc,
                )
            # Cancellation retains pending ownership; ordinary failure settles
            # it so every request/restart does not repeat network installation.
            pending_demo_installs.pop(key, None)
            if refresh_catalog:
                try:
                    await catalog.refresh()
                except Exception:
                    _logger.warning("Demo package catalog refresh failed", exc_info=True)

    def _protected_tool_environment_names() -> set[str]:
        if napari_environment_service is None:
            return set()
        protected: set[str] = set()
        for item in napari_environment_service.snapshot().environments:
            protected.add(item.name)
            if item.managed is not None:
                protected.add(item.managed.wetlands_name)
        return protected

    tool_environment_service = config.tool_environment_service or ToolEnvironmentService(
        registry=registry,
        catalog=catalog,
        connection_manager=ws_manager,
        protected_environment_names=_protected_tool_environment_names,
    )

    if config.execution_manager is not None:
        execution_manager: Any = config.execution_manager
    else:
        async def _retain_local_execution(context: Any) -> None:
            if distributed_registrar is not None:
                await distributed_registrar.register_local(context, execution_manager)

        def _tool_environment_manager() -> Any | None:
            return getattr(tool_environment_service, "manager", None)

        execution_manager = ExecutionManager(
            event_bus=event_bus,
            tool_registry=registry,
            storage_path=stateless_storage_path,
            environment_manager_provider=_tool_environment_manager,
            processing_environment_lock=getattr(
                tool_environment_service,
                "processing_environment_lock",
                None,
            ),
            environment_replacement_authorizer=getattr(
                tool_environment_service,
                "can_replace_processing_environment",
                None,
            ),
            retained_execution_started=_retain_local_execution,
            managed_result_root=(
                distributed_downloads.resolve if distributed_downloads is not None else None
            ),
        )

    workflow_draft_service.set_output_warning_provider(
        getattr(execution_manager, "output_planning_warnings", None)
    )

    # Always instantiate a launcher (cheap config + state). The expensive
    # Conda solve is deferred to the first /napari/open call.
    napari_launcher = config.napari_launcher or NapariLauncher(
        connection_manager=ws_manager,
    )
    napari_lifecycle: NapariLauncher | NapariLauncherPool = (
        config.napari_launcher_pool or napari_launcher
    )
    if (
        config.napari_launcher_pool is None
        and napari_environment_service is not None
        and settings_store is not None
    ):
        napari_lifecycle = NapariLauncherPool(
            napari_environment_service.snapshot,
            legacy_launcher=napari_launcher,
            connection_manager=ws_manager,
            config_root=settings_store.path.parent / "napari",
            managed_environment_provider=(
                config.napari_environment_manager_provider().environment
                if config.napari_environment_manager_provider is not None
                else None
            ),
        )
    if napari_environment_service is not None and isinstance(napari_lifecycle, NapariLauncherPool):
        napari_environment_service.set_launcher_pool(napari_lifecycle)
    fiji_launcher = config.fiji_launcher or FijiLauncher(settings_provider=_live_settings)

    editor_service = config.editor_service or EditorService(
        settings_provider=_live_settings,
        workspace_path_provider=lambda: _current_workspace_service().workspace_path(),
        tool_store_path_provider=lambda: registry.tool_store_path() or tool_store_path,
    )

    ws_log_handler = None

    @asynccontextmanager
    async def _lifespan(_app: FastAPI):
        # Settings must load before catalog.refresh() so any settings the
        # catalog might consult (tool_store_path, etc.) are in place.
        if settings_store is not None:
            await settings_store.load()
        if (
            napari_environment_service is not None
            and napari_environment_service.store.deployment_mode == "desktop"
        ):
            await napari_environment_service.recover_pending_environment_forget()
            await napari_environment_service.initialize_registry()
            await napari_environment_service.reconcile_managed_operations()
        if execution_profile_store is not None:
            profiles = await execution_profile_store.load()
            if settings_store is not None:
                await settings_store.ensure_default_execution_target(
                    {profile.id for profile in profiles if profile.enabled}
                )
        if distributed_registry is not None:
            await asyncio.to_thread(distributed_registry.migrate)
        if distributed_coordinator is not None:
            await distributed_coordinator.start()
        current_workflow_store = _current_workflow_store()
        await asyncio.to_thread(_initialize_workflow_store, current_workflow_store)
        await _install_pending_demos(current_workflow_store, refresh_catalog=False)
        try:
            await asyncio.to_thread(ensure_agent_workspace_context, workspace_path)
        except Exception as exc:  # noqa: BLE001
            logging.getLogger(__name__).warning(
                "Agent workspace context setup failed: %r",
                exc,
                exc_info=exc,
            )

        try:
            await catalog.refresh()
        except PackageNetworkError as exc:
            logging.getLogger(__name__).warning(
                "Initial PyPI refresh failed (%s); package list falls back to installed-only",
                exc,
            )
        except Exception as exc:  # noqa: BLE001
            logging.getLogger(__name__).warning("Initial PyPI refresh crashed: %r", exc)

        nonlocal ws_log_handler
        if ws_manager is not None:
            loop = asyncio.get_running_loop()
            ws_manager._loop = loop
            ws_log_handler = attach_ws_log_handler(ws_manager, loop)

        start_standard_refresh = getattr(
            tool_environment_service,
            "start_standard_environment_refresh",
            None,
        )
        if callable(start_standard_refresh):
            start_standard_refresh()

        # Hot-reload watcher starts AFTER the registry has been populated
        # by scan_tool_store() (which runs synchronously above) so the
        # observer never races the initial load.
        hot_reload_started = False
        if hot_reload is not None:
            try:
                await hot_reload.start(tool_store_path)
                hot_reload.add_watch_root(workflow_root)
                hot_reload_started = True
            except Exception as exc:  # noqa: BLE001
                logging.getLogger(__name__).warning(
                    "Tool hot-reload failed to start: %r",
                    exc,
                    exc_info=exc,
                )

        try:
            yield
        finally:
            close_execution = getattr(execution_manager, "close", None)
            if callable(close_execution):
                try:
                    await close_execution()
                except Exception:
                    _logger.exception("Execution shutdown remains pending")
            close_tool_environments = getattr(tool_environment_service, "close", None)
            if callable(close_tool_environments):
                try:
                    await close_tool_environments()
                except Exception:
                    _logger.exception("Processing environment shutdown remains pending")
            retry_resource_cleanup = getattr(execution_manager, "retry_resource_cleanup", None)
            if callable(retry_resource_cleanup):
                try:
                    await asyncio.to_thread(retry_resource_cleanup)
                except Exception:
                    _logger.exception("Controller scope shutdown remains pending")
            if distributed_coordinator is not None:
                await distributed_coordinator.close()
            if distributed_tokens is not None:
                await distributed_tokens.close()
            if napari_environment_service is not None:
                await napari_environment_service.close()
            # Napari shutdown FIRST: it may take up to 5s (kill timeout)
            # and must run before the WS log handler is detached so the
            # final environment_status: stopped event reaches clients.
            try:
                if isinstance(napari_lifecycle, NapariLauncherPool):
                    await napari_lifecycle.shutdown_all()
                else:
                    await napari_lifecycle.shutdown()
            except Exception as exc:  # noqa: BLE001
                logging.getLogger(__name__).exception(
                    "napari_launcher.shutdown() raised during lifespan: %r",
                    exc,
                )
            try:
                await thumbnail_manager.shutdown()
            except Exception as exc:  # noqa: BLE001
                logging.getLogger(__name__).exception(
                    "thumbnail_manager.shutdown() raised during lifespan: %r",
                    exc,
                )
            try:
                shutdown_editor = getattr(editor_service, "shutdown", None)
                if callable(shutdown_editor):
                    await shutdown_editor()
            except Exception as exc:  # noqa: BLE001
                logging.getLogger(__name__).exception(
                    "editor_service.shutdown() raised during lifespan: %r",
                    exc,
                )
            if hot_reload is not None and hot_reload_started:
                try:
                    await hot_reload.stop()
                except Exception:  # noqa: BLE001
                    logging.getLogger(__name__).warning(
                        "Tool hot-reload failed to stop cleanly",
                        exc_info=True,
                    )
            if ws_manager is not None:
                if ws_log_handler is not None:
                    logging.getLogger("bioimageflow").removeHandler(ws_log_handler)
                    logging.getLogger("wetlands").removeHandler(ws_log_handler)
                ws_manager._loop = None
            if settings_store is not None:
                await settings_store.flush()
            if execution_profile_store is not None:
                await execution_profile_store.flush()
            if _owns_pypi:
                await pypi.aclose()

    app = FastAPI(
        title="BioImageFlow Server",
        version=APPLICATION_VERSION,
        lifespan=_lifespan,
    )

    workspace_mutation_request_lock = asyncio.Lock()

    def _workflow_move_recovery_response(request: Request, exc: WorkflowMoveRecoveryError) -> JSONResponse:
        code = (
            "workflow_format_recovery_required"
            if isinstance(exc, WorkflowFormatRecoveryError)
            else "workflow_move_recovery_required"
        )
        body = ErrorResponse(error=code, detail=str(exc))
        error = HTTPException(status_code=503, detail=body.model_dump())
        error.__cause__ = exc
        _log_http_exception(request, error, body)
        return JSONResponse(status_code=503, content=body.model_dump())

    @app.middleware("http")
    async def pending_workflow_move_fence(request: Request, call_next: Any) -> Any:
        if request.url.path.startswith("/api/v1/"):
            # A workspace switch can discover a new root through synchronous
            # consumers. Await its setup before reads can expose the demos.
            try:
                store = _current_workflow_store()
                await _install_pending_demos(store)
            except WorkflowMoveRecoveryError as exc:
                return _workflow_move_recovery_response(request, exc)
        if request.method not in {"POST", "PUT", "PATCH", "DELETE"} or not (
            request.url.path.startswith("/api/v1/")
        ):
            return await call_next(request)
        # Draft mutations already serialize admission through the execution
        # manager. A Run only bypasses the workspace request lock when that
        # admission is already occupied, allowing the router to report the
        # conflict immediately. The first Run remains serialized with moves.
        internally_admitted = request.url.path.startswith("/api/v1/workflow-drafts/") or (
            request.url.path == "/api/v1/execution/run"
            and bool(getattr(execution_manager, "is_running", False))
        )
        request_lock = nullcontext() if internally_admitted else workspace_mutation_request_lock
        async with request_lock:
            try:
                _current_workflow_store().ensure_workflow_mutations_available()
            except WorkflowMoveRecoveryError as exc:
                return _workflow_move_recovery_response(request, exc)
            return await call_next(request)

    @app.middleware("http")
    async def bind_workflow_request_owner(request: Request, call_next: Any) -> Any:
        if not request.url.path.startswith("/api/v1/"):
            return await call_next(request)
        try:
            selected_store = _current_workflow_store()
        except WorkflowMoveRecoveryError as exc:
            return _workflow_move_recovery_response(request, exc)
        expected_workspace = request.headers.get("X-BioImageFlow-Workspace")
        if expected_workspace is not None and (
            Path(expected_workspace).expanduser().resolve(strict=False)
            != selected_store.workspace_dir.resolve(strict=False)
        ):
            body = ErrorResponse(
                error="workflow_workspace_conflict",
                detail="The workflow operation belongs to a different workspace.",
            )
            return JSONResponse(status_code=409, content=body.model_dump())
        token = request_workflow_store.set(selected_store)
        try:
            return await call_next(request)
        finally:
            request_workflow_store.reset(token)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        allow_private_network=True,
    )

    @app.exception_handler(HTTPException)
    async def http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
        # Routers may pass `detail` as a dict {"error": "<code>", "detail": "..."}
        # to override the default code mapping (e.g., "path_traversal" on 400).
        detail_obj: object = exc.detail
        if isinstance(detail_obj, dict):
            detail_dict = cast(dict[str, Any], detail_obj)
            if "error" in detail_dict:
                raw_details = detail_dict.get("details")
                body = ErrorResponse(
                    error=detail_dict["error"],
                    detail=str(detail_dict.get("detail", "")),
                    field=detail_dict.get("field"),
                    details=raw_details if isinstance(raw_details, dict) else None,
                )
            else:
                error_code = _STATUS_TO_ERROR.get(exc.status_code, "error")
                body = ErrorResponse(
                    error=error_code,
                    detail=str(exc.detail),
                )
        else:
            error_code = _STATUS_TO_ERROR.get(exc.status_code, "error")
            body = ErrorResponse(
                error=error_code,
                detail=str(exc.detail),
            )
        _log_http_exception(request, exc, body)
        return JSONResponse(status_code=exc.status_code, content=body.model_dump())

    @app.exception_handler(WorkflowMoveRecoveryError)
    async def workflow_move_recovery_exception_handler(
        request: Request,
        exc: WorkflowMoveRecoveryError,
    ) -> JSONResponse:
        return _workflow_move_recovery_response(request, exc)

    @app.exception_handler(WorkflowIdentityConflictError)
    async def workflow_identity_conflict_exception_handler(
        request: Request,
        exc: WorkflowIdentityConflictError,
    ) -> JSONResponse:
        return await http_exception_handler(
            request,
            HTTPException(
                status_code=409,
                detail={"error": "workflow_identity_conflict", "detail": str(exc)},
            ),
        )

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        errors = exc.errors()
        # Use the first error's location as the field hint
        first = errors[0] if errors else {}
        loc = first.get("loc", ())
        field_name = ".".join(str(part) for part in loc) if loc else None
        detail = first.get("msg", "Validation error")
        body = ErrorResponse(
            error="validation_error",
            detail=detail,
            field=field_name,
        )
        return JSONResponse(status_code=422, content=body.model_dump())

    # ---- WebSocket layer ------------------------------------------------
    if ws_manager is not None:
        register_ws(
            app,
            ws_manager,
            status_provider=execution_manager.get_status
            if hasattr(execution_manager, "get_status")
            else None,
        )
        app.state.connection_manager = ws_manager

    app.include_router(health_router, prefix="/api/v1")
    app.include_router(tools_router, prefix="/api/v1")
    if config.enable_dev_router:
        app.include_router(dev_router, prefix="/api/v1")
    app.include_router(filesystem_router, prefix="/api/v1")
    app.include_router(editor_router, prefix="/api/v1")
    app.include_router(graph_router, prefix="/api/v1")
    app.include_router(datasets_router, prefix="/api/v1")
    app.include_router(demo_workflows_router, prefix="/api/v1")
    app.include_router(execution_router, prefix="/api/v1")
    if execution_profile_store is not None:
        app.include_router(execution_profiles_router, prefix="/api/v1")
        app.dependency_overrides[get_execution_profile_store] = lambda: execution_profile_store
        app.dependency_overrides[execution_profiles_get_settings] = _live_settings
    if (
        distributed_coordinator is not None
        and distributed_preflight is not None
        and distributed_registrar is not None
        and distributed_downloads is not None
    ):
        app.include_router(execution_preflight_router, prefix="/api/v1")
        app.include_router(executions_router, prefix="/api/v1")
        app.dependency_overrides[get_execution_coordinator] = lambda: distributed_coordinator
        app.dependency_overrides[get_preflight_service] = lambda: distributed_preflight
        app.dependency_overrides[get_prepared_run_registrar] = lambda: distributed_registrar
        app.dependency_overrides[get_download_destination_resolver] = lambda: distributed_downloads
    app.include_router(nested_workflow_snapshots_router, prefix="/api/v1")
    app.include_router(workspace_router, prefix="/api/v1")
    app.include_router(workflow_draft_operations_router, prefix="/api/v1")
    app.include_router(workflow_drafts_router, prefix="/api/v1")
    app.include_router(workflows_router, prefix="/api/v1")
    app.include_router(napari_router, prefix="/api/v1")
    if napari_environment_service is not None:
        app.include_router(napari_environments_router, prefix="/api/v1")
        app.dependency_overrides[get_napari_environment_service] = lambda: (
            napari_environment_service
        )
        if viewer_preference_store is not None:
            app.dependency_overrides[napari_get_viewer_preference_store] = lambda: (
                viewer_preference_store
            )
        if napari_resolver_service is not None:
            app.dependency_overrides[get_napari_resolver_service] = lambda: napari_resolver_service
    app.include_router(fiji_router, prefix="/api/v1")
    app.include_router(nodes_router, prefix="/api/v1")
    app.include_router(data_table_router, prefix="/api/v1")
    app.state.napari_launcher = napari_lifecycle
    app.state.fiji_launcher = fiji_launcher
    app.dependency_overrides[get_napari_launcher] = lambda: napari_lifecycle
    app.dependency_overrides[get_fiji_launcher] = lambda: fiji_launcher
    if settings_store is not None:
        app.include_router(settings_router, prefix="/api/v1")
        app.dependency_overrides[settings_get_store] = lambda: settings_store
        app.dependency_overrides[settings_get_resolved_workspace_path] = (
            lambda: lambda: _current_workspace_service().workspace_path()
        )
        app.dependency_overrides[settings_get_output_view_probe_path] = (
            _current_stateless_storage_path
        )

    # ---- Wire dependency overrides from config ----
    app.dependency_overrides[get_tool_registry] = lambda: registry
    app.dependency_overrides[dev_get_tool_registry] = lambda: registry
    app.dependency_overrides[dev_get_result_store] = lambda: result_store
    app.dependency_overrides[graph_get_tool_registry] = lambda: registry
    app.dependency_overrides[graph_get_storage_path] = _current_stateless_storage_path
    app.dependency_overrides[graph_get_execution_manager] = lambda: execution_manager
    app.dependency_overrides[graph_get_workflow_store] = _current_workflow_store
    app.dependency_overrides[execution_get_manager] = lambda: execution_manager
    app.dependency_overrides[execution_get_storage_path] = _current_stateless_storage_path
    app.dependency_overrides[execution_get_tool_registry] = lambda: registry
    app.dependency_overrides[execution_get_workflow_store] = _current_workflow_store
    app.dependency_overrides[execution_get_workflow_draft_service] = lambda: workflow_draft_service
    app.dependency_overrides[workflows_get_workflow_store] = _current_workflow_store
    app.dependency_overrides[get_workflow_source_service] = lambda: workflow_source_service
    app.dependency_overrides[workflows_get_nested_snapshot_service] = lambda: (
        nested_workflow_snapshot_service
    )
    app.dependency_overrides[workflows_get_viewer_preference_store] = lambda: (
        viewer_preference_store
    )
    app.dependency_overrides[get_workspace_service] = _current_workspace_service
    app.dependency_overrides[tools_get_workflow_store] = _current_workflow_store
    app.dependency_overrides[workflows_get_execution_manager] = lambda: execution_manager
    app.dependency_overrides[workflows_get_execution_registry] = lambda: distributed_registry
    app.dependency_overrides[workflows_get_execution_coordinator] = lambda: distributed_coordinator
    app.dependency_overrides[workflows_get_settings] = _live_settings
    app.dependency_overrides[workflows_get_connection_manager] = lambda: ws_manager
    app.dependency_overrides[get_demo_workflow_service] = lambda: DemoWorkflowService(
        _current_workflow_store(), registry
    )
    app.dependency_overrides[demo_workflows_get_execution_manager] = lambda: execution_manager
    app.dependency_overrides[demo_workflows_get_connection_manager] = lambda: ws_manager
    app.dependency_overrides[get_workflow_draft_service] = lambda: workflow_draft_service
    app.dependency_overrides[get_nested_workflow_snapshot_service] = lambda: (
        nested_workflow_snapshot_service
    )
    app.dependency_overrides[nested_get_viewer_preference_store] = lambda: viewer_preference_store
    app.dependency_overrides[nested_get_workflow_store] = _current_workflow_store
    app.dependency_overrides[nested_get_workflow_draft_service] = lambda: workflow_draft_service
    app.dependency_overrides[nested_snapshots_get_execution_manager] = lambda: execution_manager
    app.dependency_overrides[workflow_drafts_get_execution_manager] = lambda: execution_manager
    app.dependency_overrides[workflow_drafts_get_connection_manager] = lambda: ws_manager
    app.dependency_overrides[get_workflow_draft_operations_service] = lambda: workflow_draft_service
    app.dependency_overrides[workflow_draft_operations_get_tool_registry] = lambda: registry
    app.dependency_overrides[workflow_draft_operations_get_execution_manager] = lambda: (
        execution_manager
    )
    app.dependency_overrides[workflow_draft_operations_get_connection_manager] = lambda: ws_manager

    app.dependency_overrides[get_editor_service] = lambda: editor_service
    app.dependency_overrides[get_result_store] = lambda: result_store
    app.dependency_overrides[napari_get_result_store] = lambda: result_store
    app.dependency_overrides[napari_get_workflow_store] = _current_workflow_store
    app.dependency_overrides[napari_get_deployment_mode] = lambda: _deployment_mode
    app.dependency_overrides[fiji_get_result_store] = lambda: result_store
    app.dependency_overrides[fiji_get_workflow_store] = _current_workflow_store
    app.dependency_overrides[fiji_get_settings] = _live_settings
    app.dependency_overrides[get_thumbnail_manager] = lambda: thumbnail_manager
    app.dependency_overrides[nodes_get_workflow_store] = _current_workflow_store

    app.dependency_overrides[get_workflow_root] = _current_workflow_root

    app.dependency_overrides[get_deployment_mode] = lambda: _deployment_mode
    app.dependency_overrides[get_unsafe_webapp_features_enabled] = lambda: (
        _live_settings().enable_unsafe_webapp_features
    )
    app.dependency_overrides[get_package_installer] = lambda: installer
    app.dependency_overrides[get_known_packages] = lambda: known
    app.dependency_overrides[get_package_catalog] = lambda: catalog
    app.dependency_overrides[get_tool_environment_service] = lambda: tool_environment_service

    # Keep user datasets with the active workspace unless deployment wiring
    # explicitly selects another location.
    def _current_datasets_root() -> Path:
        return (
            config.datasets_root
            if config.datasets_root is not None
            else _current_workspace_service().workspace_path() / "datasets"
        )

    max_upload_size = (
        config.max_upload_size if config.max_upload_size is not None else _DEFAULT_MAX_UPLOAD_SIZE
    )
    app.dependency_overrides[get_datasets_root] = _current_datasets_root
    app.dependency_overrides[get_max_upload_size] = lambda: max_upload_size

    # ---- Static file serving (production desktop mode) ----
    if config.static_dir is not None:
        static_dir = config.static_dir
        assets_dir = static_dir / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="static-assets")

        index_html = static_dir / "index.html"
        if index_html.is_file():

            @app.get("/{full_path:path}")
            async def spa_fallback(full_path: str) -> FileResponse:
                return FileResponse(str(index_html))
        else:
            logging.getLogger(__name__).warning(
                "index.html not found at %s; SPA fallback disabled", index_html
            )

    return app
