from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import subprocess
import sys
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from . import __version__
from .auth import load_active_environment, load_credentials, login, refresh, revoke


def _environment_flags(parser: argparse.ArgumentParser) -> None:
    # Production is the public default. These overrides remain available for
    # contributors and automation, but should not dominate normal CLI help.
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--localhost", dest="environment", action="store_const", const="localhost", help=argparse.SUPPRESS)
    group.add_argument("--dev", dest="environment", action="store_const", const="dev", help=argparse.SUPPRESS)
    group.add_argument("--production", dest="environment", action="store_const", const="production", help=argparse.SUPPRESS)
    parser.set_defaults(environment=None)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="interaflo",
        description="Authenticate with InteraFlo and expose Business OS MCP tools.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    for name, help_text in (
        ("login", "Sign in to InteraFlo through the browser."),
        ("logout", "Revoke the stored InteraFlo refresh token."),
        ("status", "Show the stored InteraFlo connection."),
        ("refresh", "Refresh the stored InteraFlo access token."),
    ):
        command = commands.add_parser(name, help=help_text)
        _environment_flags(command)

    upgrade = commands.add_parser("upgrade", help="Upgrade the installed InteraFlo CLI package.")
    upgrade.add_argument("--manager", choices=("auto", "uv", "pip"), default="auto")
    doctor = commands.add_parser("doctor", help="Verify authentication, MCP connectivity, and tool discovery.")
    _environment_flags(doctor)
    doctor.add_argument("--json", action="store_true", dest="json_output")

    workspace = commands.add_parser("workspace", help="Manage the active Business OS workspace.")
    workspace_commands = workspace.add_subparsers(dest="workspace_command", required=True)
    workspace_list = workspace_commands.add_parser("list", help="List accessible workspaces.")
    _environment_flags(workspace_list)
    workspace_list.add_argument("--json", action="store_true", dest="json_output")
    workspace_use = workspace_commands.add_parser("use", help="Approve a workspace through the browser.")
    _environment_flags(workspace_use)
    workspace_use.add_argument("workspace_id")

    mcp = commands.add_parser("mcp", help="Expose Business OS MCP tools to an AI client.")
    mcp_commands = mcp.add_subparsers(dest="mcp_command", required=True)
    serve = mcp_commands.add_parser("serve", help="Run the local STDIO MCP bridge.")
    _environment_flags(serve)
    serve.add_argument("--all-tools", action="store_true")
    serve.add_argument("--log-file")
    serve_http = mcp_commands.add_parser(
        "serve-http",
        help="Run a user-owned local Streamable HTTP MCP gateway for Codex.",
    )
    _environment_flags(serve_http)
    serve_http.add_argument("--host", default="127.0.0.1")
    serve_http.add_argument("--port", type=int, default=8010)
    serve_http.add_argument("--all-tools", action="store_true")
    tools = mcp_commands.add_parser("tools", help="List available Business OS MCP tools.")
    _environment_flags(tools)
    tools.add_argument("--all-tools", action="store_true")
    tools.add_argument("--json", action="store_true", dest="json_output")

    agent = commands.add_parser("agent", help="Expose the Interaflow agentic programming interface.")
    agent_commands = agent.add_subparsers(dest="agent_command", required=True)
    agent_http = agent_commands.add_parser(
        "serve-http",
        help="Run the persistent HTTP agentic programming interface for Codex.",
    )
    _environment_flags(agent_http)
    agent_http.add_argument("--host", default="127.0.0.1")
    agent_http.add_argument("--port", type=int, default=8010)
    agent_http.add_argument("--sandbox", choices=("docker", "local"), default="docker")
    agent_serve = agent_commands.add_parser(
        "serve",
        help="Run the capability-search and TypeScript-compatible program MCP server.",
    )
    _environment_flags(agent_serve)
    agent_serve.add_argument("--log-file")
    agent_serve.add_argument("--sandbox", choices=("docker", "local"), default="docker")
    agent_types = agent_commands.add_parser(
        "types",
        help="Generate TypeScript declarations and a capability manifest from live MCP tools.",
    )
    _environment_flags(agent_types)
    agent_types.add_argument("--output", default="interaflow.generated.d.ts")
    agent_types.add_argument("--manifest")
    return parser


