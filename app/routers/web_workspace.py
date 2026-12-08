from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app import web_workspace_dto as dto
from app.db import get_session
from app.services import web_workspace as service
from app.web_security import WebPrincipal, require_web_session

router = APIRouter(prefix="/v2", tags=["workspace"])
DB = Annotated[AsyncSession, Depends(get_session)]
Principal = Annotated[WebPrincipal, Depends(require_web_session)]
MAX_SEQUENCE = (1 << 63) - 1


@router.get("/projects/{project_id}/threads")
async def list_threads(project_id: UUID, db: DB, principal: Principal,
                       limit: int = Query(20, ge=1, le=50),
                       cursor: str | None = Query(None, max_length=512, pattern=r"^[A-Za-z0-9_-]+$")) -> dto.ThreadList:
    result = await service.list_threads(db, principal.user_id, project_id, limit, cursor)
    await db.commit()
    return result


@router.post("/projects/{project_id}/threads", status_code=201, responses={200: {"model": dto.Thread}})
async def create_thread(project_id: UUID, body: dto.ThreadCreate, response: Response, db: DB,
                        principal: Principal, idempotency_key: UUID | None = Header(None)) -> dto.Thread:
    result, created = await service.create_thread(db, principal.user_id, project_id, body, idempotency_key)
    await db.commit()
    response.status_code = 201 if created else 200
    return result


@router.get("/threads/{thread_id}")
async def get_thread(thread_id: UUID, db: DB, principal: Principal) -> dto.Thread:
    result = await service.get_thread(db, principal.user_id, thread_id)
    await db.commit()
    return result


@router.get("/threads/{thread_id}/messages")
async def list_messages(thread_id: UUID, db: DB, principal: Principal, limit: int = Query(50, ge=1, le=100),
                        before_seq: int | None = Query(None, ge=1, le=MAX_SEQUENCE),
                        after_seq: int | None = Query(None, ge=0, le=MAX_SEQUENCE)) -> dto.ThreadMessagesPage:
    result = await service.list_messages(db, principal.user_id, thread_id, limit, before_seq, after_seq)
    await db.commit()
    return result
