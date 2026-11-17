"""Tests for custom exception handlers."""

import logging
from pathlib import Path

import pytest

import httpx
from fastapi import HTTPException
from httpx import ASGITransport

from bioimageflow_server.app import create_app
from bioimageflow_server.models.tools import AppConfig
from bioimageflow_server.services.tool_registry import ToolRegistryService
from bioimageflow_server.services.workflow_store import WorkflowFormatRecoveryError

pytestmark = pytest.mark.anyio


async def test_http_404_returns_error_format(client: httpx.AsyncClient) -> None:
    resp = await client.get("/api/v1/nonexistent")
    assert resp.status_code == 404
    data = resp.json()
    assert "error" in data
    assert "detail" in data
    assert data["error"] == "not_found"


async def test_http_exception_returns_error_format(client: httpx.AsyncClient) -> None:
    """A 404 from a missing route should have the standardized shape."""
    resp = await client.get("/totally/missing/route")
    assert resp.status_code == 404
    data = resp.json()
    assert set(data.keys()) == {"error", "detail", "field"}


async def test_validation_error_returns_422(client: httpx.AsyncClient) -> None:
    """Trigger a validation error by sending invalid data to the health endpoint via query params.

    We'll add a test route in conftest for this purpose.
    """
    # POST to health with invalid content-type to trigger validation
    # Instead, we rely on a dedicated test route added for validation testing.
    resp = await client.get("/api/v1/test-validation", params={"value": "not_an_int"})
    assert resp.status_code == 422
    data = resp.json()
    assert "error" in data
    assert data["error"] == "validation_error"
    assert "detail" in data


async def test_service_http_exception_is_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = create_app(AppConfig(tool_registry=ToolRegistryService()))

    @app.get("/api/v1/test-service-failure")
    async def _test_service_failure() -> None:
        try:
            raise RuntimeError("solver unavailable")
        except RuntimeError as exc:
            raise HTTPException(
                status_code=503,
                detail={"error": "service_unavailable", "detail": "solver unavailable"},
            ) from exc

    async with httpx.AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as ac:
        with caplog.at_level(logging.ERROR, logger="bioimageflow_server.app"):
            resp = await ac.get("/api/v1/test-service-failure")

    assert resp.status_code == 503
    assert resp.json()["error"] == "service_unavailable"
    assert "HTTP 503 returned for GET /api/v1/test-service-failure" in caplog.text
    assert "service_unavailable" in caplog.text


async def test_format_recovery_error_preserves_cause_and_specific_detail(caplog) -> None:
    app = create_app(AppConfig(tool_registry=ToolRegistryService()))

    @app.get("/api/v1/test-format-recovery")
    async def _format_recovery() -> None:
        try:
            raise ValueError("validation.node_tools.files.row_consumption: Field required")
        except ValueError as exc:
            raise WorkflowFormatRecoveryError("Invalid root draft: demo/.bioimageflow/draft.json") from exc

    async with httpx.AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        with caplog.at_level(logging.ERROR, logger="bioimageflow_server.app"):
            response = await ac.get("/api/v1/test-format-recovery")

    assert response.status_code == 503
    assert response.json()["error"] == "workflow_format_recovery_required"
    assert "demo/.bioimageflow/draft.json" in response.json()["detail"]
    [record] = [r for r in caplog.records if r.name == "bioimageflow_server.app"]
    assert record.exc_info is not None
    assert "validation.node_tools.files.row_consumption: Field required" in caplog.text


async def test_http_exception_preserves_declared_structured_details() -> None:
    app = create_app(AppConfig(tool_registry=ToolRegistryService()))

    @app.get("/api/v1/test-structured-error")
    async def _test_structured_error() -> None:
        raise HTTPException(
            status_code=503,
            detail={
                "error": "service_unavailable",
                "detail": "retry later",
                "details": {"retryable": True},
            },
        )

    async with httpx.AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as ac:
        response = await ac.get("/api/v1/test-structured-error")

    assert response.json() == {
        "error": "service_unavailable",
        "detail": "retry later",
        "field": None,
        "details": {"retryable": True},
    }


async def test_expected_forbidden_http_exception_is_not_warning_logged(
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
) -> None:
    app = create_app(
        AppConfig(
            tool_registry=ToolRegistryService(),
            workspace_path=tmp_path / "workspace",
        )
    )

    @app.get("/api/v1/test-feature-gate")
    async def _test_feature_gate() -> None:
        raise HTTPException(status_code=403, detail="Feature disabled")

    # App construction can warn when a prior execution initialized Wetlands.
    # This assertion concerns only logging caused by the forbidden request.
    caplog.clear()
    async with httpx.AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as ac:
        with caplog.at_level(logging.WARNING, logger="bioimageflow_server.app"):
            resp = await ac.get("/api/v1/test-feature-gate")

    assert resp.status_code == 403
    assert not caplog.records


async def test_request_validation_error_is_not_warning_logged(
    client: httpx.AsyncClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger="bioimageflow_server.app"):
        resp = await client.get("/api/v1/test-validation", params={"value": "not_an_int"})

    assert resp.status_code == 422
    assert not caplog.records
