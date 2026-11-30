from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.services import web_telegram_archive as service
from app.web_security import WebPrincipal, require_web_session
from app.web_telegram_archive_dto import ArchiveConversation, ArchivePage, SourceType

router = APIRouter(prefix="/v2/me/telegram-history", tags=["legacy-telegram"])
DB = Annotated[AsyncSession, Depends(get_session)]
Principal = Annotated[WebPrincipal, Depends(require_web_session)]


@router.get("")
async def list_history(
    db: DB, principal: Principal, limit: int = Query(10, ge=1, le=50),
    offset: int = Query(0, ge=0, le=10000), source_type: SourceType | None = None,
    status: str | None = Query(None, pattern=r"^[a-z_]{1,32}$"), query: str | None = Query(None, max_length=100),
) -> ArchivePage:
    result = await service.page(db, principal, limit=limit, offset=offset, source_type=source_type, status=status, query=query)
    await db.commit()
    return result


@router.get("/{public_id}/conversation")
async def conversation(public_id: str, db: DB, principal: Principal) -> ArchiveConversation:
    result = await service.conversation(db, principal, public_id)
    await db.commit()
    return result
