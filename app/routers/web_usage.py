"""Owner-only commercial usage projection."""
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db import get_session
from app.services import web_projects, web_usage
from app.web_security import WebFailure, WebPrincipal, require_web_session
from app.web_usage_dto import Usage

router = APIRouter(prefix="/v2", tags=["usage"])


@router.get("/orgs/{org_id}/usage")
async def get_usage(org_id: UUID, db: Annotated[AsyncSession, Depends(get_session)],
                    principal: Annotated[WebPrincipal, Depends(require_web_session)]) -> Usage:
    if not settings.WEB_USAGE_ENABLED:
        raise WebFailure(404, "not_found")
    await web_projects.access(db, principal.user_id, org_id, "owner")
    result = await web_usage.summary(db, org_id, principal.user_id)
    await db.commit()
    return result
