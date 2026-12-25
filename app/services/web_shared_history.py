"""Private Telegram reads of explicitly shared Web Workspace threads."""

from sqlalchemy import case, exists, literal, select, union_all
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DBAPIError

from app.config import settings
from app.copilot_topics import finding_heading, finding_status, human
from app.models import Membership, Organization, Project, User, WorkspaceMessage, WorkspaceResultSnapshot, WorkspaceThread
from app.services import organizations, telegram_brand_selection, web_telegram_archive, workspace_results
from app.web_security import WebFailure
from app.web_shared_history_dto import SharedMessage, SharedMessagePage, SharedThread, SharedThreadPage, TelegramShareState
from app.web_shared_history_model import WorkspaceTelegramOrigin, WorkspaceTelegramShare
from app.web_workspace_dto import WebChatReply


def enabled():
    return settings.workspace_telegram_sharing_enabled()


def personal_projects(owner_id):
    return (organizations.active_query(owner_id)
            .join(Project, Project.org_id == Organization.id)
            .where(Organization.kind == "personal", Organization.personal_user_id == owner_id,
                   Membership.role == "owner", Project.status == "active")
            .with_only_columns(Project.id))


def owner_threads(owner_id):
    return select(WorkspaceThread).where(
        WorkspaceThread.created_by == owner_id, WorkspaceThread.project_id.in_(personal_projects(owner_id)),
        WorkspaceThread.deleted_at.is_(None),
    )


async def web_scope(db, principal):
    # The browser already holds its session. Acquire the owner lock before the
    # grant or fail promptly when unlink holds it and is revoking other sessions.
    owner = select(User.id).where(User.id == principal.user_id).with_for_update(
        read=True, key_share=True, nowait=True,
    )
    try:
        await db.execute(owner)
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) == "55P03":
            raise WebFailure(409, "request_conflict") from None
        raise
    try:
        actor = await web_telegram_archive.linked_actor(db, principal)
    except WebFailure as exc:
        if exc.code != "telegram_identity_required":
            raise
        return None
    scope = await telegram_brand_selection.access(db, actor)
    return scope if scope is not None and scope.owner_id == principal.user_id else None


async def lock_personal_project(db, owner_id, project_id):
    permitted = personal_projects(owner_id).where(Project.id == project_id).with_for_update(
        of=(Organization, Membership, Project), read=True,
    )
    if await db.scalar(permitted) is None:
        raise WebFailure(404, "not_found")


async def owned_thread(db, principal, thread_id, *, write=False):
    if principal.session.proof_method != "email":
        raise WebFailure(403, "forbidden")
    query = owner_threads(principal.user_id).where(WorkspaceThread.id == thread_id)
    project_id = await db.scalar(query.with_only_columns(WorkspaceThread.project_id))
    if project_id is None:
        raise WebFailure(404, "not_found")
    await lock_personal_project(db, principal.user_id, project_id)
    thread = await db.scalar(query.with_for_update(of=WorkspaceThread, read=not write)
                             .execution_options(populate_existing=True))
    if thread is None:
        raise WebFailure(404, "not_found")


async def get_share(db, principal, thread_id):
    await owned_thread(db, principal, thread_id)
    scope = await web_scope(db, principal)
    row = await db.get(WorkspaceTelegramShare, thread_id)
    return TelegramShareState(active=(scope is not None and row is not None and row.owner_id == scope.owner_id
                                      and row.proof_key == scope.proof_key))


async def set_share(db, principal, thread_id):
    await owned_thread(db, principal, thread_id, write=True)
    scope = await web_scope(db, principal)
    if scope is None:
        raise WebFailure(409, "telegram_identity_required")
    stmt = insert(WorkspaceTelegramShare).values(thread_id=thread_id, owner_id=scope.owner_id, proof_key=scope.proof_key)
    await db.execute(stmt.on_conflict_do_update(index_elements=[WorkspaceTelegramShare.thread_id],
                                               set_={"owner_id": scope.owner_id, "proof_key": scope.proof_key,
                                                     "write_grant_version": case(
                                                         (WorkspaceTelegramShare.proof_key == scope.proof_key,
                                                          WorkspaceTelegramShare.write_grant_version))}))
    return TelegramShareState(active=True)


async def revoke_share(db, principal, thread_id):
    await owned_thread(db, principal, thread_id, write=True)
    saved = await db.get(WorkspaceTelegramShare, thread_id)
    if saved is not None:
        await db.delete(saved)


async def live_scope(db, actor):
    scope = await telegram_brand_selection.access(db, actor)
    if scope is None:
        raise WebFailure(404, "not_found")
    return scope


def shared_threads(scope):
    return owner_threads(scope.owner_id).join(WorkspaceTelegramShare, WorkspaceTelegramShare.thread_id == WorkspaceThread.id).where(
        WorkspaceTelegramShare.owner_id == scope.owner_id, WorkspaceTelegramShare.proof_key == scope.proof_key,
    )


async def thread_view(db, thread):
    origin = await db.scalar(select(WorkspaceTelegramOrigin.id).where(WorkspaceTelegramOrigin.thread_id == thread.id))
    return SharedThread(id=thread.id, title=(thread.title or "Новый диалог")[:160],
                        source_channel="telegram" if origin is not None else "web")


async def bot_threads(db, actor, project_id, limit, offset):
    scope = await live_scope(db, actor)
    if await db.scalar(personal_projects(scope.owner_id).where(Project.id == project_id)) is None:
        raise WebFailure(404, "not_found")
    query = shared_threads(scope).where(WorkspaceThread.project_id == project_id)
    rows = (await db.scalars(query.order_by(WorkspaceThread.updated_at.desc(), WorkspaceThread.id)
                            .offset(offset).limit(limit + 1))).all()
    return SharedThreadPage(items=[await thread_view(db, thread) for thread in rows[:limit]],
                            next_offset=offset + limit if len(rows) > limit and offset + limit <= 10000 else None)


