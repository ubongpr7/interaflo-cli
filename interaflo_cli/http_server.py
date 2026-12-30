"""Persistent local Streamable HTTP MCP gateway for InteraFlo.

The gateway owns the authenticated bridge to the Business OS MCP services.
Codex connects to this process over localhost instead of launching a stdio
child process, so the bridge lifecycle is controlled by the user-run process.
"""

from __future__ import annotations

import asyncio
import logging
import os
import socket
from contextlib import asynccontextmanager
from typing import Any

import uvicorn
from mcp.server.lowlevel import Server
from mcp.server.models import InitializationOptions
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.types import ServerCapabilities, Tool, ToolsCapability
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route

from .mcp_bridge import InteraFloMcpBridge, SERVICE_NAMES

logger = logging.getLogger("interaflo.http_server")


class _MCPPathNormalizationMiddleware:
    """Accept both ``/mcp`` and ``/mcp/`` without a redirect.

    Codex probes an HTTP MCP URL before it sends the initialize request. A
    Starlette ``Mount`` normally redirects the mount root to a trailing-slash
    URL. That redirect is valid HTTP, but it can make MCP discovery clients
    lose the request headers they need. Normalize the path at the ASGI
    boundary instead so the MCP transport sees one stable endpoint.
    """

    def __init__(self, app: Any, *, path: str) -> None:
        self.app = app
        self.path = path

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope.get("type") == "http" and scope.get("path") == self.path:
            scope = dict(scope)
            scope["path"] = f"{self.path}/"
            scope["raw_path"] = scope.get("raw_path", b"").rstrip(b"/") + b"/"
        await self.app(scope, receive, send)


def _startup_retry_seconds() -> float:
    return max(1.0, float(os.getenv("INTERAFLO_MCP_STARTUP_RETRY_SECONDS", "5")))


async def _connect_until_ready(bridge: InteraFloMcpBridge) -> None:
    """Keep the local gateway alive while backend MCP services restart."""

    while True:
        try:
            await bridge.connect()
            missing = set(SERVICE_NAMES) - bridge.connected_services
            if not missing:
                return
            raise RuntimeError(f"MCP services not ready: {', '.join(sorted(missing))}")
        except RuntimeError as exc:
            if "Not logged in" in str(exc):
                raise
            logger.warning(
                "InteraFlo HTTP gateway is waiting for local services: %s; retrying in %ss",
                exc,
                _startup_retry_seconds(),
            )
            await bridge._disconnect()
            await asyncio.sleep(_startup_retry_seconds())


