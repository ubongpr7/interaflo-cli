"""InteraFlo Business OS MCP bridge.

This package owns only the InteraFlo MCP surface. It does not discover or
proxy Inventory, POS, Products, or other Intera services.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
from contextlib import contextmanager
import json
import logging
import os
import sys
import time
from contextlib import AsyncExitStack
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse
from uuid import uuid4

import httpx
from anyio import BrokenResourceError, ClosedResourceError, EndOfStream
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.server.lowlevel import Server
from mcp.server.models import InitializationOptions
from mcp.server.stdio import stdio_server
from mcp.types import ServerCapabilities, Tool, ToolsCapability

from .auth import _credential_file, load_credentials, refresh
from .capabilities import build_capability_registry, discover_workflow_recipes


AGENTIC_TOOL_NAMES = {"search_interaflow", "run_interaflow_program"}
AGENTIC_TOOLS = [
    Tool(
        name="search_interaflow",
        title="Search Interaflow capabilities",
        description=(
            "Search the authenticated Interaflow capability catalog for domains, resources, "
            "actions, schemas, workflow rules, and examples before writing a program."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Natural-language capability search."},
                "domain": {"type": "string", "description": "Optional domain filter, such as project_management."},
                "limit": {"type": "integer", "minimum": 1, "maximum": 25, "default": 10},
            },
            "required": ["query"],
        },
    ),
    Tool(
        name="run_interaflow_program",
        title="Run an Interaflow program",
        description=(
            "Run a bounded JavaScript/TypeScript-compatible Interaflow program. "
            "The program can call only the authenticated Interaflow SDK facade: "
            "await interaflow.call(toolName, arguments)."
        ),
        inputSchema={
            "type": "object",
            "properties": {
                "code": {"type": "string", "description": "The program to execute."},
                "timeout_seconds": {"type": "integer", "minimum": 1, "maximum": 900, "default": 300},
                "max_calls": {"type": "integer", "minimum": 1, "maximum": 1000, "default": 200},
                "max_concurrency": {"type": "integer", "minimum": 1, "maximum": 16, "default": 8},
            },
            "required": ["code"],
        },
    ),
]


SERVICE_NAME = "os_domain"
SERVICE_NAMES = ("users", "os_domain", "creative_os", "project_management")
REQUIRED_SERVICES = ("os_domain", "creative_os", "project_management")
OPTIONAL_SERVICES = ("users",)
SERVICE_URL_ENV = {
    "users": "INTERAFLO_USERS_MCP_URL",
    "os_domain": "INTERAFLO_OS_DOMAIN_MCP_URL",
    "creative_os": "INTERAFLO_CREATIVE_OS_MCP_URL",
    "project_management": "INTERAFLO_PROJECT_MANAGEMENT_MCP_URL",
}
# Keep the generic page primitive discoverable for compatibility with existing
# agent programs. Receipt validation prevents silent success; the PM workflow
# remains the preferred atomic path for principles and constraints.
AGENT_HIDDEN_TOOLS: dict[str, set[str]] = {service: set() for service in SERVICE_NAMES}
logger = logging.getLogger("interaflo.mcp_bridge")
OPAQUE_TOKEN_REFRESH_INTERVAL_SECONDS = 15 * 60


def _service_url(environment: str, service: str) -> str:
    if service not in SERVICE_NAMES:
        raise ValueError(f"Unsupported MCP service: {service}")
    defaults = {
        "localhost": {
            "users": "http://localhost:8011/mcp/",
            "os_domain": "http://localhost:8002/mcp/",
            "creative_os": "http://localhost:8003/mcp/",
            "project_management": "http://localhost:8004/mcp/",
        },
        "dev": {
            "users": "https://users-mcp.dev.intera.app/mcp/",
            "os_domain": "https://business-os-mcp.dev.intera.app/mcp/",
            "creative_os": "https://creative-os-mcp.dev.intera.app/mcp/",
            "project_management": "https://project-management-mcp.dev.intera.app/mcp/",
        },
        "production": {
            "users": "https://users-mcp.interapro.tech/api/mcp",
            "os_domain": "https://business-mcp.interapro.tech/api/mcp",
            "creative_os": "https://creative-mcp.interapro.tech/api/mcp",
            "project_management": "https://project-management-mcp.interapro.tech/api/mcp",
        },
    }
    if environment not in defaults:
        raise ValueError(f"Unsupported environment: {environment}")
    env_name = SERVICE_URL_ENV[service]
    value = os.getenv(env_name, defaults[environment][service]).strip()

    parsed = urlparse(value)
    if (
        parsed.scheme not in {"http", "https"}
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or not parsed.path.rstrip("/").endswith("/mcp")
    ):
        raise ValueError(f"{env_name} must be a clean http(s) URL ending in /mcp.")

    host = (parsed.hostname or "").lower().rstrip(".")
    if environment == "localhost":
        if parsed.scheme == "http" and host not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("Local HTTP MCP URLs must use a loopback host.")
    elif parsed.scheme != "https" and os.getenv("INTERAFLO_ALLOW_INSECURE_ENDPOINTS") != "1":
        raise ValueError("Non-local MCP URLs must use HTTPS.")
    return value.rstrip("/") + "/"


def _mcp_headers(credentials: dict[str, Any]) -> dict[str, str]:
    headers = {"Authorization": f"Bearer {credentials['access_token']}"}
    context = str(credentials.get("authorization_context") or "").strip()
    if context:
        headers["X-Intera-Authorization-Context"] = context
    return headers


def _token_expiry(token: str) -> int | None:
    try:
        payload = token.split(".")[1] + "==="
        claims = json.loads(base64.urlsafe_b64decode(payload))
        return int(claims["exp"])
    except (IndexError, KeyError, TypeError, ValueError, UnicodeDecodeError, binascii.Error, json.JSONDecodeError):
        return None


def _credential_expiry(credentials: dict[str, Any]) -> int | None:
    """Resolve expiry for JWT and opaque access tokens.

    Local development auth may return an opaque token, so there is no `exp`
    claim to inspect. Login/refresh responses commonly include `expires_in`;
    when they do not, use a conservative refresh interval from `saved_at` so
    a long-running MCP process never waits for a 401 before rotating it.
    """
    token_expiry = _token_expiry(str(credentials.get("access_token") or ""))
    if token_expiry is not None:
        return token_expiry
    for key in ("expires_at", "access_token_expires_at"):
        value = credentials.get(key)
        try:
            if value is not None:
                return int(float(value))
        except (TypeError, ValueError):
            pass
    saved_at = credentials.get("saved_at")
    expires_in = credentials.get("expires_in")
    try:
        if saved_at is not None and expires_in is not None:
            return int(float(saved_at)) + max(60, int(float(expires_in)))
    except (TypeError, ValueError):
        pass
    try:
        if saved_at is not None:
            return int(float(saved_at)) + OPAQUE_TOKEN_REFRESH_INTERVAL_SECONDS
    except (TypeError, ValueError):
        pass
    return None


@contextmanager
def _credential_refresh_lock():
    """Serialize refresh-token rotation across all local agent processes."""

    lock_path = _credential_file().with_name("refresh.lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a+") as handle:
        try:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        except (ImportError, OSError):
            # Windows has no fcntl; the in-process bridge still remains safe.
            pass
        try:
            yield
        finally:
            try:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except (ImportError, OSError):
                pass


def _is_transport_error(error: Exception) -> bool:
    """Identify connection/session failures without retrying tool validation errors."""

    message = str(error).lower()
    module = str(type(error).__module__).lower()
    qualified_name = f"{module}.{type(error).__name__.lower()}"
    # Do not mistake a database connection failure raised inside the remote
    # tool for a broken MCP transport.  The old substring-only check turned
    # Django/psycopg's ``the connection is closed`` into a reconnect loop,
    # hiding the actual backend failure from the agent.
    if (
        "django.db" in qualified_name
        or "psycopg" in qualified_name
        or "database" in message
        or "postgres" in message
    ):
        return False
    if isinstance(error, (httpx.TransportError, BrokenResourceError, ClosedResourceError, EndOfStream)):
        return True
    return any(
        marker in message
        for marker in (
            "transport closed",
            "connection closed",
            "connection reset",
            "connection refused",
            "endofstream",
            "broken pipe",
            "session is closed",
            "session terminated",
            "connection is closed",
            "closedresourceerror",
            "client has been closed",
            "stream closed",
            "task group is not initialized",
        )
    )


def _is_authentication_error(error: Exception) -> bool:
    """Identify an expired/rejected MCP credential separately from transport."""
    message = str(error).lower()
    return any(marker in message for marker in ("401", "unauthorized", "invalid token", "authentication failed"))


@dataclass
class RemoteTool:
    service: str
    name: str


class InteraFloMcpBridge:
    def __init__(self, environment: str, *, expose_all_tools: bool = False, agentic: bool = False, sandbox: str = "docker"):
        self.environment = environment
        self.expose_all_tools = expose_all_tools
        self.agentic = agentic
        self.sandbox = sandbox
        self.credentials: dict[str, Any] = {}
        self.sessions: dict[str, ClientSession] = {}
        self.clients: dict[str, httpx.AsyncClient] = {}
        self._service_tasks: dict[str, asyncio.Task[None]] = {}
        self.connected_services: set[str] = set()
        self.connection_errors: dict[str, str] = {}
        self.tools: dict[str, RemoteTool] = {}
        self.tool_definitions: list[Tool] = []
        self._connection_lock = asyncio.Lock()
        # A ClientSession owns one shared Streamable HTTP receive/send stream.
        # Concurrent calls against the same service made it possible for one
        # failed stream to trigger a global reconnect while sibling calls were
        # still using that session. Keep calls ordered per service; calls to
        # different services remain concurrent.
        self._service_call_locks: dict[str, asyncio.Lock] = {}
        self.execution_id = ""

    @staticmethod
    def _result_value(result: Any) -> Any:
        if isinstance(result, dict):
            structured = result.get("structuredContent") or result.get("structured_content")
            content = result.get("content") or []
        else:
            structured = getattr(result, "structuredContent", None) or getattr(result, "structured_content", None)
            content = getattr(result, "content", []) or []
        if isinstance(structured, dict):
            structured_value = structured.get("result", structured)
            # Some MCP servers include an empty structuredContent envelope
            # while returning the authoritative payload as JSON text content.
            # Do not let the empty envelope hide the real mutation receipt.
            if structured_value not in (None, {}, []):
                return structured_value
        content_payloads: list[Any] = []
        for item in content:
            text = item.get("text") if isinstance(item, dict) else getattr(item, "text", None)
            if not text:
                continue
            try:
                payload = json.loads(text)
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
            content_payloads.append(payload)
            if isinstance(payload, dict):
                nested = payload.get("result")
                if nested not in (None, {}, []):
                    return nested
            if payload not in (None, {}, []):
                return payload
        if isinstance(structured, dict):
            return structured.get("result", structured)
        if content_payloads:
            return content_payloads[-1]
        return {}

    @staticmethod
    def _result_payload(result: Any) -> dict[str, Any]:
        value = InteraFloMcpBridge._result_value(result)
        return value if isinstance(value, dict) else {}

    def _set_execution_header(self, service: str, execution_id: str) -> None:
        client = self.clients.get(service)
        if client is not None:
            if execution_id:
                client.headers["X-Intera-Execution-ID"] = execution_id
            else:
                client.headers.pop("X-Intera-Execution-ID", None)

    def _remember_execution_context(self, result: Any) -> None:
        payload = self._result_payload(result)
        context = payload.get("execution_context")
        execution = payload.get("execution")
        execution_id = ""
        if isinstance(context, dict):
            execution_id = str(context.get("execution_id") or "").strip()
        if not execution_id and isinstance(execution, dict):
            execution_id = str(execution.get("id") or execution.get("execution_id") or "").strip()
        if not execution_id:
            execution_id = str(payload.get("execution_id") or "").strip()
        if payload.get("status") in {"started", "resumed"} and execution_id:
            self.execution_id = execution_id
            logger.info(
                "MCP execution context promoted: execution_id=%s status=%s",
                execution_id,
                payload.get("status"),
            )

    def _clear_execution_context_after(self, tool_name: str, result: Any) -> None:
        if tool_name not in {"finish_business_execution", "complete_creative_workspace_sop_execution"}:
            return
        payload = self._result_payload(result)
        result_id = str(payload.get("execution_id") or payload.get("id") or "").strip()
        if not result_id or not self.execution_id or result_id == self.execution_id:
            self.execution_id = ""

    async def _own_service_connection(self, service: str, ready: asyncio.Future) -> None:
        """Open, use, and unwind the SDK's AnyIO scopes in one task."""
        try:
            async with AsyncExitStack() as stack:
                client = await stack.enter_async_context(httpx.AsyncClient(
                    headers=_mcp_headers(self.credentials),
                    timeout=httpx.Timeout(None, connect=30.0),
                    limits=httpx.Limits(max_connections=10, max_keepalive_connections=2),
                ))
                url = _service_url(self.environment, service)
                probe = await client.get(url, timeout=10.0)
                if probe.status_code in {401, 403}:
                    raise RuntimeError(f"MCP service authorization denied ({probe.status_code}) for {service}.")
                transport = await stack.enter_async_context(streamable_http_client(url, http_client=client))
                session = await stack.enter_async_context(ClientSession(transport[0], transport[1]))
                await asyncio.wait_for(session.initialize(), timeout=15.0)
                ready.set_result((client, session))
                await asyncio.Future()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if not ready.done():
                ready.set_exception(exc)
            else:
                logger.warning("MCP connection ended: service=%s error=%s", service, exc)

    async def connect(self, target: str | None = None) -> None:
        async with self._connection_lock:
            self.credentials = load_credentials(self.environment) or {}
            if not self.credentials.get("access_token"):
                raise RuntimeError(f"Not logged in to {self.environment}. Run `interaflo login` first.")
            await self.refresh_if_needed(force=False)

            for service in (target,) if target else SERVICE_NAMES:
                existing = self._service_tasks.get(service)
                if existing is not None and not existing.done():
                    continue
                self.sessions.pop(service, None)
                self.clients.pop(service, None)
                self.connected_services.discard(service)
                ready = asyncio.get_running_loop().create_future()
                owner = asyncio.create_task(self._own_service_connection(service, ready))
                self._service_tasks[service] = owner
                try:
                    client, session = await ready
                    self.clients[service] = client
                    self.sessions[service] = session
                    self.connected_services.add(service)
                    self.connection_errors.pop(service, None)
                    logger.info("Connected to InteraFlo MCP service: service=%s", service)
                except asyncio.CancelledError:
                    owner.cancel()
                    await asyncio.gather(owner, return_exceptions=True)
                    raise
                except Exception as exc:
                    self.connection_errors[service] = str(exc)
                    logger.warning("MCP service unavailable: service=%s error=%s", service, exc)
            if target and target not in self.connected_services:
                raise RuntimeError(f"MCP service {target} unavailable: {self.connection_errors.get(target)}")
            if target is None:
                await self._discover_tools()
            if not self.connected_services:
                errors = "; ".join(f"{service}: {error}" for service, error in self.connection_errors.items())
                raise RuntimeError(f"No InteraFlo MCP services are available: {errors}")
            logger.info(
                "Connected to InteraFlo MCP: environment=%s services=%s tools=%d",
                self.environment,
                ",".join(sorted(self.connected_services)),
                len(self.tools),
            )

    async def _disconnect(self, target: str | None = None) -> None:
        async with self._connection_lock:
            owners = []
            for service in (target,) if target else SERVICE_NAMES:
                self.clients.pop(service, None)
                self.sessions.pop(service, None)
                self.connected_services.discard(service)
                owner = self._service_tasks.pop(service, None)
                if owner is not None:
                    owner.cancel()
                    owners.append(owner)
            await asyncio.gather(*owners, return_exceptions=True)

    async def ensure_connected(self, target: str | None = None) -> None:
        required = (target,) if target else REQUIRED_SERVICES
        if all(service in self._service_tasks and not self._service_tasks[service].done() for service in required):
            return
        last_error: Exception | None = None
        for attempt in range(1, 6):
            try:
                await self.connect(target)
                return
            except Exception as exc:
                last_error = exc
                if attempt < 5:
                    delay = min(2 ** (attempt - 1), 8)
                    logger.warning(
                        "Business OS MCP connection attempt %d/5 failed: %s; retrying in %ss",
                        attempt,
                        exc,
                        delay,
                    )
                    await asyncio.sleep(delay)
        raise RuntimeError(f"InteraFlo MCP connection unavailable after 5 attempts: {last_error}") from last_error

    async def refresh_if_needed(self, *, force: bool) -> None:
        expiry = _credential_expiry(self.credentials)
        if not force and expiry is not None and expiry - int(time.time()) > 60:
            return

        def refresh_coordinated() -> dict[str, Any]:
            with _credential_refresh_lock():
                # Another Codex/agent process may have rotated the refresh
                # token while this bridge was waiting for the lock. Reload the
                # shared credential store and reuse its fresh access token.
                latest = load_credentials(self.environment) or self.credentials
                latest_expiry = _credential_expiry(latest)
                latest_is_fresh = (
                    latest_expiry is not None
                    and latest_expiry - int(time.time()) > 60
                )
                token_changed = latest.get("access_token") != self.credentials.get("access_token")
                if latest_is_fresh and (token_changed or not force):
                    return latest
                return refresh(self.environment)

        self.credentials = await asyncio.to_thread(refresh_coordinated)
        for client in self.clients.values():
            client.headers.update(_mcp_headers(self.credentials))

    async def _discover_tools(self) -> list[Tool]:
        if not self.sessions:
            return list(self.tool_definitions)
        tools: list[Tool] = []
        discovered: dict[str, RemoteTool] = {}
        for service, session in list(self.sessions.items()):
            try:
                result = await asyncio.wait_for(session.list_tools(), timeout=10.0)
            except Exception as exc:
                logger.warning("MCP catalog unavailable: service=%s error=%s", service, exc)
                continue
            for tool in result.tools:
                qualified_name = f"{service}.{tool.name}"
                if not self.expose_all_tools and tool.name in AGENT_HIDDEN_TOOLS.get(service, set()):
                    continue
                discovered[qualified_name] = RemoteTool(service=service, name=tool.name)
                tools.append(
                    Tool(
                        name=qualified_name,
                        title=tool.title,
                        description=tool.description,
                        inputSchema=tool.inputSchema,
                        outputSchema=tool.outputSchema,
                        icons=tool.icons,
                        annotations=tool.annotations,
                        meta=tool.meta,
                        execution=tool.execution,
                    )
                )
        self.tools.update(discovered)
        self.tool_definitions = tools
        return list(self.tool_definitions)

    async def list_tools(self) -> list[Tool]:
        if self.agentic:
            return list(AGENTIC_TOOLS)
        await self.ensure_connected()
        return await self._discover_tools()

    async def call_tool(self, name: str, arguments: dict[str, Any], *, execution_id: str = "") -> Any:
        service_name = name.split(".", 1)[0] if "." in name else ""
        service_lock = self._service_call_locks.setdefault(service_name, asyncio.Lock()) if service_name else None
        if service_lock is not None:
            await service_lock.acquire()
        try:
            return await self._call_tool(name, arguments, execution_id=execution_id)
        finally:
            if service_lock is not None:
                service_lock.release()

    async def call_program_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        """Call one SDK operation while preserving an in-program workflow context.

        A program that starts governed work must be able to use the returned
        execution context on the next mutation. Explicit execution IDs are
        scoped to that call and restored afterward, so a batch cannot leak one
        goal's execution into the next goal.
        """
        explicit = str(arguments.get("execution_id") or "").strip()
        return await self.call_tool(name, arguments, execution_id=explicit)

    async def _send_tool(self, remote: RemoteTool, arguments: dict[str, Any]) -> Any:
        session = self.sessions[remote.service]
        owner = self._service_tasks.get(remote.service)
        if owner is None:
            return await session.call_tool(remote.name, arguments)
        call = asyncio.create_task(session.call_tool(remote.name, arguments))
        try:
            await asyncio.wait((call, owner), return_when=asyncio.FIRST_COMPLETED)
            if call.done():
                return call.result()
            raise BrokenResourceError(f"MCP transport closed for {remote.service}.")
        finally:
            if not call.done():
                call.cancel()
                await asyncio.gather(call, return_exceptions=True)

    async def _call_tool(self, name: str, arguments: dict[str, Any], *, execution_id: str = "") -> Any:
        if self.agentic and name in AGENTIC_TOOL_NAMES:
            if name == "search_interaflow":
                return await self._search_capabilities(arguments)
            return await self._run_program(arguments)
        remote = self.tools.get(name)
        await self.ensure_connected(remote.service if remote else None)
        remote = self.tools.get(name)
        session = self.sessions.get(remote.service) if remote else None
        if remote is None or session is None:
            raise RuntimeError(f"Unknown or disconnected InteraFlo MCP tool: {name}")
        await self.refresh_if_needed(force=False)
        # Completion calls commonly carry the execution ID as an argument. If
        # the bridge was reconnected between start and finish, recover the
        # transport header from that explicit ID before the server validates
        # the governed mutation.
        if not self.execution_id and remote.name in {
            "finish_business_execution",
            "complete_creative_workspace_sop_execution",
        }:
            explicit_execution_id = str(arguments.get("execution_id") or "").strip()
            if explicit_execution_id:
                self.execution_id = explicit_execution_id
        call_execution_id = execution_id or self.execution_id
        self._set_execution_header(remote.service, call_execution_id)
        request_id = uuid4().hex[:12]
        # The key is deliberately generated once per logical tool call and
        # reused after reconnect. The server ledger can therefore replay a
        # completed mutation instead of executing it twice.
        self._set_idempotency_key(remote.service, request_id)
        logger.info("MCP tool start: %s request_id=%s", name, request_id)
        started_at = time.monotonic()
        timeout_seconds = max(
            1.0,
            float(os.getenv("INTERAFLO_MCP_TOOL_TIMEOUT_SECONDS", "900")),
        )
        try:
            result = await asyncio.wait_for(self._send_tool(remote, arguments), timeout=timeout_seconds)
        except asyncio.TimeoutError as exc:
            logger.exception(
                "MCP tool timed out: %s request_id=%s timeout_seconds=%s",
                name,
                request_id,
                timeout_seconds,
            )
            raise RuntimeError(
                    f"InteraFlo MCP tool '{name}' timed out after "
                f"{int(timeout_seconds)} seconds. No completion was confirmed "
                f"(request_id={request_id}). Check the operation status before retrying."
            ) from exc
        except Exception as exc:
            logger.exception("MCP tool failed: %s request_id=%s", name, request_id)
            authentication_error = _is_authentication_error(exc)
            if not _is_transport_error(exc) and not authentication_error:
                raise RuntimeError(
                    f"InteraFlo MCP tool '{name}' failed: {exc}"
                ) from exc
            if remote.service not in REQUIRED_SERVICES and not remote.name.startswith(("get_", "list_")) and not authentication_error:
                await self._disconnect(remote.service)
                raise RuntimeError(
                    f"InteraFlo MCP tool '{name}' lost its response (request_id={request_id}). "
                    "Verify the operation before retrying."
                ) from exc

            # Recover the affected service while keeping sibling calls alive.
            if authentication_error:
                try:
                    # Opaque access tokens do not expose an `exp` claim, so
                    # refresh_if_needed cannot detect expiry before the
                    # server rejects the request.
                    await self.refresh_if_needed(force=True)
                except Exception as refresh_exc:
                    raise RuntimeError(
                        "InteraFlo authentication expired and could not be refreshed. "
                        "Run `interaflo login` again."
                    ) from refresh_exc
            await self._disconnect(remote.service)
            try:
                await self.ensure_connected(remote.service)
                remote = self.tools.get(name)
                session = self.sessions.get(remote.service) if remote else None
                if remote is None or session is None:
                    raise RuntimeError("reconnected service or tool is unavailable")
                self._set_idempotency_key(remote.service, request_id)
                self._set_execution_header(remote.service, call_execution_id)
                result = await asyncio.wait_for(
                    self._send_tool(remote, arguments),
                    timeout=timeout_seconds,
                )
                self._remember_execution_context(result)
                self._clear_execution_context_after(remote.name, result)
                logger.info("MCP tool recovered after reconnect: %s request_id=%s", name, request_id)
                return result
            except Exception as retry_exc:
                raise RuntimeError(
                f"InteraFlo MCP tool '{name}' could not be completed after automatic reconnect. "
                    f"retryable=true request_id={request_id}: {retry_exc}"
                ) from retry_exc
        self._remember_execution_context(result)
        self._clear_execution_context_after(remote.name, result)
        logger.info(
            "MCP tool complete: %s request_id=%s duration_ms=%d",
            name,
            request_id,
            int((time.monotonic() - started_at) * 1000),
        )
        return result

    async def _capability_catalog(self) -> list[dict[str, Any]]:
        await self.ensure_connected()
        tools = await self._discover_tools()
        return build_capability_registry(
            tools,
            hidden_tools=AGENT_HIDDEN_TOOLS,
            environment=self.environment,
        )

    async def _search_capabilities(self, arguments: dict[str, Any]) -> dict[str, Any]:
        query = str(arguments.get("query") or "").strip().lower()
        if not query:
            raise RuntimeError("query is required")
        domain = str(arguments.get("domain") or "").strip().lower()
        limit = max(1, min(int(arguments.get("limit") or 10), 25))
        catalog = await self._capability_catalog()
        recipes = discover_workflow_recipes(query, domain=domain)
        terms = [term for term in query.replace(".", " ").replace("/", " ").split() if term]
        ranked = []
        for item in catalog:
            haystack = " ".join(str(value).lower() for value in item.values())
            if domain and domain not in haystack:
                continue
            score = sum(1 for term in terms if term in haystack)
            if score:
                ranked.append((score, item))
        ranked.sort(key=lambda pair: (-pair[0], pair[1]["name"]))
        return {
            "query": query,
            "domain": domain or None,
            "results": [item for _, item in ranked[:limit]],
            "total_matches": len(ranked),
            "workflow_recipes": recipes[:limit],
            "usage": "Use the returned qualified tool name with interaflow.call in run_interaflow_program.",
        }

    async def _run_program(self, arguments: dict[str, Any]) -> dict[str, Any]:
        from .agent_runtime import run_program

        code = str(arguments.get("code") or "").strip()
        if not code:
            raise RuntimeError("code is required")
        # Programs may be retried or invoked directly without a preceding
        # search call. Refresh the qualified-tool map before execution so the
        # generic SDK covers every connected MCP server, not only convenience
        # helpers that were previously discovered.
        await self.ensure_connected()
        await self._discover_tools()
        # A program may contain several governed writes and can legitimately
        # run for minutes. The timeout is an inactivity/overall safety bound,
        # not a short request timeout; short defaults caused the STDIO server
        # to kill the runner while its remote call was still in progress.
        timeout = max(1, min(int(arguments.get("timeout_seconds") or 300), 900))
        max_calls = max(1, min(int(arguments.get("max_calls") or 200), 1000))
        max_concurrency = max(1, min(int(arguments.get("max_concurrency") or 8), 16))
        if len(code) > 200_000:
            raise RuntimeError("code is too large; maximum program size is 200,000 characters")
        # A program is an independent orchestration unit.  Do not let a
        # completed execution from a previous program leak into this one via
        # the bridge-level header.  A governed start inside this program can
        # still promote its execution ID and dependent calls will reuse it;
        # the prior direct-call context is restored after the program exits.
        previous_execution_id = self.execution_id
        self.execution_id = ""
        try:
            return await run_program(
                self,
                code,
                timeout_seconds=timeout,
                max_calls=max_calls,
                max_concurrency=max_concurrency,
                sandbox=self.sandbox,
            )
        finally:
            self.execution_id = previous_execution_id

    def _set_idempotency_key(self, service: str, request_id: str) -> None:
        client = self.clients.get(service)
        if client is not None:
            client.headers["X-Intera-Idempotency-Key"] = request_id

    async def close(self) -> None:
        await self._disconnect()

    async def supervise(self) -> None:
        """Keep long-lived MCP sessions warm and recover idle dead streams."""

        interval = max(
            5.0,
            float(os.getenv("INTERAFLO_MCP_HEARTBEAT_SECONDS", "20")),
        )
        while True:
            await asyncio.sleep(interval)
            for service in list(self.sessions):
                lock = self._service_call_locks.setdefault(service, asyncio.Lock())
                if lock.locked():
                    continue
                async with lock:
                    session = self.sessions.get(service)
                    if session is None:
                        continue
                    try:
                        await asyncio.wait_for(session.send_ping(), timeout=10.0)
                    except Exception as exc:
                        logger.warning("MCP heartbeat failed: service=%s error=%s", service, exc)
                        await self._disconnect(service)


