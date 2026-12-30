"""Bounded local runner for Interaflow agent programs."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any


_MUTATION_PREFIXES = (
    "create_", "update_", "submit_", "review_", "save_", "start_", "finish_",
    "complete_", "approve_", "reject_", "cancel_", "transition_", "import_",
)


def _requires_mutation_receipt(tool_name: str) -> bool:
    operation = tool_name.rsplit(".", 1)[-1]
    return operation == "reconcile_business_execution" or operation.startswith(_MUTATION_PREFIXES)


def _call_arguments(message: dict[str, Any]) -> dict[str, Any]:
    """Read a runner call without dropping fields from the program payload.

    ``arguments`` is the canonical runner envelope key.  ``args`` is accepted
    as a compatibility alias because older bundled runners used that name.
    Do not reconstruct this mapping from a tool schema: optional fields such
    as ``content_markdown`` must reach the remote MCP server unchanged.
    """
    raw = message.get("arguments")
    if raw is None:
        raw = message.get("args")
    return dict(raw) if isinstance(raw, dict) else {}


async def run_program(
    bridge: Any,
    code: str,
    *,
    timeout_seconds: int,
    max_calls: int = 200,
    max_concurrency: int = 8,
    sandbox: str = "docker",
) -> dict[str, Any]:
    runner = str(Path(__file__).with_name("runner.js"))
    if sandbox == "docker":
        command = [
            "docker", "run", "--rm", "-i", "--init", "--network=none",
            "--read-only", "--tmpfs", "/tmp:rw,noexec,nosuid,size=16m",
            "--pids-limit", "64", "--memory", "256m", "--cpus", "1",
            "--security-opt", "no-new-privileges",
            "-v", f"{runner}:/interaflow-runner.js:ro",
            "node:22-alpine", "node", "/interaflow-runner.js",
        ]
    elif sandbox == "local":
        command = ["node", runner]
    else:
        raise RuntimeError(f"Unsupported agent sandbox: {sandbox}")
    try:
        process = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except FileNotFoundError as exc:
        requirement = "Docker with access to node:22-alpine" if sandbox == "docker" else "Node.js 20 or newer"
        raise RuntimeError(f"{requirement} is required for the selected Interaflow program sandbox.") from exc

    assert process.stdin is not None
    assert process.stdout is not None
    process.stdin.write((json.dumps({
        "type": "program",
        "code": code,
        "max_calls": max_calls,
        "max_concurrency": max_concurrency,
    }) + "\n").encode())
    await process.stdin.drain()

    send_lock = asyncio.Lock()
    call_semaphore = asyncio.Semaphore(max(1, min(max_concurrency, 16)))
    call_tasks: set[asyncio.Task[None]] = set()

    async def send(payload: dict[str, Any]) -> None:
        async with send_lock:
            process.stdin.write((json.dumps(payload, default=str) + "\n").encode())
            await process.stdin.drain()

    async def handle_call(message: dict[str, Any]) -> None:
        async with call_semaphore:
            tool_name = str(message.get("tool") or "")
            if not tool_name or tool_name not in bridge.tools:
                await send({"type": "response", "id": message.get("id"), "error": f"Unknown Interaflow capability: {tool_name}"})
                return
            try:
                arguments = _call_arguments(message)
                result = await bridge.call_program_tool(tool_name, arguments)
                is_error = result.get("isError") if isinstance(result, dict) else getattr(result, "isError", False)
                if is_error:
                    content = result.get("content", []) if isinstance(result, dict) else getattr(result, "content", [])
                    errors = [item.get("text") if isinstance(item, dict) else getattr(item, "text", None) for item in content]
                    raise RuntimeError("; ".join(filter(None, errors)) or f"Interaflow tool '{tool_name}' failed.")
                payload = bridge._result_value(result)
                if isinstance(payload, dict) and payload.get("ok") is False and payload.get("error_code"):
                    detail = payload.get("detail") or payload["error_code"]
                    request_id = payload.get("request_id")
                    raise RuntimeError(f"{detail} (request_id={request_id})" if request_id else str(detail))
                if _requires_mutation_receipt(tool_name) and payload in (None, {}, []):
                    raise RuntimeError(
                        f"Interaflow mutation '{tool_name}' returned no receipt. "
                        "No page, record, or execution ID was confirmed; the mutation was not treated as successful."
                    )
                if tool_name == "project_management.review_pm_epic":
                    record = payload.get("record", payload) if isinstance(payload, dict) else {}
                    decision = arguments.get("decision")
                    expected_status = {"approved": "succeeded", "rejected": "failed", "changes_requested": "running"}
                    if (
                        not isinstance(record, dict)
                        or decision not in expected_status
                        or record.get("id") != arguments.get("execution_id")
                        or record.get("status") != expected_status[decision]
                        or (record.get("review") or {}).get("decision") != decision
                    ):
                        raise RuntimeError("Epic review returned no matching verdict and execution transition. Check its review context before retrying.")
                await send({"type": "response", "id": message.get("id"), "result": payload})
            except Exception as exc:
                await send({"type": "response", "id": message.get("id"), "error": str(exc)})

    def track_call(task: asyncio.Task[None]) -> None:
        call_tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            # The response path already serializes tool failures. Keep an
            # unexpected task exception visible without killing the broker.
            task.exception()

    try:
        while True:
            raw = await asyncio.wait_for(process.stdout.readline(), timeout=timeout_seconds)
            if not raw:
                stderr = await process.stderr.read()
                raise RuntimeError(stderr.decode().strip() or "The Interaflow program exited without a result.")
            message = json.loads(raw.decode())
            message_type = message.get("type")
            if message_type == "call":
                task = asyncio.create_task(handle_call(message))
                call_tasks.add(task)
                task.add_done_callback(track_call)
                continue
            if message_type == "result":
                if call_tasks:
                    await asyncio.gather(*call_tasks, return_exceptions=True)
                await process.wait()
                return {"status": "completed", "result": message.get("result")}
            if message_type == "error":
                if call_tasks:
                    await asyncio.gather(*call_tasks, return_exceptions=True)
                await process.wait()
                raise RuntimeError(str(message.get("error") or "Interaflow program failed."))
            raise RuntimeError("The Interaflow program runner returned an invalid message.")
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
