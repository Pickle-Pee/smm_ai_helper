"""Exact import permissions for the saved-project contour.

These adapters can share typed errors/contracts or read accepted sources. They do
not grant graph execution capabilities to Telegram, legacy routes or workers.
"""
import ast

PROJECT_COPILOT_IMPORTS = {
    "app/services/native_operation_markers.py": {"app.marketing_copilot.api_errors.ProviderUnavailable"},
    # Investigated resultless receipts require the original identity and
    # fingerprint functions. No dispatcher or provider adapter is allowed.
    "app/services/operation_resolution.py": {
        "app.marketing_copilot.execution_store.ExecutionStore", "app.marketing_copilot.execution_store.fingerprint",
        "app.marketing_copilot.execution_store.WORKSPACE_RECEIPT", "app.marketing_copilot.service.identity"},
    "app/web_workspace_dto.py": {
        "app.marketing_copilot.api_contracts.BusinessContext", "app.marketing_copilot.api_contracts.Confirmation",
        "app.marketing_copilot.api_contracts.MarketSource", "app.marketing_copilot.api_contracts.StrictDTO",
        "app.marketing_copilot.api_contracts.Url", "app.marketing_copilot.api_contracts.RunResponse",
        "app.marketing_copilot.mentor_contracts.MentorAnswer", "app.marketing_copilot.mentor_contracts.MentorExplanation",
        "app.marketing_copilot.mentor_contracts.MentorHistory", "app.marketing_copilot.mentor_contracts.MentorQuestion",
    },
    "app/services/web_workspace_mentor.py": {
        "app.marketing_copilot.api_errors.CopilotAPIError", "app.marketing_copilot.mentor.MentorAnswerRejected"},
    "app/services/workspace_requests.py": {
        "app.marketing_copilot.api_contracts.BusinessContext", "app.marketing_copilot.api_contracts.ExecuteRequest",
        "app.marketing_copilot.api_errors.CopilotAPIError"},
    # Only the durable Workspace lane composes the existing application service.
    # No public HTTP ingress or graph executor in the worker entrypoint.
    "app/services/workspace_queue.py": {
        "app.marketing_copilot.api_errors.CopilotAPIError",
        "app.marketing_copilot.execution_store.ExecutionStore",
        "app.marketing_copilot.execution_store.WORKSPACE_RECEIPT",
        "app.marketing_copilot.production.build_production_copilot_api"},
    "app/services/workspace_results.py": {
        "app.marketing_copilot.api_contracts.RunResponse", "app.marketing_copilot.execution_store.RESPONSE",
        "app.marketing_copilot.execution_store.WORKSPACE_RECEIPT", "app.marketing_copilot.execution_store.ExecutionStore",
        "app.marketing_copilot.service.identity"},
    "app/routers/projects.py": {
        "app.marketing_copilot.api_contracts.ErrorResponse", "app.marketing_copilot.api_contracts.StrictDTO"},
    # HTTP translation of invalid fingerprints and unavailable marker keys only.
    "app/routers/images.py": {"app.marketing_copilot.api_errors.CopilotAPIError"},
    "app/routers/chat_router.py": {"app.marketing_copilot.api_errors.CopilotAPIError"},
    "app/services/web_telegram_archive.py": {
        "app.marketing_copilot.api_errors.CopilotAPIError",
        "app.marketing_copilot.api_contracts.DirectResponse",
        "app.marketing_copilot.api_contracts.Findings",
        "app.marketing_copilot.api_contracts.ModuleResponse",
        "app.marketing_copilot.api_contracts.Post",
        "app.marketing_copilot.execution_store.RESPONSE",
        "app.marketing_copilot.mentor.COMPANION_TYPE",
        "app.marketing_copilot.mentor.CaseMentorService",
        "app.marketing_copilot.mentor_contracts.MentorAnswer",
    },
    "app/services/chat_memory_service.py": {"app.marketing_copilot.api_errors.CopilotAPIError"},
    "app/services/chat_execution_service.py": {
        "app.marketing_copilot.api_contracts.StrictDTO", "app.marketing_copilot.api_errors.CopilotAPIError",
        "app.marketing_copilot.api_errors.ProviderUnavailable", "app.marketing_copilot.provider_adapters.expected_provider_failure",
        "app.marketing_copilot.execution_store.ExecutionStore"},
    "app/services/project_context_service.py": {
        "app.marketing_copilot.mentor.MentorAnswerRejected",
        "app.marketing_copilot.api_contracts.StrictDTO", "app.marketing_copilot.api_errors.CopilotAPIError",
        "app.marketing_copilot.api_errors.ProviderUnavailable", "app.marketing_copilot.mentor_contracts.MentorAnswer",
        "app.marketing_copilot.mentor_contracts.MentorQuestion", "app.marketing_copilot.provider_adapters.application_model_call",
        "app.marketing_copilot.provider_adapters.expected_provider_failure",
        "app.marketing_copilot.execution_store.ExecutionStore"},
    "app/services/project_history_service.py": {
        "app.marketing_copilot.api_errors.CopilotAPIError", "app.marketing_copilot.api_errors.ProviderUnavailable",
        "app.marketing_copilot.execution_store.RESPONSE", "app.marketing_copilot.execution_store.RETENTION",
        "app.marketing_copilot.execution_store.WORKFLOW_TYPE", "app.marketing_copilot.mentor.COMPANION_TYPE",
        "app.marketing_copilot.mentor.CaseMentorService", "app.marketing_copilot.mentor.context_packet",
        "app.marketing_copilot.mentor.explanation"},
}


def boundary_imports(source, boundary):
    imports = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom) and boundary in (node.module or ""):
            imports.update(f"{node.module}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.Import):
            imports.update(alias.name for alias in node.names if boundary in alias.name)
    return imports


def assert_project_copilot_imports(root, path):
    relative = path.relative_to(root).as_posix()
    source = path.read_text(encoding="utf-8")
    assert boundary_imports(source, "marketing_copilot") == PROJECT_COPILOT_IMPORTS[relative], path
    if relative == "app/services/workspace_results.py":
        assert boundary_imports(source, "orchestration_runtime") == {"app.orchestration_runtime.contracts.WORKFLOW_TYPE"}
    else:
        assert "orchestration_runtime" not in source or relative == "app/services/project_history_service.py", path
