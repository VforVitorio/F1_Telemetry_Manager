from __future__ import annotations

import asyncio

import pytest
from backend import mcp_tools
from fastmcp import Client
from fastmcp.exceptions import ToolError


def test_openapi_fallback_request_includes_the_shared_key(monkeypatch):
    monkeypatch.setenv("F1_API_KEY", "internal-api-canary")
    monkeypatch.setenv("F1_PORT", "8123")
    monkeypatch.delenv("F1_COMPOSE", raising=False)
    captured = {}

    class Response:
        status_code = 200

        @staticmethod
        def json():
            return {"openapi": "3.1.0"}

    def fake_get(url, **kwargs):
        captured["url"] = url
        captured.update(kwargs)
        return Response()

    monkeypatch.setattr(mcp_tools._httpx, "get", fake_get)

    assert mcp_tools._fetch_openapi_spec_http() == {"openapi": "3.1.0"}
    assert captured["url"] == "http://127.0.0.1:8123/openapi.json"
    assert captured["headers"] == {"X-API-Key": "internal-api-canary"}
    assert captured["trust_env"] is False


def test_generated_openapi_client_includes_the_shared_key(monkeypatch):
    monkeypatch.setenv("F1_API_KEY", "internal-api-canary")
    monkeypatch.setenv("F1_PORT", "8123")
    monkeypatch.delenv("F1_COMPOSE", raising=False)
    captured = {}
    real_async_client = mcp_tools._httpx.AsyncClient

    def make_client(**kwargs):
        captured["trust_env"] = kwargs["trust_env"]
        return real_async_client(**kwargs)

    def fake_from_openapi(cls, **kwargs):
        captured.update(kwargs)
        return object()

    monkeypatch.setattr(mcp_tools.FastMCP, "from_openapi", classmethod(fake_from_openapi))
    monkeypatch.setattr(mcp_tools.FastMCP, "mount", lambda *args, **kwargs: None)
    monkeypatch.setattr(mcp_tools._httpx, "AsyncClient", make_client)

    mcp_tools._register_openapi_tools({"paths": {}})
    client = captured["client"]
    try:
        assert client.headers["X-API-Key"] == "internal-api-canary"
        assert captured["mask_error_details"] is True
        assert str(client.base_url) == "http://127.0.0.1:8123"
        assert captured["trust_env"] is False
    finally:
        asyncio.run(client.aclose())


@pytest.mark.anyio
async def test_generated_openapi_server_hides_upstream_error_details():
    marker = "UPSTREAM_ERROR_CANARY"

    async def upstream(request):
        return mcp_tools._httpx.Response(500, json={"detail": marker}, request=request)

    http_client = mcp_tools._httpx.AsyncClient(
        base_url="http://telemetry.test",
        transport=mcp_tools._httpx.MockTransport(upstream),
    )
    server = mcp_tools.FastMCP.from_openapi(
        openapi_spec={
            "openapi": "3.0.0",
            "info": {"title": "Telemetry", "version": "1"},
            "paths": {
                "/failure": {
                    "get": {
                        "operationId": "get_failure",
                        "responses": {"200": {"description": "OK"}},
                    }
                }
            },
        },
        client=http_client,
        mask_error_details=True,
    )
    try:
        async with Client(server) as client:
            with pytest.raises(ToolError) as error:
                await client.call_tool("get_failure", {})
        assert marker not in str(error.value)
        assert "Error calling tool 'get_failure'" in str(error.value)
    finally:
        await http_client.aclose()


def test_generated_openapi_auth_reads_key_for_each_request(monkeypatch):
    auth = mcp_tools._InternalApiKeyAuth()
    request = mcp_tools._httpx.Request(
        "GET", "http://127.0.0.1/openapi.json", headers={"X-API-Key": "old-key"}
    )

    monkeypatch.setenv("F1_API_KEY", "rotated-key")
    assert next(auth.auth_flow(request)).headers["X-API-Key"] == "rotated-key"

    request = mcp_tools._httpx.Request(
        "GET", "http://127.0.0.1/openapi.json", headers={"X-API-Key": "rotated-key"}
    )
    monkeypatch.delenv("F1_API_KEY")
    assert "X-API-Key" not in next(auth.auth_flow(request)).headers


def test_compose_internal_client_uses_the_fixed_container_port(monkeypatch):
    monkeypatch.setenv("F1_COMPOSE", "true")
    monkeypatch.setenv("F1_PORT", "8123")
    monkeypatch.setenv("F1_HOST", "0.0.0.0")

    assert mcp_tools._internal_api_base_url() == "http://127.0.0.1:8000"


@pytest.mark.parametrize(
    "listener,expected",
    [
        ("::1", "http://[::1]:8123"),
        ("::", "http://[::1]:8123"),
        ("0.0.0.0", "http://127.0.0.1:8123"),
    ],
)
def test_direct_internal_client_uses_listener_address_family(monkeypatch, listener, expected):
    monkeypatch.delenv("F1_COMPOSE", raising=False)
    monkeypatch.setenv("F1_HOST", listener)
    monkeypatch.setenv("F1_PORT", "8123")

    assert mcp_tools._internal_api_base_url() == expected
