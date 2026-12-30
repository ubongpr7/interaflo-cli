from __future__ import annotations

import asyncio
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from interaflo_cli.capabilities import (
    discover_workflow_recipes,
    build_capability_registry,
)
from interaflo_cli.mcp_bridge import (
    OPTIONAL_SERVICES,
    REQUIRED_SERVICES,
    SERVICE_NAMES,
    InteraFloMcpBridge,
    RemoteTool,
    _service_url,
    _is_authentication_error,
    _credential_expiry,
)
from interaflo_cli.agent_runtime.typescript import generate_typescript_declarations
from interaflo_cli.agent_runtime import _call_arguments, _requires_mutation_receipt, run_program


class AgenticInterfaceContractTests(unittest.TestCase):
    def test_all_mcp_services_are_registered(self) -> None:
        self.assertEqual(
            SERVICE_NAMES,
            ("users", "os_domain", "creative_os", "project_management"),
        )
        self.assertEqual(set(REQUIRED_SERVICES) | set(OPTIONAL_SERVICES), set(SERVICE_NAMES))
        for service in SERVICE_NAMES:
            self.assertTrue(_service_url("localhost", service).endswith("/mcp/"))

    def test_registry_preserves_schemas_and_metadata(self) -> None:
        tool = SimpleNamespace(
            name="project_management.get_pm_project_goal",
            description="Read one project goal.",
            inputSchema={"type": "object", "properties": {"goal_id": {"type": "string"}}, "required": ["goal_id"]},
            outputSchema={"type": "object"},
            annotations=None,
        )
        registry = build_capability_registry(
            [tool], hidden_tools={service: set() for service in SERVICE_NAMES}, environment="localhost"
        )
        self.assertEqual(registry[0]["input_schema"]["required"], ["goal_id"])
        self.assertEqual(registry[0]["output_schema"]["type"], "object")
        self.assertEqual(registry[0]["description"], "Read one project goal.")

    def test_workflow_recipes_cover_cross_domain_invariants(self) -> None:
        recipe_ids = {recipe["id"] for recipe in discover_workflow_recipes()}
        self.assertTrue({
            "project_goal_create_one_to_one",
            "project_goal_review",
            "sop_import_and_execute",
            "execution_recovery",
            "knowledge_graph_projection",
            "workspace_access",
        }.issubset(recipe_ids))
        goal_recipe = discover_workflow_recipes("goal review", domain="project_management")
        self.assertIn("project_goal_review", [recipe["id"] for recipe in goal_recipe])

    def test_declarations_include_every_discovered_tool(self) -> None:
        capabilities = [
            {"name": "users.list_accessible_company_profiles", "input_schema": {"type": "object"}},
            {"name": "creative_os.list_creative_products_tool", "input_schema": {"type": "object", "properties": {"limit": {"type": "integer"}}}},
            {"name": "project_management.get_pm_project", "input_schema": {"type": "object", "properties": {"project_id": {"type": "string"}}}},
        ]
        output = generate_typescript_declarations(capabilities)
        self.assertIn('"users.list_accessible_company_profiles"', output)
        self.assertIn('"creative_os.list_creative_products_tool"', output)
        self.assertIn('"project_management.get_pm_project"', output)
        self.assertIn("limit?: number", output)

    def test_result_value_does_not_hide_content_payload_behind_empty_structured_result(self) -> None:
        result = SimpleNamespace(
            structuredContent={"result": {}},
            content=[SimpleNamespace(text='{"id": "page-1", "title": "Principle content"}')],
        )
        self.assertEqual(InteraFloMcpBridge._result_value(result)["id"], "page-1")
        dictionary_result = {
            "structuredContent": {"result": {}},
            "content": [{"type": "text", "text": '{"id": "page-2"}'}],
        }
        self.assertEqual(InteraFloMcpBridge._result_value(dictionary_result)["id"], "page-2")

    def test_mutations_require_a_receipt(self) -> None:
        self.assertTrue(_requires_mutation_receipt("os_domain.create_business_page"))

    def test_program_does_not_inherit_stale_execution_context(self) -> None:
        bridge = InteraFloMcpBridge("localhost", sandbox="local")
        bridge.execution_id = "completed-goal-execution"
        bridge.ensure_connected = AsyncMock()
        bridge._discover_tools = AsyncMock(return_value=[])
        observed = []

        async def fake_run_program(runtime, code, **kwargs):
            observed.append(runtime.execution_id)
            runtime.execution_id = "new-program-execution"
            return {"status": "completed"}

        with patch("interaflo_cli.agent_runtime.run_program", new=fake_run_program):
            result = asyncio.run(bridge._run_program({"code": "return 1;"}))

        self.assertEqual(result["status"], "completed")
        self.assertEqual(observed, [""])
        self.assertEqual(bridge.execution_id, "completed-goal-execution")
        self.assertTrue(_requires_mutation_receipt("project_management.create_pm_project_principle"))
        self.assertFalse(_requires_mutation_receipt("project_management.get_pm_project_principle"))

    def test_authentication_failures_are_detected_for_refresh(self) -> None:
        self.assertTrue(_is_authentication_error(RuntimeError("401 Unauthorized")))
        self.assertTrue(_is_authentication_error(RuntimeError("invalid token")))
        self.assertFalse(_is_authentication_error(RuntimeError("connection closed")))

    def test_opaque_credentials_have_a_proactive_refresh_deadline(self) -> None:
        self.assertEqual(
            _credential_expiry({"access_token": "opaque", "saved_at": 1000, "expires_in": 3600}),
            4600,
        )
        self.assertEqual(
            _credential_expiry({"access_token": "opaque", "saved_at": 1000}),
            1000 + 15 * 60,
        )

    def test_runner_arguments_preserve_optional_content_fields(self) -> None:
        markdown = "## Context\n\nA governed principle."
        self.assertEqual(
            _call_arguments({"arguments": {"project_id": "p1", "content_markdown": markdown}}),
            {"project_id": "p1", "content_markdown": markdown},
        )
        self.assertEqual(
            _call_arguments({"args": {"content_markdown": markdown}})["content_markdown"],
            markdown,
        )


