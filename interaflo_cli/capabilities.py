"""Machine-readable capability metadata for the Intera agent surface."""

from __future__ import annotations

from typing import Any, Iterable


# These recipes are deliberately kept in the client contract. They describe
# ordering and invariants; the server remains the authority for permissions,
# validation, governance, and persistence. Keeping them here gives a program
# runner enough context to orchestrate without exposing every MCP tool up
# front or making the model infer lifecycle rules from function names.
WORKFLOW_RECIPES: tuple[dict[str, Any], ...] = (
    {
        "id": "workspace_access",
        "label": "Resolve workspace access",
        "domain": "users",
        "purpose": "Discover the workspaces and profile access available to the authenticated agent.",
        "steps": ["users.list_accessible_company_profiles", "os_domain.get_external_agent_context"],
        "invariants": ["Use only profiles returned for the authenticated caller.", "Never widen scope by guessing a profile or workspace ID."],
    },
    {
        "id": "bootstrap_context",
        "label": "Bootstrap an external agent",
        "domain": "platform",
        "purpose": "Load identity, profile scope, permissions, workspaces, skills, and operating rules.",
        "steps": ["os_domain.get_external_agent_context", "os_domain.list_platform_skills_tool"],
        "invariants": ["Never widen profile scope after a permission error.", "Repeat after reconnect or authorization-context changes."],
    },
    {
        "id": "project_goal_create_one_to_one",
        "label": "Create one project goal",
        "domain": "project_management",
        "purpose": "Create one Markdown-backed goal with exactly one governed execution.",
        "steps": ["project_management.get_pm_project", "project_management.get_pm_project_readiness", "project_management.create_pm_project_goal", "project_management.submit_pm_project_goal_for_review", "project_management.get_pm_project_goal"],
        "invariants": ["One goal maps to one execution.", "Never reuse one execution for a batch of goals.", "Record executor confidence after saving content and submit the execution to waiting_review.", "Read the returned goal and execution checkpoint before continuing."],
    },
    {
        "id": "project_goal_review",
        "label": "Review a project goal",
        "domain": "project_management",
        "purpose": "Review the goal content against its approved SOP and persist a linked verdict.",
        "steps": ["project_management.get_pm_project_goal_review_context", "project_management.review_pm_project_goal", "project_management.get_pm_project_goal"],
        "invariants": ["Review the linked execution, SOP version, content, outputs, outcomes, measurements, and evidence.", "Accept waiting_review executions.", "Separate execution review from goal approval and project readiness.", "Persist rationale, confidence, evaluator, evidence references, and timestamp."],
    },
    {
        "id": "project_outcome_create_one_to_one",
        "label": "Create one project outcome",
        "domain": "project_management",
        "purpose": "Create one content-backed project outcome with exactly one governed execution.",
        "steps": ["project_management.create_pm_project_outcome", "project_management.submit_pm_project_outcome_for_review", "project_management.get_pm_project_outcome"],
        "invariants": ["Create the written outcome content first and pass content_page_id; empty content is rejected.", "The create capability starts its own governed execution when no execution header is supplied.", "Do not call begin_governed_business_work first for this capability.", "One outcome maps to one execution.", "success_measure is only a compatibility field.", "Record executor confidence after saving content and submit the execution to waiting_review."],
    },
    {
        "id": "project_outcome_review",
        "label": "Review a project outcome",
        "domain": "project_management",
        "purpose": "Review written project outcome content against its approved SOP and persist a linked verdict.",
        "steps": ["project_management.list_pm_project_outcomes", "project_management.get_pm_project_outcome_content", "project_management.get_pm_project_outcome_review_context", "project_management.review_pm_project_outcome", "project_management.save_pm_project_outcome_review_comment", "project_management.save_pm_project_outcome_review_comments", "project_management.get_pm_project_outcome"],
        "invariants": ["List outcomes first to obtain each outcome ID, content ID, and matching execution ID.", "Review the linked execution, SOP version, content, project context, and evidence.", "Do not require a separate success-measure field; outcome content is canonical.", "Accept waiting_review executions.", "Persist effective, needs_improvement, ineffective, or inconclusive verdicts.", "When correcting multiple outcomes, use save_pm_project_outcome_review_comments with one matching execution per outcome.", "When correcting one outcome, use save_pm_project_outcome_review_comment; do not only report the comment.", "An effective verdict approves the outcome and succeeds its execution.", "Persist rationale, confidence, evaluator, and timestamp."],
    },
    {
        "id": "project_principle_create_one_to_one",
        "label": "Create one project principle or constraint",
        "domain": "project_management",
        "purpose": "Create one content-backed principle or constraint with exactly one governed execution.",
        "steps": ["project_management.create_pm_project_principle", "project_management.submit_pm_project_principle_for_review", "project_management.get_pm_project_principle"],
        "invariants": ["Prefer content_markdown so the PM mutation creates the canonical structured content and record atomically; content_page_id is supported for an existing page.", "Empty content is rejected.", "One principle or constraint maps to one execution.", "Record executor confidence after saving content and submit the execution to waiting_review.", "Never reuse one execution for multiple principles or constraints."],
    },
    {
        "id": "project_principle_review",
        "label": "Review a project principle or constraint",
        "domain": "project_management",
        "purpose": "Review written principle or constraint content against its approved SOP and persist a linked verdict.",
        "steps": ["project_management.list_pm_project_principles", "project_management.get_pm_project_principle_content", "project_management.get_pm_project_principle_review_context", "project_management.review_pm_project_principle", "project_management.save_pm_project_principle_review_comment", "project_management.get_pm_project_principle"],
        "invariants": ["List principles first to obtain each principle ID, content ID, and matching execution ID.", "Review the linked execution, SOP version, content, project context, and evidence.", "Accept waiting_review executions.", "Persist effective, needs_improvement, ineffective, or inconclusive verdicts.", "When corrections are needed, call save_pm_project_principle_review_comment; do not only report the comment.", "An effective verdict approves the principle or constraint and succeeds its execution."],
    },
    {
        "id": "project_requirement_review",
        "label": "Submit and review a project requirement",
        "domain": "project_management",
        "purpose": "Find a requirement, submit its governed execution, and review it against the Project Requirement Creation Standard.",
        "steps": ["project_management.list_pm_project_requirements", "project_management.get_pm_project_requirement", "project_management.get_pm_project_requirement_content", "project_management.submit_pm_project_requirement_for_review", "project_management.get_pm_project_requirement_review_context", "project_management.review_pm_project_requirement", "project_management.save_pm_project_requirement_review_comment"],
        "invariants": [
            "Submit a running execution with the author's confidence before review.",
            "Use the returned requirement ID and matching execution ID.",
            "Review the written content, approved SOP version, outputs, and rubric before recording a verdict.",
            "Effective approves the requirement. Ineffective rejects it. Needs improvement reopens the same execution for revisions and resubmission.",
        ],
    },
    {
        "id": "epic_scope_review",
        "label": "Create and review an Epic",
        "domain": "project_management",
        "purpose": "Approve a proposed Epic scope against the Epic Creation Standard before adding stories.",
        "steps": [
            "project_management.create_pm_epic",
            "project_management.update_pm_epic",
            "project_management.submit_pm_epic_for_review",
            "project_management.get_pm_epic_review_context",
            "project_management.review_pm_epic",
            "project_management.create_pm_work_item",
        ],
        "invariants": [
            "Add the canonical Epic document and at least one approved goal or outcome from the same project before submitting.",
            "Use supporting_goal_ids and supporting_outcome_ids for additional alignment. Select every relevant approved principle, constraint, and requirement.",
            "Use the Epic's linked execution for review and include reviewer rationale.",
            "Request changes to reopen the same execution. Create stories only after approval.",
        ],
    },
    {
        "id": "project_goal_lifecycle",
        "label": "Move a project goal through delivery",
        "domain": "project_management",
        "purpose": "Transition an approved goal while preserving reversible workflow history.",
        "steps": ["project_management.get_pm_project_goal", "project_management.transition_pm_goal", "project_management.get_pm_project_goal"],
        "invariants": ["Draft requires approved governed execution before leaving Draft.", "Later states can move backward when the workflow permits it.", "Return a user-readable validation reason on blocked transitions."],
    },
    {
        "id": "project_task_completion",
        "label": "Review and complete a project task",
        "domain": "project_management",
        "purpose": "Verify separate task evidence, complete software delivery through an independent QA gate, and close the linked execution.",
        "steps": [
            "project_management.list_pm_task_evidence",
            "project_management.review_pm_task_evidence",
            "project_management.complete_pm_task",
            "project_management.get_pm_work_item",
        ],
        "invariants": [
            "Never overwrite the task Page with completion notes; evidence is a separate record.",
            "The implementer cannot approve their own evidence or complete their own task.",
            "Software work requires an approved PR, passing checks, and merged state.",
            "Completion moves the task to Done and closes the linked execution as succeeded in one governed operation.",
            "If a gate fails, keep the task in review and return the exact missing evidence instead of creating a duplicate execution.",
        ],
    },
    {
        "id": "sop_import_and_execute",
        "label": "Import and use a workspace SOP",
        "domain": "business_brain",
        "purpose": "Find an applicable SOP, import it as a draft when needed, and execute work in its governed context.",
        "steps": ["os_domain.list_sop_domains_tool", "os_domain.list_sop_marketplace", "os_domain.import_sop_from_marketplace", "os_domain.begin_governed_business_work", "os_domain.start_business_execution"],
        "invariants": ["Use canonical domain IDs.", "Do not invent a missing SOP; tell the user which marketplace SOP is required.", "Reuse the execution on retry or reconnect."],
    },
    {
        "id": "execution_recovery",
        "label": "Recover an interrupted execution",
        "domain": "governance",
        "purpose": "Recover durable state instead of duplicating work after a timeout or lost response.",
        "steps": ["os_domain.get_business_execution_trace", "os_domain.list_business_execution_reconciliation_candidates", "os_domain.reconcile_business_execution", "os_domain.finish_business_execution"],
        "invariants": ["Treat the durable execution trace as the checkpoint.", "Do not create a replacement execution until reconciliation proves the original is unusable.", "Keep old executions for audit history."],
    },
    {
        "id": "knowledge_graph_projection",
        "label": "Build knowledge graph context",
        "domain": "knowledge_graph",
        "purpose": "Read approved graph context and reconcile durable records without making the graph a noisy mirror of every draft.",
        "steps": ["os_domain.retrieve_business_context", "os_domain.get_business_graph_context", "os_domain.propose_business_graph_relation", "os_domain.reconcile_business_knowledge_graph"],
        "invariants": ["Only approved durable records and supported relationships become trusted graph nodes.", "Normal project reads may synchronize eligible project nodes automatically.", "The agent should project when a durable decision, approved resource, or meaningful relationship is created or confirmed."],
    },
    {
        "id": "creative_research",
        "label": "Run creative research",
        "domain": "creative_os",
        "purpose": "Capture source-backed research findings with resumable job state.",
        "steps": ["creative_os.list_creative_research_jobs", "creative_os.claim_creative_research_job", "creative_os.ingest_creative_research_source", "creative_os.record_creative_research_finding", "creative_os.complete_creative_research_job"],
        "invariants": ["Every completed finding has evidence references.", "Course content is methodology, not market evidence.", "Use failed status when work must resume later."],
    },
    {
        "id": "creative_production",
        "label": "Run creative production",
        "domain": "creative_os",
        "purpose": "Move one approved concept through brief, assignment, production, delivery, and review.",
        "steps": ["creative_os.materialize_concept", "creative_os.create_production_brief", "creative_os.assign_production_request", "creative_os.start_production", "creative_os.submit_deliverable", "creative_os.approve_deliverable"],
        "invariants": ["One concept and one production request remain the durable subjects.", "Human approval precedes assignment and publishing.", "Use the returned execution_link instead of constructing UI URLs."],
    },
    {
        "id": "page_content_edit",
        "label": "Edit page-backed content",
        "domain": "business_brain",
        "purpose": "Read and update canonical page content while preserving revisions and links to the owning record.",
        "steps": ["os_domain.get_business_page", "os_domain.get_business_page_markdown", "os_domain.replace_business_page_markdown", "os_domain.get_business_page_markdown"],
        "invariants": ["The page is storage for content; user-facing language should say content or document content.", "Read back after mutation.", "Never discard existing content on view-only operations."],
    },
)


