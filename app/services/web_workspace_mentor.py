"""Authorize Mentor against the saved Workspace result before using the shared core."""
from app.marketing_copilot.api_errors import CopilotAPIError
from app.marketing_copilot.mentor import MentorAnswerRejected
from app.models import User
from app.services import web_usage, web_workspace, workspace_results
from app.services import workspace_requests as requests
from app.services.workspace_execution import WorkspaceAccessChanged, parse_scope, require_dialogue_mode, require_scope
from app.web_security import WebFailure


async def mentor_source(db, uid, message_id):
    message = await requests.request_message(db, message_id)
    _, _, access = await requests.lock_thread(db, uid, message.thread_id)
    if message.author_id != uid:
        raise WebFailure(403, "forbidden")
    snapshot = await workspace_results.snapshot_for(db, message)
    if (snapshot is None or snapshot.kind != "RUN" or not snapshot.run_id
            or snapshot.state not in {"completed", "completed_with_limitations"}
            or message.generation_context is None):
        raise WebFailure(409, "mentor_not_applicable")
    # Use the same hash/format checks as the saved result before any model can see the case.
    author = web_workspace.author_view(await db.get(User, message.author_id), uid)
    try:
        workspace_results.project_snapshot(snapshot, message, author)
    except WebFailure:
        raise WebFailure(503, "temporarily_unavailable") from None
    scope = parse_scope(message.generation_context["scope"])
    can_ask = not db.info.get("recovery_read") and access.role in {"owner", "editor"}
    if can_ask:
        try:
            await require_scope(db, uid, scope, lock=False)
            require_dialogue_mode(message)
            await web_usage.require_paid_dispatch(db, scope.org_id, uid)
        except (WorkspaceAccessChanged, web_usage.UsageDenied):
            can_ask = False
    return scope, snapshot.run_id, snapshot.assistant_id, can_ask


async def project_mentor(db, uid, message_id, api, operation, *, question=None, request_key=None, limit=50):
    scope, run_id, reply_id, _ = await mentor_source(db, uid, message_id)
    await db.commit()
    try:
        if operation == "saved":
            body = {"explanation": await api.mentor.get(scope, run_id)}
        elif operation == "explain":
            body = {"explanation": await api.mentor.explain(scope, run_id)}
        elif operation == "history":
            body = {"history": await api.mentor.history(scope, run_id, limit=limit)}
        elif operation == "receipt":
            body = {"request_key": request_key, "answer": await api.mentor.question_by_key(scope, run_id, request_key)}
        elif operation == "question":
            body = {"request_key": question.request_key, "answer": await api.mentor.question(scope, run_id, question)}
        else:
            raise ValueError("Invalid Mentor operation")
    except WorkspaceAccessChanged:
        raise WebFailure(403, "forbidden") from None
    except web_usage.UsageDenied as exc:
        raise WebFailure(exc.status, exc.code, quota=exc.quota) from None
    except MentorAnswerRejected:
        await mentor_source(db, uid, message_id)
        raise WebFailure(500, "mentor_answer_rejected") from None
    except CopilotAPIError as exc:
        # Distinguish an absent explanation only after a fresh project authorization.
        if operation == "saved" and exc.code == "not_found":
            await mentor_source(db, uid, message_id)
            raise WebFailure(404, "mentor_explanation_missing") from None
        if exc.code == "execution_invalid":
            raise WebFailure(409, "mentor_not_applicable") from None
        if exc.code not in {"forbidden", "not_found", "request_conflict", "quota_exceeded"}:
            raise WebFailure(503, "temporarily_unavailable") from None
        raise WebFailure(exc.status, exc.code) from None
    _, _, _, can_ask = await mentor_source(db, uid, message_id)
    await db.commit()
    if operation not in {"question", "receipt"}:
        body["can_ask"] = can_ask
    return {"schema_version": "web_api.v2", "message_id": reply_id, **body}