def create_app(
    environment: str,
    *,
    expose_all_tools: bool = False,
    agentic: bool = False,
    sandbox: str = "docker",
    mount_path: str = "/mcp",
    allowed_hosts: tuple[str, ...] = ("127.0.0.1", "localhost", "[::1]"),
) -> Starlette:
    bridge = InteraFloMcpBridge(environment, expose_all_tools=expose_all_tools, agentic=agentic, sandbox=sandbox)
    server = Server("interaflo", version="0.1.0")
    session_manager = StreamableHTTPSessionManager(
        app=server,
        # Codex only needs request/response MCP calls here. JSON responses
        # avoid creating a standalone SSE writer for every short-lived local
        # connection, which otherwise logs ClosedResourceError when a client
        # closes normally after initialization.
        json_response=True,
        stateless=False,
        session_idle_timeout=float(os.getenv("INTERAFLO_MCP_SESSION_IDLE_TIMEOUT_SECONDS", "1800")),
    )
    mcp_ready = False

    @server.list_tools()
    async def list_tools() -> list[Tool]:
        return await bridge.list_tools()

    @server.call_tool()
    async def call_tool(name: str, arguments: dict[str, Any]) -> Any:
        return await bridge.call_tool(name, arguments)

    @asynccontextmanager
    async def lifespan(_: Starlette):
        nonlocal mcp_ready
        await _connect_until_ready(bridge)
        try:
            async with session_manager.run():
                mcp_ready = True
                yield
        finally:
            mcp_ready = False
            # The HTTP gateway deliberately does not run the bridge heartbeat
            # in a second asyncio task. The MCP client's AnyIO streams must be
            # closed from their owning lifecycle task; closing/reconnecting
            # them from a heartbeat task can cancel the HTTP session manager
            # and leave requests with "Task group is not initialized".
            # Tool calls still perform bounded transport retry/reconnect.
            # Let the HTTP session manager finish first, then close upstream
            # sessions from this lifecycle task.
            await bridge.close()

    async def health(_: Any) -> JSONResponse:
        return JSONResponse(
            {
                "status": "ok" if mcp_ready else "starting_or_shutting_down",
                "service": "interaflo-local-gateway",
                "environment": environment,
                "connected_services": sorted(bridge.connected_services),
                "tool_count": len(bridge.tools),
                "mcp_ready": mcp_ready,
            }
        )

    async def handle_mcp(scope: Any, receive: Any, send: Any) -> None:
        # A plain GET is commonly the first request made by a client while it
        # tries to discover whether an HTTP MCP endpoint is protected by OAuth.
        # The MCP SDK correctly returns 406 for that request because a valid
        # GET stream must explicitly accept text/event-stream. For this local,
        # user-authenticated gateway, returning 405 with Allow makes the
        # protocol boundary unambiguous and prevents clients from treating the
        # 406 as an OAuth challenge. Valid MCP GET streams still pass through.
        if scope.get("method") == "GET":
            accept = Headers(scope=scope).get("accept", "")
            if "text/event-stream" not in accept:
                response = JSONResponse(
                    {
                        "error": "mcp_post_required",
                        "message": "Use POST /mcp to initialize an MCP session.",
                        "retryable": False,
                    },
                    status_code=405,
                    headers={
                        "Allow": "POST, DELETE",
                        "Cache-Control": "no-store",
                    },
                )
                await response(scope, receive, send)
                return

        # Uvicorn can continue accepting requests briefly while Starlette is
        # shutting down. The SDK manager has already released its task group
        # at that point, so turn the condition into a clean retryable response
        # instead of leaking RuntimeError("Task group is not initialized").
        # The SDK does not expose a public readiness predicate.  Use a
        # defensive lookup so an SDK upgrade cannot turn this guard into a
        # 500 while the gateway is starting or shutting down.
        if not mcp_ready or getattr(session_manager, "_task_group", None) is None:
            response = JSONResponse(
                {
                    "error": "interaflo_mcp_gateway_not_ready",
                    "message": "The local MCP gateway is starting or shutting down. Retry shortly.",
                    "retryable": True,
                },
                status_code=503,
                headers={"Retry-After": "2"},
            )
            await response(scope, receive, send)
            return
        await session_manager.handle_request(scope, receive, send)

    normalized_path = "/" + mount_path.strip("/")
    app = Starlette(
        debug=False,
        lifespan=lifespan,
        middleware=[
            Middleware(TrustedHostMiddleware, allowed_hosts=list(allowed_hosts)),
            Middleware(_MCPPathNormalizationMiddleware, path=normalized_path),
        ],
        routes=[
            Route("/health", endpoint=health),
            Mount(normalized_path, app=handle_mcp),
        ],
    )
    # Keep this reference available for diagnostics and tests.
    app.state.interaflo_bridge = bridge
    app.state.interaflo_session_manager = session_manager
    return app


def run_http(
    environment: str,
    *,
    host: str = "127.0.0.1",
    port: int = 8010,
    expose_all_tools: bool = False,
    agentic: bool = False,
    sandbox: str = "docker",
) -> None:
    """Run the user-owned local InteraFlo MCP gateway."""

    # Fail before Uvicorn starts so the user gets an actionable message rather
    # than a generic ASGI traceback. We deliberately do not auto-select a new
    # port: Codex must keep pointing at the exact configured MCP URL.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((host, port))
        except OSError as exc:
            raise RuntimeError(
                f"InteraFlo MCP gateway cannot use {host}:{port}; the port is already in use. "
                f"Choose another port, for example: interaflo mcp serve-http --localhost --port {port + 1}. "
                f"Then update Codex to http://127.0.0.1:{port + 1}/mcp."
            ) from exc

    app = create_app(environment, expose_all_tools=expose_all_tools, agentic=agentic, sandbox=sandbox)
    uvicorn.run(app, host=host, port=port, log_level="info", lifespan="on")