class AgenticProgramConcurrencyTests(unittest.IsolatedAsyncioTestCase):
    async def test_transport_reconnect_reuses_write_key_without_closing_sibling(self) -> None:
        bridge = InteraFloMcpBridge("localhost")
        service = "project_management"
        name = f"{service}.review_pm_epic"
        bridge.tools[name] = RemoteTool(service=service, name="review_pm_epic")
        bridge.clients[service] = SimpleNamespace(headers={})
        sibling = bridge.sessions["os_domain"] = object()
        transport_closed = asyncio.Event()
        bridge._service_tasks[service] = asyncio.create_task(transport_closed.wait())
        sent_headers = []

        async def interrupted_call(operation, arguments):
            sent_headers.append(dict(bridge.clients[service].headers))
            transport_closed.set()
            await asyncio.Future()

        async def retry_call(operation, arguments):
            sent_headers.append(dict(bridge.clients[service].headers))
            return {"structuredContent": {"status": "running"}}

        async def ensure_connected(target=None):
            if target not in bridge.sessions:
                bridge.clients[target] = SimpleNamespace(headers={})
                bridge.sessions[target] = SimpleNamespace(call_tool=retry_call)

        bridge.sessions[service] = SimpleNamespace(call_tool=interrupted_call)
        bridge.ensure_connected = ensure_connected
        bridge.refresh_if_needed = AsyncMock()
        result = await asyncio.wait_for(bridge.call_program_tool(name, {"execution_id": "epic-run"}), timeout=2)
        self.assertEqual(bridge._result_payload(result), {"status": "running"})
        self.assertEqual(len(sent_headers), 2)
        self.assertEqual(sent_headers[0], sent_headers[1])
        self.assertEqual(sent_headers[0]["X-Intera-Execution-ID"], "epic-run")
        self.assertIs(bridge.sessions["os_domain"], sibling)

    async def test_parallel_reviews_send_each_execution_id_under_service_lock(self) -> None:
        bridge = InteraFloMcpBridge("localhost")
        name = "project_management.review_pm_epic"
        service = "project_management"
        bridge.tools[name] = RemoteTool(service=service, name="review_pm_epic")
        bridge.clients[service] = SimpleNamespace(headers={})
        bridge.ensure_connected = AsyncMock()
        bridge.refresh_if_needed = AsyncMock()
        sent = []

        async def call_tool(operation, arguments):
            await asyncio.sleep(0)
            sent.append((arguments["execution_id"], bridge.clients[service].headers["X-Intera-Execution-ID"]))
            return {"content": []}

        bridge.sessions[service] = SimpleNamespace(call_tool=call_tool)
        bridge.execution_id = "active-work"
        await asyncio.gather(*(
            bridge.call_program_tool(name, {"execution_id": execution_id})
            for execution_id in ("first", "second", "third")
        ))
        self.assertEqual(sent, [("first", "first"), ("second", "second"), ("third", "third")])
        self.assertEqual(bridge.execution_id, "active-work")

    async def test_program_rejects_unawaited_calls_and_mcp_errors(self) -> None:
        class FakeBridge:
            tools = {"project_management.review_pm_epic"}
            _result_value = staticmethod(InteraFloMcpBridge._result_value)

            async def call_program_tool(self, name, arguments):
                return {"isError": True, "content": [{"text": "Execution is already running."}]}

        call = "interaflow.call('project_management.review_pm_epic', {})"
        for code, error in (
            (f"{call}; return 'done';", "calls still pending"),
            (f"return await {call};", "Execution is already running"),
        ):
            with self.subTest(code=code), self.assertRaisesRegex(RuntimeError, error):
                await run_program(FakeBridge(), code, timeout_seconds=5, sandbox="local")

    async def test_epic_review_distinguishes_pm_failure_from_success_receipt(self) -> None:
        class FakeBridge:
            tools = {"project_management.review_pm_epic"}
            _result_value = staticmethod(InteraFloMcpBridge._result_value)

            async def call_program_tool(self, name, arguments):
                if arguments["execution_id"] == "failed":
                    return {"structuredContent": {"result": {
                        "ok": False, "error_code": "validation_failure",
                        "detail": "Execution ID conflict", "request_id": "review-request",
                    }}}
                return {"structuredContent": {"result": {"ok": True, "record": {
                    "id": arguments["execution_id"], "status": "running",
                    "review": {"decision": "changes_requested"},
                }}}}

        result = await run_program(
            FakeBridge(),
            """
            const review = execution_id => interaflow.call('project_management.review_pm_epic', {
                execution_id, decision: 'changes_requested'
            });
            const [saved, failed] = await Promise.allSettled([review('saved'), review('failed')]);
            return { saved: saved.value.record.status, error: failed.reason.message };
            """,
            timeout_seconds=5,
            sandbox="local",
        )
        self.assertEqual(result["result"], {
            "saved": "running", "error": "Execution ID conflict (request_id=review-request)",
        })

    async def test_program_forwards_content_markdown_unchanged(self) -> None:
        captured = {}

        class FakeBridge:
            tools = {"project_management.create_pm_project_principle"}

            @staticmethod
            def _result_value(value):
                return value

            async def call_program_tool(self, name, arguments):
                captured.update(arguments)
                return {"id": "principle-1"}

        markdown = "## Context\n\nA governed principle."
        result = await run_program(
            FakeBridge(),
            f"""
            return await interaflow.call('project_management.create_pm_project_principle', {{
              project_id: 'p1',
              title: 'A principle',
              content_markdown: {markdown!r}
            }});
            """,
            timeout_seconds=10,
            max_calls=5,
            max_concurrency=1,
            sandbox="local",
        )
        self.assertEqual(result["status"], "completed")
        self.assertEqual(captured["content_markdown"], markdown)

    async def test_promise_all_is_dispatched_concurrently(self) -> None:
        active = 0
        peak = 0

        class FakeBridge:
            tools = {f"test.wait_{index}" for index in range(4)}

            @staticmethod
            def _result_value(value):
                return value

            async def call_program_tool(self, name, arguments):
                nonlocal active, peak
                active += 1
                peak = max(peak, active)
                await asyncio.sleep(0.05)
                active -= 1
                return {"name": name}

        started = time.perf_counter()
        result = await run_program(
            FakeBridge(),
            """
            return await Promise.all([
              interaflow.call('test.wait_0'),
              interaflow.call('test.wait_1'),
              interaflow.call('test.wait_2'),
              interaflow.call('test.wait_3'),
            ]);
            """,
            timeout_seconds=10,
            max_calls=10,
            max_concurrency=4,
            sandbox="local",
        )
        elapsed = time.perf_counter() - started
        self.assertEqual(result["status"], "completed")
        self.assertEqual(len(result["result"]), 4)
        self.assertEqual(peak, 4)
        self.assertLess(elapsed, 0.18)


if __name__ == "__main__":
    unittest.main()