_WORKFLOW_MARKERS = ("workflow",)
_READ_PREFIXES = ("get_", "list_", "search_", "find_", "preview_", "check_", "validate_")
_MUTATION_MARKERS = (
    "create_", "update_", "delete_", "assign_", "toggle_", "add_", "remove_", "set_", "import_",
    "approve_", "reject_", "trigger_", "bulk_", "auto_", "resend_", "complete_", "cancel_",
    "open_", "close_", "hold_", "retrieve_", "request_", "release_", "fulfill_", "ship_",
    "dispatch_", "receive_", "issue_", "reserve_", "mark_", "end_", "process_", "adjust_",
    "transfer_",
)


def _operation_kind(tool_name: str, *, hidden: bool) -> tuple[str, str]:
    """Return a stable kind and risk tier without exposing tool arguments."""
    if hidden:
        return "direct_mutation", "restricted"
    if tool_name.startswith(_READ_PREFIXES):
        return "read", "read_only"
    if any(marker in tool_name for marker in _WORKFLOW_MARKERS):
        return "workflow", "write_with_confirmation"
    if tool_name.startswith(_MUTATION_MARKERS):
        return "mutation", "write"
    # Never infer that an unknown operation is safe. A newly-added remote
    # tool may mutate data even if its name does not match our conventions.
    return "unknown", "restricted"