async def _list_mcp_tools(environment: str, *, expose_all_tools: bool, json_output: bool) -> None:
    from .mcp_bridge import serve_capabilities

    payload = await serve_capabilities(environment, expose_all_tools=expose_all_tools)
    if json_output:
        print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
        return
    print(f"Environment: {payload['environment']}")
    print(f"Connected service: {', '.join(payload['connected_services']) or 'none'}")
    print(f"Tool count: {payload['tool_count']}")
    for name in payload["tools"]:
        print(f"- {name}")


def _upgrade_manager(manager: str) -> str:
    if manager != "auto":
        return manager
    executable = Path(sys.executable).resolve()
    return "uv" if "uv" in executable.name.lower() or "uv" in {part.lower() for part in executable.parts} else "pip"


def _upgrade_cli(manager: str) -> int:
    selected = _upgrade_manager(manager)
    if selected == "uv":
        executable = shutil.which("uv")
        if not executable:
            raise RuntimeError("uv is not on PATH; retry with `interaflo upgrade --manager pip`.")
        command = [executable, "tool", "upgrade", "interaflo-cli"]
    else:
        command = [sys.executable, "-m", "pip", "install", "--upgrade", "interaflo-cli"]
    return subprocess.run(command, check=False).returncode


def _unwrap_tool_result(value: object) -> object:
    structured = getattr(value, "structuredContent", None) or getattr(value, "structured_content", None)
    if isinstance(structured, dict):
        return structured.get("result", structured)
    if isinstance(value, dict):
        return value.get("result", value)
    return value


async def _list_workspaces(environment: str, *, json_output: bool) -> None:
    from .mcp_bridge import InteraFloMcpBridge

    bridge = InteraFloMcpBridge(environment)
    try:
        await bridge.connect()
        result = await bridge.call_tool("os_domain.list_business_workspaces", {})
        payload = _unwrap_tool_result(result)
        if isinstance(payload, list):
            workspaces = payload
        elif isinstance(payload, dict):
            workspaces = payload.get("results", payload.get("workspaces", []))
        else:
            raise RuntimeError("Business OS returned an invalid workspace list.")
        response = {
            "environment": environment,
            "active_workspace_id": bridge.credentials.get("workspace_id"),
            "active_workspace_name": bridge.credentials.get("workspace_name"),
            "workspaces": workspaces if isinstance(workspaces, list) else [],
        }
        if json_output:
            print(json.dumps(response, ensure_ascii=False, indent=2, sort_keys=True))
            return
        print(f"Environment: {environment}")
        for workspace in response["workspaces"]:
            if isinstance(workspace, dict):
                workspace_id = workspace.get("id") or workspace.get("workspace_id")
                name = workspace.get("name") or workspace.get("title") or workspace_id
                active = " (active)" if str(workspace_id) == str(response["active_workspace_id"]) else ""
                print(f"- {name}{active} id={workspace_id}")
    finally:
        await bridge.close()


