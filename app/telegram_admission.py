"""Telegram generation admission at the bot-authenticated HTTP boundary."""
import logging
import re
from typing import Any

from fastapi import Depends, HTTPException, Request
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db import get_session
from app.security import require_actor
from app.services.brand_profile_service import BrandProfileService
from app.services.identity_service import IdentityService
from app.services.telegram_brand_selection import (
    SelectedBrandContext, SelectionUnavailable, generation_context, generation_enabled, trusted_provider,
)
from app.services.telegram_onboarding import missing_brand_steps


log = logging.getLogger("telegram_onboarding")


async def require_ready_profile(
    actor: int = Depends(require_actor),
    db: AsyncSession = Depends(get_session),
    request: Request = None,
) -> dict[str, Any] | SelectedBrandContext:
    if generation_enabled():
        try:
            selected = await generation_context(db, actor)
            await db.rollback()
        except SelectionUnavailable:
            raise HTTPException(409, "web_brand_context_unavailable") from None
        except (SQLAlchemyError, OSError):
            raise HTTPException(503, "temporarily_unavailable") from None
        if selected is not None:
            path = request.url.path if request is not None else ""
            supported = (
                path in {"/tasks/start", "/tasks/answer", "/images/generate", "/workflows", "/workflows/image",
                         "/copilot/execute", "/chat/message", "/projects/context/messages"}
                or re.fullmatch(r"/agents/[a-z_]+/run", path)
                or re.fullmatch(r"/workflows/[0-9a-f]{32}/(?:context|continue)", path)
                or re.fullmatch(r"/copilot/runs/[0-9a-f]{64}/mentor(?:/questions)?", path)
            )
            if not supported or not trusted_provider():
                raise HTTPException(409, "web_brand_unsupported")
            return selected
    if not settings.telegram_onboarding_enabled_for(actor):
        return {}
    try:
        owner = await IdentityService.resolve_telegram_user_id(db, actor)
        profile = await BrandProfileService.get_by_user_id(db, owner) if owner is not None else None
        missing = missing_brand_steps(profile)
        # Only these three fields can be injected by the legacy generation routes.
        context = {}
        if not missing and profile is not None and trusted_provider():
            context = {
                "product_description": profile.product_description.strip(),
                "audience": profile.audience.strip(),
                "goals": [goal.strip() for goal in profile.goals if isinstance(goal, str) and goal.strip()],
            }
        await db.rollback()
    except (SQLAlchemyError, OSError):
        log.info("event=generation_admission result=unavailable")
        raise HTTPException(503, "temporarily_unavailable") from None
    if missing:
        log.info("event=generation_admission result=blocked")
        raise HTTPException(409, "onboarding_required")
    log.info("event=generation_admission result=allowed")
    return context
