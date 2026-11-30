"""Cross-channel archive projections, fenced by the live account link."""
from app.marketing_copilot.api_errors import CopilotAPIError
from app.config import settings
from app.services import account_linking, email_attachment, telegram_attachment
from app.services.project_history_service import ProjectHistoryService, parse_public_id
from app.web_security import WebFailure
from app.web_telegram_archive_dto import ArchiveConversation, ArchiveItem, ArchiveMessage, ArchivePage


async def linked_actor(db, principal):
    if principal.session.proof_method != "email":
        raise WebFailure(409, "telegram_identity_required")
    first_actor = await telegram_attachment.archive_actor(db, principal.user_id)
    if first_actor is not None:
        return first_actor
    if settings.WEB_EMAIL_ATTACHMENT_ENABLED and await email_attachment.attached_email(db, principal.user_id):
        actor = await email_attachment.telegram_actor(db, principal.user_id)
        if actor is not None:
            return actor
    source = await account_linking.linked_telegram_source(db, principal.user_id)
    if source is None:
        raise WebFailure(409, "telegram_identity_required")
    return source[1]


async def page(db, principal, **filters):
    actor = await linked_actor(db, principal)
    result = await ProjectHistoryService.recent_in_session(db, actor, **filters)
    items = [
        ArchiveItem(**{name: item[name] for name in ArchiveItem.model_fields})
        for item in result["items"]
    ]
    return ArchivePage(items=items, next_offset=result["next_offset"])


async def conversation(db, principal, public_id):
    actor = await linked_actor(db, principal)
    history = ProjectHistoryService(None)
    try:
        kind, _ = parse_public_id(public_id)
        if kind not in {"legacy", "conversation"}:
            raise WebFailure(404, "not_found")
        _, source = await history.authorize(db, actor, public_id, lock=True)
    except CopilotAPIError as exc:
        raise WebFailure(exc.status, exc.code) from None
    rows = await history.conversation_messages(db, source, limit=51)
    messages = [
        ArchiveMessage(role=row.role, text=row.text[:4000])
        for row in reversed(rows[:50]) if row.role in {"user", "assistant"}
    ]
    return ArchiveConversation(messages=messages, older_messages_omitted=len(rows) > 50)