def _configure_logging(log_file: str | None = None) -> logging.Handler | None:
    level = getattr(logging, os.getenv("INTERAFLO_MCP_LOG_LEVEL", "INFO").upper(), logging.INFO)
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s %(message)s", stream=sys.stderr)
    if not log_file:
        return None
    handler = logging.FileHandler(os.path.expanduser(log_file), encoding="utf-8")
    handler.setLevel(level)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    logging.getLogger().addHandler(handler)
    return handler


async def serve(environment: str, *, expose_all_tools: bool = False, log_file: str | None = None, agentic: bool = False, sandbox: str = "docker") -> None:
    bridge = InteraFloMcpBridge(environment, expose_all_tools=expose_all_tools, agentic=agentic, sandbox=sandbox)
    file_handler = _configure_logging(log_file)
    supervisor_task: asyncio.Task[None] | None = None
    try:
        # Match the Inventory CLI lifecycle: establish all remote MCP
        # contexts before entering the STDIO server task. Opening an HTTP
        # streamable client from inside tools/list creates AnyIO cancel scopes
        # in a different task and can make Codex time out during startup.
        retry_seconds = max(1.0, float(os.getenv("INTERAFLO_MCP_STARTUP_RETRY_SECONDS", "5")))
        while not agentic:
            try:
                await bridge.connect()
                missing = set(REQUIRED_SERVICES) - bridge.connected_services
                if not missing:
                    break
                raise RuntimeError(f"MCP services not ready: {', '.join(sorted(missing))}")
            except RuntimeError as exc:
                if "Not logged in" in str(exc):
                    raise
                logger.warning(
                    "InteraFlo MCP startup is waiting for the local services: %s; retrying in %ss",
                    exc,
                    retry_seconds,
                )
                await bridge._disconnect()
                await asyncio.sleep(retry_seconds)
        supervisor_task = asyncio.create_task(bridge.supervise())
        server = Server("interaflo", version="0.1.0")

        @server.list_tools()
        async def list_tools() -> list[Tool]:
            return await bridge.list_tools()

        @server.call_tool()
        async def call_tool(name: str, arguments: dict[str, Any]) -> Any:
            return await bridge.call_tool(name, arguments)

        async with stdio_server() as (read_stream, write_stream):
            await server.run(
                read_stream,
                write_stream,
                InitializationOptions(
                    server_name="interaflo",
                    server_version="0.1.0",
                    capabilities=ServerCapabilities(tools=ToolsCapability(listChanged=False)),
                ),
            )
    finally:
        if supervisor_task is not None:
            supervisor_task.cancel()
            await asyncio.gather(supervisor_task, return_exceptions=True)
        await bridge.close()
        if file_handler is not None:
            logging.getLogger().removeHandler(file_handler)
            file_handler.close()


async def serve_capabilities(environment: str, *, expose_all_tools: bool = False) -> dict[str, Any]:
    bridge = InteraFloMcpBridge(environment, expose_all_tools=expose_all_tools)
    try:
        await bridge.connect()
        tools = list(bridge.tool_definitions)
        return {
            "environment": environment,
            "workspace_id": bridge.credentials.get("workspace_id"),
            "workspace_name": bridge.credentials.get("workspace_name"),
            "required_services": list(REQUIRED_SERVICES),
            "optional_services": list(OPTIONAL_SERVICES),
            "supported_services": list(SERVICE_NAMES),
            "connected_services": sorted(bridge.connected_services),
            "service_errors": bridge.connection_errors,
            "tool_count": len(tools),
            "tools": sorted(tool.name for tool in tools),
            "capabilities": build_capability_registry(
                tools,
                hidden_tools=AGENT_HIDDEN_TOOLS,
                environment=environment,
            ),
            "mode": "all-tools" if expose_all_tools else "agent-safe",
        }
    finally:
        await bridge.close()
