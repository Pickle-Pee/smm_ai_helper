"""Browser management and trusted bot reads for Workspace sharing."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.routers.account_links import limit_bot_operation, require_linking_config
from app.security import require_identity_actor
from app.services import web_shared_history as service
from app.services import workspace_requests, workspace_telegram_delegation as delegation
from app.services import workspace_telegram_messages as telegram_messages
from app.services import workspace_telegram_origins as telegram_origins
from app.services.workspace_execution import WorkspaceAccessChanged
from app.web_security import CACHE_CONTROL, WebFailure, WebPrincipal, require_web_session
from app.web_shared_history_dto import SharedMessagePage, SharedThreadPage, TelegramMessageInput
from app.web_shared_history_dto import TelegramMessageState, TelegramOriginPage, TelegramShareState


router = APIRouter(prefix="/v2/threads", tags=["shared-history"])
bot_router = APIRouter(prefix="/internal/identity/linked-web-threads", tags=["internal"])
DB = Annotated[AsyncSession, Depends(get_session)]
Principal = Annotated[WebPrincipal, Depends(require_web_session)]
MAX_SEQUENCE = (1 << 63) - 1


def require_sharing():
    if not service.enabled():
        raise WebFailure(403, "feature_disabled")


@router.get("/{thread_id}/telegram-share", dependencies=[Depends(require_sharing)])
async def get_telegram_share(thread_id: UUID, db: DB, principal: Principal) -> TelegramShareState:
    result = await service.get_share(db, principal, thread_id)
    await db.commit()
    return result


@router.put("/{thread_id}/telegram-share", dependencies=[Depends(require_sharing)])
async def share_with_telegram(thread_id: UUID, db: DB, principal: Principal) -> TelegramShareState:
    result = await service.set_share(db, principal, thread_id)
    await db.commit()
    return result


@router.delete("/{thread_id}/telegram-share", status_code=204, dependencies=[Depends(require_sharing)])
async def stop_telegram_share(thread_id: UUID, db: DB, principal: Principal) -> Response:
    await service.revoke_share(db, principal, thread_id)
    await db.commit()
    return Response(status_code=204)


async def shared_history_actor(request: Request, actor: int = Depends(require_identity_actor)):
    if not service.enabled():
        raise HTTPException(403, "feature_disabled")
    require_linking_config()
    await limit_bot_operation("linked-web-threads-" + request.scope["route"].name, actor)
    return actor


BotActor = Annotated[int, Depends(shared_history_actor)]


async def bot_read(response, db, operation, *args):
    headers = {"Cache-Control": CACHE_CONTROL}
    try:
        async with db.begin():
            result = await operation(db, *args)
    except WorkspaceAccessChanged:
        raise HTTPException(404, "not_found", headers=headers) from None
    except WebFailure as exc:
        raise HTTPException(exc.status, exc.code, headers=headers) from None
    except (SQLAlchemyError, OSError):
        raise HTTPException(503, "temporarily_unavailable", headers=headers) from None
    response.headers.update(headers)
    return result


@bot_router.get("")
async def list_shared_threads(project_id: UUID, response: Response, db: DB, actor: BotActor,
                              limit: int = Query(10, ge=1, le=25),
                              offset: int = Query(0, ge=0, le=10000)) -> SharedThreadPage:
    return await bot_read(response, db, service.bot_threads, actor, project_id, limit, offset)


@bot_router.get("/{thread_id}/messages")
async def read_shared_messages(thread_id: UUID, response: Response, db: DB, actor: BotActor,
                               limit: int = Query(10, ge=1, le=50),
                               before_seq: int | None = Query(None, ge=1, le=MAX_SEQUENCE)) -> SharedMessagePage:
    return await bot_read(response, db, service.bot_messages, actor, thread_id, limit, before_seq)


@bot_router.get("/{thread_id}/results")
async def read_saved_result(thread_id: UUID, response: Response, db: DB, actor: BotActor,
                            seq: int = Query(ge=1, le=MAX_SEQUENCE),
                            page: int = Query(1, ge=1, le=MAX_SEQUENCE)):
    return await bot_read(response, db, service.bot_result, actor, thread_id, seq, page)


def require_write_sharing():
    if not delegation.enabled():
        raise WebFailure(403, "feature_disabled")


@router.get("/{thread_id}/telegram-continuation", dependencies=[Depends(require_write_sharing)])
async def get_telegram_continuation(thread_id: UUID, db: DB, principal: Principal) -> TelegramShareState:
    result = await delegation.get_write_grant(db, principal, thread_id)
    await db.commit()
    return result


@router.put("/{thread_id}/telegram-continuation", dependencies=[Depends(require_write_sharing)])
async def allow_telegram_continuation(thread_id: UUID, db: DB, principal: Principal) -> TelegramShareState:
    result = await delegation.set_write_grant(db, principal, thread_id, True)
    await db.commit()
    return result


@router.delete("/{thread_id}/telegram-continuation", status_code=204, dependencies=[Depends(require_write_sharing)])
async def revoke_telegram_continuation(thread_id: UUID, db: DB, principal: Principal) -> Response:
    await delegation.set_write_grant(db, principal, thread_id, False)
    await db.commit()
    return Response(status_code=204)


@bot_router.post("/{thread_id}/messages", responses={202: {"model": TelegramMessageState}})
async def submit_shared_message(thread_id: UUID, body: TelegramMessageInput, request: Request,
                                response: Response, db: DB, actor: BotActor) -> TelegramMessageState:
    if not delegation.enabled():
        raise HTTPException(403, "feature_disabled")
    api = getattr(request.app.state, "copilot_api", None)
    if api is None:
        raise HTTPException(503, "temporarily_unavailable")
    permission = await bot_read(response, db, delegation.resolve, actor, thread_id)
    message_id, context, payload = await bot_read(
        response, db, telegram_messages.prepare, permission, body.telegram_message_id, body.text, api.reader,
    )
    try:
        # The normal Workspace claim and worker execute only after admitting the durable request.
        if not await workspace_requests.execute_prepared(api, context, payload):
            await bot_read(response, db, workspace_requests.abort_preclaim, message_id)
    except WebFailure as exc:
        raise HTTPException(exc.status, exc.code, headers={"Cache-Control": CACHE_CONTROL}) from None
    outcome = await bot_read(response, db, telegram_messages.delivery_result, actor, thread_id, message_id, api.reader)
    if outcome.state in {"running", "pending"}:
        response.status_code = 202
    return outcome


@bot_router.get("/{thread_id}/messages/{message_id}")
async def get_shared_message(thread_id: UUID, message_id: UUID, request: Request,
                             response: Response, db: DB, actor: BotActor) -> TelegramMessageState:
    api = getattr(request.app.state, "copilot_api", None)
    reader = api.reader if api is not None else None
    return await bot_read(response, db, telegram_messages.delivery_result, actor, thread_id, message_id, reader)


@router.get("/{thread_id}/telegram-origin")
async def web_origin_history(thread_id: UUID, db: DB, principal: Principal, limit: int = Query(20, ge=1, le=50),
                             before_id: int | None = Query(None, ge=1, lt=2**31)) -> TelegramOriginPage:
    result = await telegram_origins.read_web(db, principal, thread_id, limit, before_id)
    await db.commit()
    return result


@bot_router.get("/{thread_id}/telegram-origin")
async def bot_origin_history(thread_id: UUID, response: Response, db: DB, actor: BotActor,
                             limit: int = Query(20, ge=1, le=50),
                             before_id: int | None = Query(None, ge=1, lt=2**31)) -> TelegramOriginPage:
    return await bot_read(response, db, telegram_origins.read_bot, actor, thread_id, limit, before_id)