async def _doctor(environment: str, *, json_output: bool) -> int:
    from .mcp_bridge import REQUIRED_SERVICES, serve_capabilities

    credentials = load_credentials(environment)
    report: dict[str, object] = {
        "environment": environment,
        "cli_version": __version__,
        "package_version": None,
        "authenticated": bool(credentials and credentials.get("access_token")),
        "workspace_id": credentials.get("workspace_id") if credentials else None,
        "workspace_name": credentials.get("workspace_name") if credentials else None,
        "required_services": list(REQUIRED_SERVICES),
        "connected_services": [],
        "tool_count": 0,
        "status": "failed",
        "checks": [],
    }
    try:
        report["package_version"] = version("interaflo-cli")
    except PackageNotFoundError:
        report["package_version"] = "source-checkout"
    if not report["authenticated"]:
        report["checks"] = ["not_authenticated"]
    else:
        try:
            payload = await serve_capabilities(environment)
            connected = sorted(payload.get("connected_services") or [])
            report.update({
                "connected_services": connected,
                "tool_count": payload.get("tool_count", 0),
                "service_errors": payload.get("service_errors", {}),
                "status": "ok" if set(REQUIRED_SERVICES).issubset(connected) and payload.get("tool_count", 0) else "failed",
                "checks": ["authentication", "mcp_service_connection", "tool_discovery"],
            })
        except Exception as exc:
            report.update({"error": str(exc), "checks": ["authentication", "mcp_service_connection"]})
    if json_output:
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(f"Environment: {environment}")
        print(f"CLI: {report['cli_version']} (installed: {report['package_version']})")
        print(f"Workspace: {report.get('workspace_name') or report.get('workspace_id') or 'none'}")
        print(f"Connected services: {', '.join(report['connected_services']) or 'none'}")
        if report.get("service_errors"):
            for service, error in report["service_errors"].items():
                print(f"Service error ({service}): {error}")
        print(f"MCP tools: {report['tool_count']}")
        if report.get("error"):
            print(f"Error: {report['error']}")
        print(f"Doctor status: {report['status']}")
    return 0 if report["status"] == "ok" else 1


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    # Login explicitly selects an environment; every subsequent command uses
    # that selection unless the caller supplies an override. This keeps a
    # Codex bridge registered as `interaflo mcp serve` aligned with the last
    # environment the user authenticated against.
    if args.environment is None:
        args.environment = "production" if args.command == "login" else (load_active_environment() or "production")
    try:
        if args.command == "login":
            credentials = login(args.environment)
            print(f"Connected to workspace: {credentials.get('workspace_name') or credentials.get('workspace_id')}")
            print("InteraFlo authentication is ready.")
        elif args.command == "logout":
            revoke(args.environment)
            print(f"Logged out of the {args.environment} InteraFlo environment.")
        elif args.command == "refresh":
            credentials = refresh(args.environment)
            print(f"Access token refreshed for workspace: {credentials.get('workspace_name') or credentials.get('workspace_id')}")
        elif args.command == "upgrade":
            return _upgrade_cli(args.manager)
        elif args.command == "doctor":
            return asyncio.run(_doctor(args.environment, json_output=args.json_output))
        elif args.command == "status":
            credentials = load_credentials(args.environment)
            if not credentials:
                print(f"Not logged in to the {args.environment} InteraFlo environment.")
                return 1
            print(f"Environment: {args.environment}")
            print(f"Workspace: {credentials.get('workspace_name') or credentials.get('workspace_id')}")
            print("Status: connected")
        elif args.command == "workspace" and args.workspace_command == "use":
            credentials = login(args.environment, preferred_profile_id=args.workspace_id)
            print(f"Connected to workspace: {credentials.get('workspace_name') or credentials.get('workspace_id')}")
        elif args.command == "workspace" and args.workspace_command == "list":
            asyncio.run(_list_workspaces(args.environment, json_output=args.json_output))
        elif args.command == "mcp" and args.mcp_command == "serve":
            from .mcp_bridge import serve

            asyncio.run(serve(args.environment, expose_all_tools=args.all_tools, log_file=args.log_file))
        elif args.command == "mcp" and args.mcp_command == "serve-http":
            from .http_server import run_http

            run_http(
                args.environment,
                host=args.host,
                port=args.port,
                expose_all_tools=args.all_tools,
            )
        elif args.command == "agent" and args.agent_command == "serve-http":
            from .http_server import run_http

            run_http(
                args.environment,
                host=args.host,
                port=args.port,
                agentic=True,
                sandbox=args.sandbox,
            )
        elif args.command == "mcp" and args.mcp_command == "tools":
            asyncio.run(
                _list_mcp_tools(
                    args.environment,
                    expose_all_tools=args.all_tools,
                    json_output=args.json_output,
                )
            )
        elif args.command == "agent" and args.agent_command == "serve":
            from .mcp_bridge import serve

            asyncio.run(serve(args.environment, agentic=True, log_file=args.log_file, sandbox=args.sandbox))
        elif args.command == "agent" and args.agent_command == "types":
            from .agent_runtime.typescript import generate_typescript_declarations
            from .mcp_bridge import InteraFloMcpBridge

            async def generate() -> tuple[list[dict[str, object]], str]:
                bridge = InteraFloMcpBridge(args.environment)
                try:
                    await bridge.connect()
                    catalog = await bridge._capability_catalog()
                    return catalog, generate_typescript_declarations(catalog)
                finally:
                    await bridge.close()

            catalog, declarations = asyncio.run(generate())
            output = Path(args.output).expanduser().resolve()
            output.write_text(declarations, encoding="utf-8")
            if args.manifest:
                manifest = Path(args.manifest).expanduser().resolve()
                manifest.write_text(json.dumps(catalog, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            print(f"Generated {len(catalog)} MCP tool declarations in {output}")
        return 0
    except KeyboardInterrupt:
        print("\nOperation cancelled.", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
