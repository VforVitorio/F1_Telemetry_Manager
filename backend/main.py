import logging
import sys
from contextlib import asynccontextmanager

# Force UTF-8 on this process's streams. Several services print non-ASCII
# glyphs (e.g. telemetry_service's "✓"/"⚠"/"❌"); on a Windows cp1252 console
# those `print(...)` calls raise UnicodeEncodeError, and because they sit inside
# broad try/except blocks the crash is swallowed and the endpoint silently
# returns empty data (the whole telemetry Dashboard shows "no data"). The
# hasattr guard keeps this safe under a captured stdout (e.g. pytest).
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from backend.api.v1.endpoints import (
    chat,
    circuit_domination,
    comparison,
    strategy,
    strategy_warmup,
    telemetry,
)
from backend.core.auth import ApiKeyMiddleware, enforce_startup_security
from backend.core.config import FRONTEND_URL, mcp_enabled
from backend.core.public_errors import INTERNAL_ERROR
from backend.mcp_tools import _mount_openapi_tools
from backend.mcp_tools import mcp as mcp_server
from backend.models.http_responses import LivenessResponse, RootResponse
from backend.services.telemetry.source import TelemetryNotFound, TelemetrySourceUnavailable

logger = logging.getLogger(__name__)


class _LegacyMCPPathAliasMiddleware:
    """Rewrite the previous doubled MCP prefix to the documented endpoint."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if scope.get("type") == "http" and (path == "/mcp/mcp" or path.startswith("/mcp/mcp/")):
            scope = dict(scope)
            scope["path"] = path[4:]
            if scope["path"] == "/mcp":
                scope["path"] = "/mcp/"
            raw_path = scope.get("raw_path")
            if raw_path and raw_path.startswith(b"/mcp/mcp"):
                scope["raw_path"] = raw_path[4:]
                if scope["raw_path"] == b"/mcp":
                    scope["raw_path"] = b"/mcp/"
        await self.app(scope, receive, send)


# Build the MCP ASGI sub-app (Streamable HTTP, FastMCP 3.x)
mcp_app = mcp_server.http_app(path="/")


@asynccontextmanager
async def lifespan(app):
    """Wrap the FastMCP lifespan so we can mount Phase 2 tools at the right time.

    Three constraints stack up here:
    1. FastAPI ignores ``@app.on_event("startup")`` when a custom
       ``lifespan`` is set — and we MUST set one to drive the MCP server.
    2. ``_mount_openapi_tools`` cannot run at module import time because
       the FastMCP sub-server's ``lifespan`` provider needs ``mcp_app``
       to be already initialised; mounting earlier left the provider's
       ``self.server`` field as the bare ``"telemetry"`` string and the
       startup blew up with ``AttributeError: 'str' object has no
       attribute '_lifespan'``.
    3. The mount must complete BEFORE the server starts serving requests
       so the very first chat call already sees the Phase 2 tools.

    The fix: run the wrapped MCP lifespan first (initialising the server),
    then mount the OpenAPI-derived tools, then yield control to uvicorn.
    """
    # Security A1 (#224): fail closed on a non-loopback bind with no key before
    # any heavy init runs.
    logging.basicConfig(level=logging.INFO)
    # Hub downloads can redirect to signed URLs. Keep their queries out of logs.
    for transport in ("httpx", "httpx2"):
        logging.getLogger(transport).setLevel(logging.WARNING)
    enforce_startup_security()
    async with mcp_app.lifespan(app):
        _mount_openapi_tools(app)
        yield


app = FastAPI(title="F1 Telemetry API", lifespan=lifespan)

app.add_middleware(
    # Security C3 / S-8: the origin is already specific (FRONTEND_URL). Credentials
    # are dropped because no client authenticates by cookie (the Streamlit frontend
    # calls the backend server-side, not from the browser), and the method/header
    # allowlists are enumerated to the verbs/headers actually used instead of "*".
    CORSMiddleware,
    allow_origins=[FRONTEND_URL],
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", "Accept", "X-Request-Id"],
)

# Security A1 (#224): the shared-secret gate. Added AFTER CORS so it wraps
# OUTERMOST — an unauthenticated request is rejected before any other work, and
# OPTIONS is passed through so CORS preflight still runs. One insertion point
# covers both the routers and the /mcp mount (middleware runs before mount
# dispatch; a router-level Depends could not reach the mounted sub-app).
app.add_middleware(ApiKeyMiddleware)

# Retain clients that used the old `/mcp/mcp` path while serving `/mcp` as documented.
app.add_middleware(_LegacyMCPPathAliasMiddleware)

# Add telemetry router
app.include_router(telemetry.router, prefix="/api/v1")

# Add circuit domination router
app.include_router(circuit_domination.router, prefix="/api/v1")

# Add comparison router
app.include_router(comparison.router, prefix="/api/v1")

# Add chat router
app.include_router(chat.router, prefix="/api/v1")

# Add strategy router (N25–N31 agent pipeline)
app.include_router(strategy.router, prefix="/api/v1")
app.include_router(strategy_warmup.router, prefix="/api/v1")


# Mount FastMCP server — MCP clients connect via Streamable HTTP at /mcp.
# Security A1 (#224): OFF by default. This is an open tool surface, so it is
# only exposed when an operator sets F1_MCP_ENABLED=true. The chat pipeline
# still reaches the same tools in-process, so a disabled /mcp costs no feature.
if mcp_enabled():
    app.mount("/mcp", mcp_app)
else:
    logger.info(
        "F1_MCP_ENABLED is off — external /mcp endpoint not mounted (chat tools still work in-process)."
    )


@app.exception_handler(TelemetryNotFound)
async def handle_missing_telemetry(_request: Request, exc: TelemetryNotFound) -> JSONResponse:
    """Report a selection missing from a successfully loaded source."""
    return JSONResponse(status_code=404, content={"detail": str(exc)})


@app.exception_handler(TelemetrySourceUnavailable)
async def handle_telemetry_outage(_request: Request, exc: TelemetrySourceUnavailable) -> JSONResponse:
    """Report a telemetry source that could not supply data."""
    return JSONResponse(status_code=503, content={"detail": str(exc)})


@app.exception_handler(Exception)
async def handle_unexpected_error(_request: Request, exc: Exception) -> JSONResponse:
    """Keep internal diagnostics out of the public error response."""
    logger.error("Unhandled API error (%s)", type(exc).__name__)
    return JSONResponse(status_code=500, content={"detail": INTERNAL_ERROR})


@app.get("/", operation_id="get_service_info", response_model=RootResponse)
def root():
    return {"message": "F1 Telemetry API is running"}


@app.get("/health", operation_id="get_service_health", response_model=LivenessResponse)
def health():
    """Unauthenticated liveness probe (open path — see core/auth.py OPEN_PATHS)."""
    return {"status": "ok"}
