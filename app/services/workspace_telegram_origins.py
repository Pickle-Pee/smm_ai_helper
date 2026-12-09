"""Attach an authorized native Telegram transcript to a shared Workspace thread by reference."""

from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from sqlalchemy import func, select

from app.config import settings
from app.models import Message, ProjectBrand, User, WorkspaceThread
from app.services import web_shared_history, web_telegram_archive, web_workspace
from app.services import workspace_telegram_delegation as delegation
from app.services.identity_service import IdentityService
from app.services.workspace_execution import WorkspaceAccessChanged, brand_fields
from app.web_security import WebFailure
from app.web_shared_history_dto import TelegramOrigin, TelegramOriginAuthor, TelegramOriginEligibility
from app.web_shared_history_dto import TelegramOriginMessage, TelegramOriginPage
from app.web_shared_history_model import WorkspaceTelegramOrigin, WorkspaceTelegramShare
from app.web_workspace_dto import ThreadCreate


def enabled() -> bool:
    return settings.workspace_telegram_origin_enabled()


async def attachment_candidate(db, principal, project_id, source_public_id: str):
    if not enabled():
        raise WebFailure(403, "feature_disabled")
    await web_shared_history.lock_personal_project(db, principal.user_id, project_id)
    web_scope = await web_shared_history.web_scope(db, principal)
    if web_scope is None:
        raise WebFailure(409, "telegram_identity_required")
    brand = await db.scalar(select(ProjectBrand).where(ProjectBrand.project_id == project_id).with_for_update(read=True))
    fields = brand_fields(brand) if brand is not None else {}
    if not any(fields.get(name) for name in ("product_description", "product")):
        raise WebFailure(409, "stale_project")
    actor = await web_telegram_archive.linked_actor(db, principal)
    source = await web_telegram_archive.authorized_conversation(db, actor, source_public_id, allow_legacy=False)
    author = await IdentityService.resolve_telegram_user_id(db, actor)
    accepted = await db.scalar(select(func.max(Message.id)).where(
        Message.user_id == source.user_id, Message.role == "assistant",
    ))
    if author is None or accepted is None:
        raise WebFailure(404, "not_found")
    # Per source, project and live link. Replaying a previous attachment cannot
    # restore write preference or expand the frozen source prefix.
    key = uuid5(NAMESPACE_URL, f"brenvio:telegram-origin:{project_id}:{web_scope.proof_key}:{source_public_id}")
    return key, source, author, accepted


async def preview(db, principal, project_id, source_public_id) -> TelegramOriginEligibility:
    key, _, _, _ = await attachment_candidate(db, principal, project_id, source_public_id)
    existing = await db.scalar(select(WorkspaceThread.id).join(
        WorkspaceTelegramOrigin, WorkspaceTelegramOrigin.thread_id == WorkspaceThread.id,
    ).where(WorkspaceThread.project_id == project_id, WorkspaceThread.created_by == principal.user_id,
            WorkspaceThread.request_key == key, WorkspaceThread.deleted_at.is_(None)))
    return TelegramOriginEligibility(thread_id=existing)


async def attach(db, principal, project_id, source_public_id) -> TelegramOrigin:
    key, source, author, accepted = await attachment_candidate(db, principal, project_id, source_public_id)
    thread, created = await web_workspace.create_thread(
        db, principal.user_id, project_id, ThreadCreate(kind="copilot", title="Диалог Telegram"), key,
    )
    if created:
        await web_shared_history.set_share(db, principal, thread.id)
        await delegation.set_write_grant(db, principal, thread.id, True)
        share = await db.get(WorkspaceTelegramShare, thread.id)
        db.add(WorkspaceTelegramOrigin(id=uuid4(), thread_id=thread.id, source_conversation_id=source.user_id,
                                       source_public_id=source_public_id, source_author_id=author,
                                       write_grant_version=share.write_grant_version, accepted_through_id=accepted))
    elif not await db.scalar(select(WorkspaceTelegramOrigin.id).where(WorkspaceTelegramOrigin.thread_id == thread.id)):
        raise WebFailure(404, "not_found")
    return TelegramOrigin(id=thread.id)


async def bind_current(db, grant):
    if not enabled():
        return None
    query = (select(WorkspaceTelegramOrigin)
             .join(Message, Message.id == WorkspaceTelegramOrigin.accepted_through_id)
             .where(WorkspaceTelegramOrigin.thread_id == grant.thread_id,
                    WorkspaceTelegramOrigin.write_grant_version == grant.grant_version,
                    WorkspaceTelegramOrigin.source_author_id == grant.author_id,
                    Message.user_id == WorkspaceTelegramOrigin.source_conversation_id, Message.role == "assistant")
             .with_for_update(read=True, of=(WorkspaceTelegramOrigin, Message)))
    return await db.scalar(query)


async def read_web(db, principal, thread_id, limit, before):
    if not enabled():
        raise WebFailure(403, "feature_disabled")
    await web_shared_history.owned_thread(db, principal, thread_id)
    scope = await web_shared_history.web_scope(db, principal)
    if scope is None:
        raise WebFailure(404, "not_found")
    actor = await web_telegram_archive.linked_actor(db, principal)
    try:
        return await read_bot(db, actor, thread_id, limit, before)
    except WorkspaceAccessChanged:
        raise WebFailure(404, "not_found") from None


async def read_bot(db, actor, thread_id, limit, before):
    grant = await delegation.resolve(db, actor, thread_id)
    if not isinstance(grant, delegation.TelegramOriginGrant):
        raise WorkspaceAccessChanged()
    source = await db.get(WorkspaceTelegramOrigin, grant.origin_binding_id)
    author = await db.get(User, source.source_author_id)
    query = select(Message).where(Message.user_id == source.source_conversation_id,
                                  Message.id <= source.accepted_through_id, Message.role.in_(("user", "assistant")))
    if before is not None:
        query = query.where(Message.id < before)
    rows = (await db.scalars(query.order_by(Message.id.desc()).limit(limit + 1))).all()
    page = rows[:limit]
    return TelegramOriginPage(
        thread_id=thread_id, source_public_id=source.source_public_id,
        source_author=TelegramOriginAuthor(id=author.id, display_name=author.first_name or author.username),
        items=[TelegramOriginMessage(id=row.id, role=row.role, text=row.text[:4000]) for row in reversed(page)],
        previous_before_id=page[-1].id if len(rows) > limit else None,
    )


async def dialogue_prefix(db, grant):
    """Provide bounded native exchanges without copying old Messages into Workspace."""
    from app.services.workspace_dialogue import MAX_TURNS, _excerpt

    if not isinstance(grant, delegation.TelegramOriginGrant):
        return []
    origin = await db.get(WorkspaceTelegramOrigin, grant.origin_binding_id)
    rows = (await db.scalars(select(Message).where(
        Message.user_id == origin.source_conversation_id, Message.id <= origin.accepted_through_id,
        Message.role.in_(("user", "assistant")),
    ).order_by(Message.id.desc()).limit(MAX_TURNS * 4))).all()
    pairs = []
    question = None
    for message in reversed(rows):
        if message.role == "user":
            question = message
        elif question is not None:
            pairs.append({"request_id": str(question.id), "snapshot_id": str(message.id), "kind": "CHAT_REPLY",
                          "user": _excerpt(question.text, 600), "assistant": _excerpt(message.text, 1400),
                          "linked_history": True})
            question = None
    return pairs[-MAX_TURNS:]
