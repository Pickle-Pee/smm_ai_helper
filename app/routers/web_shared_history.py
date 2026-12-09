"""Browser management and trusted bot reads for Workspace sharing."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.routers.account_links import limit_bot_operation, require_linking_config
from app.security import require_actor
from app.services import web_shared_history as service
from app.web_security import CACHE_CONTROL, WebFailure, WebPrincipal, require_web_session
from app.web_shared_history_dto import SharedMessagePage, SharedThreadPage, TelegramShareState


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


async def shared_history_actor(request: Request, actor: int = Depends(require_actor)):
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