def _annotation_value(tool: Any, name: str) -> Any:
    annotations = getattr(tool, "annotations", None)
    if annotations is None:
        return None
    if isinstance(annotations, dict):
        return annotations.get(name) or annotations.get(name[0].lower() + name[1:])
    return getattr(annotations, name, None) or getattr(annotations, name[0].lower() + name[1:], None)


def build_capability_registry(
    tools: Iterable[Any],
    *,
    hidden_tools: dict[str, set[str]],
    environment: str,
) -> list[dict[str, Any]]:
    """Build a non-secret registry from the runtime MCP tool inventory."""
    registry: list[dict[str, Any]] = []
    for tool in tools:
        qualified_name = str(getattr(tool, "name", ""))
        service, _, name = qualified_name.partition(".")
        hidden = name in hidden_tools.get(service, set())
        operation_kind, risk_tier = _operation_kind(name, hidden=hidden)
        if not hidden and _annotation_value(tool, "readOnlyHint") is True:
            operation_kind, risk_tier = "read", "read_only"
        if _annotation_value(tool, "destructiveHint") is True:
            operation_kind, risk_tier = "mutation", "write"
        # Business OS exposes governed CRUD writes to Codex. Mutations remain
        # confirmation-sensitive in the metadata; destructive delete tools are
        # never registered or exposed by the Business OS bridge.
        agent_safe = not hidden and operation_kind in {"read", "workflow", "mutation"}
        input_schema = getattr(tool, "inputSchema", None) or getattr(tool, "input_schema", None)
        output_schema = getattr(tool, "outputSchema", None) or getattr(tool, "output_schema", None)
        description = str(getattr(tool, "description", "") or "").strip()
        registry.append(
            {
                "name": qualified_name,
                "service": service,
                "operation": name,
                "environment": environment,
                "exposure": "agent_safe" if agent_safe else "full_only",
                "operation_kind": operation_kind,
                "risk_tier": risk_tier,
                # A workflow is the only safe write surface.  Direct
                # mutations remain restricted, but the registry must still
                # describe them as confirmation-sensitive so diagnostics and
                # downstream planners do not mistake them for harmless reads.
                "requires_confirmation": operation_kind in {"workflow", "mutation", "direct_mutation", "unknown"},
                "governed": operation_kind == "workflow",
                "description": description,
                "input_schema": input_schema if isinstance(input_schema, dict) else {},
                "output_schema": output_schema if isinstance(output_schema, dict) else {},
            }
        )
    return sorted(registry, key=lambda item: item["name"])