def message_sequence(thread_id):
    return union_all(
        select(WorkspaceMessage.id.label("id"), WorkspaceMessage.seq.label("seq"), literal(False).label("assistant"))
        .where(WorkspaceMessage.thread_id == thread_id),
        select(WorkspaceResultSnapshot.id, WorkspaceResultSnapshot.seq, literal(True))
        .where(WorkspaceResultSnapshot.thread_id == thread_id),
    ).subquery()


_PREVIEW = "Ответ сокращён. Полный текст доступен в истории Brenvio."


def _preview(text):
    if len(text) <= 4000:
        return text
    return text[:4000 - len(_PREVIEW) - 3].rstrip() + "…\n\n" + _PREVIEW


def saved_reply(snapshot, *, full=False):
    try:
        if workspace_results.canonical_hash(snapshot.payload) != snapshot.payload_hash:
            return None
        decoded = workspace_results.decode_snapshot(snapshot)
    except (ValueError, WebFailure):
        return None
    if isinstance(decoded, WebChatReply):
        return decoded.reply if full else _preview(decoded.reply)
    if snapshot.kind == "RUN":
        sections = list(web_telegram_archive.graph_sections(decoded, include_limitations=not full))
        if full:
            notes = list(decoded.limitations)
            if decoded.strategy:
                notes.extend(decoded.strategy.limitations)
            for detail in decoded.details:
                notes.extend(detail.limitations)
                if hasattr(detail, "findings"):
                    sections.append(("Основания выводов", "\n".join(
                        f"{finding_heading(row.topic)} — {finding_status(row.kind, row.confidence)}" for row in detail.findings)))
                    if detail.sources:
                        sections.append(("Источники", "\n".join(
                            " ".join(filter(None, (human(source.label), source.url))) for source in detail.sources)))
            if decoded.experiments:
                notes.extend(decoded.experiments.limitations)
            if decoded.evidence_coverage:
                notes.extend(decoded.evidence_coverage.limitations)
            if notes:
                sections.append(("Ограничения разделов", "\n".join(dict.fromkeys(map(human, notes)))))
    else:
        sections = web_telegram_archive.copilot_sections(decoded)
    text = "\n\n".join(f"{heading}\n{body}" for heading, body in sections)
    if full:
        return text or None
    if len(text) > 4000 and snapshot.kind == "RUN":
        # A long strategy precedes the authoritative equations in the full
        # archive. Prioritize complete lines and never cut a number in half.
        preview = [_PREVIEW]
        funnel = web_telegram_archive.FUNNEL_HEADING
        for heading, body in sorted(sections, key=lambda section: section[0] != funnel):
            block = f"{heading}\n{body}"
            if len("\n\n".join((*preview, block))) > 4000:
                if heading == funnel:
                    preview.append("Расчёт не помещается в это сообщение. Откройте полный результат.")
                break
            preview.append(block)
        if len(preview) > 1:
            return "\n\n".join(preview)
    return _preview(text) or None


async def _shared_thread(db, actor, thread_id):
    scope = await live_scope(db, actor)
    # The current grant and preference fence revocation. Saved Workspace rows
    # are read without taking the thread lock used by execution.
    query = shared_threads(scope).where(WorkspaceThread.id == thread_id)
    thread = await db.scalar(query.with_for_update(of=WorkspaceTelegramShare, read=True))
    if thread is None:
        raise WebFailure(404, "not_found")
    return thread


async def bot_result(db, actor, thread_id, seq, page):
    # Reauthorize each page, including bookmarks reopened after a restart.
    await _shared_thread(db, actor, thread_id)
    snapshot = await db.scalar(select(WorkspaceResultSnapshot).where(
        WorkspaceResultSnapshot.thread_id == thread_id, WorkspaceResultSnapshot.seq == seq))
    text = saved_reply(snapshot, full=True) if snapshot else None
    if not text:
        raise WebFailure(404, "not_found")
    # Leave room for navigation even if every character takes two UTF-16 units.
    size = 1750
    start = (page - 1) * size
    if start >= len(text):
        raise WebFailure(404, "not_found")
    return {"text": text[start:start + size], "pages": (len(text) + size - 1) // size}


async def bot_messages(db, actor, thread_id, limit, before):
    thread = await _shared_thread(db, actor, thread_id)
    sequence = message_sequence(thread_id)
    page = select(sequence)
    if before is not None:
        page = page.where(sequence.c.seq < before)
    rows = (await db.execute(page.order_by(sequence.c.seq.desc()).limit(limit))).all()
    items = []
    for identifier, seq, assistant in reversed(rows):
        snapshot = await db.get(WorkspaceResultSnapshot, identifier) if assistant else None
        message = await db.get(WorkspaceMessage, snapshot.request_id if snapshot is not None else identifier)
        origin = workspace_results.source_channel(message)
        if snapshot is not None:
            items.append(SharedMessage(seq=seq, role="assistant", text=saved_reply(snapshot), result_kind=snapshot.kind,
                                       source_channel=origin))
        else:
            items.append(SharedMessage(seq=seq, role="user", text=message.input_json["message"][:4000], source_channel=origin))
    previous = (rows[-1].seq if rows and await db.scalar(select(exists().where(sequence.c.seq < rows[-1].seq)))
                else None)
    return SharedMessagePage(thread=await thread_view(db, thread), items=items, prev_before_seq=previous)
