"""Contract tests for #1196's chat-facing RAG season parameter."""

from __future__ import annotations

import sys
from importlib import import_module, util
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from fastapi import FastAPI
from starlette.testclient import TestClient

pytest.importorskip("fastmcp")

from backend import mcp_tools  # noqa: E402


@pytest.fixture
def strategy(monkeypatch):
    """Mount the real router, isolating its unrelated lap imports in standalone CI."""
    module_name = "backend.api.v1.endpoints.strategy"
    try:
        return import_module(module_name)
    except ModuleNotFoundError as exc:
        if exc.name not in {"src", "src.f1_strat_manager"}:
            raise

    def unused_laps(*args, **kwargs):
        pytest.fail("A RAG route attempted to load or scope race laps")

    laps_cache = ModuleType("backend.utils.laps_cache")
    laps_cache.get_laps_df = unused_laps
    laps_cache.require_laps_df = unused_laps
    laps_cache.scope_to_race = unused_laps
    slugs = ModuleType("src.f1_strat_manager.gp_slugs")
    slugs.COUNTRY_SLUG_BY_GP = {}
    slugs.resolve_gp_key = unused_laps
    source = Path(__file__).resolve().parents[1] / "backend/api/v1/endpoints/strategy.py"
    spec = util.spec_from_file_location(f"{module_name}_rag_test", source)
    assert spec is not None and spec.loader is not None
    router_module = util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, router_module)
    with monkeypatch.context() as imports:
        imports.setitem(sys.modules, laps_cache.__name__, laps_cache)
        imports.setitem(sys.modules, slugs.__name__, slugs)
        spec.loader.exec_module(router_module)
    return router_module


@pytest.fixture
def fake_rag(monkeypatch):
    calls: list[tuple[str, int | None]] = []

    def run_rag_agent(question: str, year: int | None = None):
        calls.append((question, year))
        return SimpleNamespace(question=question, year=year)

    rag_agent = ModuleType("src.agents.rag_agent")
    rag_agent.run_rag_agent = run_rag_agent
    monkeypatch.setitem(sys.modules, rag_agent.__name__, rag_agent)
    return calls


@pytest.fixture
def strategy_client(strategy):
    app = FastAPI()
    app.include_router(strategy.router, prefix="/api/v1")
    with TestClient(app) as client:
        yield client


def test_mcp_regulation_query_forwards_an_explicit_year(fake_rag):
    result = mcp_tools.query_regulations("tyre allocation", year=2023)

    assert fake_rag == [("tyre allocation", 2023)]
    assert '"year": 2023' in result


def test_mcp_regulation_query_keeps_none_unscoped(fake_rag):
    mcp_tools.query_regulations("latest tyre allocation")

    assert fake_rag == [("latest tyre allocation", None)]


def test_mcp_regulation_query_refuses_an_invalid_year(fake_rag):
    result = mcp_tools.query_regulations("tyres", year="banana")

    assert "Year REFUSED" in result
    assert fake_rag == []


@pytest.mark.asyncio
async def test_mcp_transport_validates_and_forwards_year(fake_rag):
    result = await mcp_tools.mcp.call_tool(
        "query_regulations", {"question": "pit rules", "year": 2026}
    )

    assert fake_rag == [("pit rules", 2026)]
    assert result.content


def test_http_rag_query_forwards_optional_year(strategy_client, fake_rag):
    response = strategy_client.post(
        "/api/v1/strategy/rag",
        json={"question": "What changed in 2023?", "year": 2023},
    )

    assert response.status_code == 200
    assert fake_rag == [("What changed in 2023?", 2023)]


def test_http_rag_query_accepts_omitted_year_and_rejects_garbage(strategy_client, fake_rag):
    unscoped = strategy_client.post("/api/v1/strategy/rag", json={"question": "Any rule?"})
    invalid = strategy_client.post(
        "/api/v1/strategy/rag",
        json={"question": "Any rule?", "year": "banana"},
    )

    assert unscoped.status_code == 200
    assert invalid.status_code == 422
    assert fake_rag == [("Any rule?", None)]


def test_http_rag_openapi_marks_year_optional(strategy_client):
    schema = strategy_client.app.openapi()
    rag_schema = schema["components"]["schemas"]["RagRequest"]
    assert "year" in rag_schema["properties"]
    assert "year" not in rag_schema.get("required", [])