def discover_workflow_recipes(query: str = "", *, domain: str = "") -> list[dict[str, Any]]:
    """Return matching orchestration recipes without exposing secrets."""
    terms = [part for part in str(query or "").casefold().replace(".", " ").split() if part]
    normalized_domain = str(domain or "").casefold().strip()
    matches: list[dict[str, Any]] = []
    for recipe in WORKFLOW_RECIPES:
        if normalized_domain and normalized_domain not in str(recipe["domain"]).casefold():
            continue
        haystack = " ".join(
            [str(recipe["id"]), str(recipe["label"]), str(recipe["domain"]), str(recipe["purpose"])]
            + [str(step) for step in recipe["steps"]]
            + [str(rule) for rule in recipe["invariants"]]
        ).casefold()
        if not terms or all(term in haystack for term in terms):
            matches.append(dict(recipe))
    return matches


def is_agent_safe_tool(tool_name: str, *, hidden_tools: dict[str, set[str]], tool: Any | None = None) -> bool:
    """Fail closed for runtime tools that are not reads or governed workflows."""
    service, _, operation = str(tool_name or "").partition(".")
    if operation in hidden_tools.get(service, set()):
        return False
    if tool is not None:
        if _annotation_value(tool, "destructiveHint") is True:
            return False
        if _annotation_value(tool, "readOnlyHint") is True:
            return True
    operation_kind, _ = _operation_kind(operation, hidden=False)
    return operation_kind in {"read", "workflow"}
