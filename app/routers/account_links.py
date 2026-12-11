"""Protected Web drafts and private bot proofs for two existing accounts."""
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import Field, StrictBool, ValidationError
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db import get_session
from app.routers.web_email import throttle
from app.routers.web_sessions import COOKIE
from app.security import require_identity_actor
from app.services import account_linking, email_attachment, email_auth_rate, telegram_attachment, telegram_brand_selection
from app.telegram_brand_dto import ConfirmWebBrand, WebBrandChoice, WebBrandChoices
from app.web_email_dto import Password, Token
from app.web_security import SESSION, WebFailure, WebPrincipal, require_web_session, valid_config
from app.web_session_dto import DTO, Versioned

router = APIRouter(prefix="/v2/account-links", tags=["account-links"])
internal = APIRouter(prefix="/internal/identity", tags=["internal"])
DB = Annotated[AsyncSession, Depends(get_session)]
Principal = Annotated[WebPrincipal, Depends(require_web_session)]


class PasswordProof(DTO):
    password: Password


class LinkToken(DTO):
    token: Token = Field(repr=False)


class EmailProof(PasswordProof, LinkToken):
    pass


class LinkConfirmation(LinkToken):
    confirm: StrictBool


class LinkIssue(Versioned):
    token: Token = Field(repr=False)
    expires_at: datetime


class LinkPreview(Versioned):
    telegram_display_name: str | None
    telegram_history: int
    telegram_history_has_more: bool
    telegram_brand: bool
    web_projects: int
    web_projects_has_more: bool


class LinkState(Versioned):
    linked: bool
    kind: Literal["two_owners", "email_attachment", "telegram_attachment"] | None = None


async def execute(db, fn, *args, **kwargs):
    try:
        async with db.begin():
            return await fn(db, *args, **kwargs)
    except account_linking.InvalidLink:
        raise WebFailure(403, "forbidden") from None
    except account_linking.LinkConflict:
        raise WebFailure(409, "request_conflict") from None


async def web_guard(request, principal, db):
    # Reauthentication in the service locks credentials before checking the bound session.
    session_id, user_id = principal.session.id, principal.user_id
    await db.commit()
    operation = request.url.path.rsplit("/", 1)[-1]
    return session_id, await throttle(request, "account-link-web-" + operation, str(user_id))


@router.get("/status", response_model=LinkState)
async def status(principal: Principal, db: DB):
    if principal.session.proof_method != "email":
        if (settings.WEB_EMAIL_ATTACHMENT_ENABLED
                and await email_attachment.attached_email(db, principal.user_id) is not None):
            await db.commit()
            return LinkState(linked=True, kind="email_attachment")
        raise WebFailure(403, "forbidden")
    kind = None
    if await account_linking.linked_telegram_source(db, principal.user_id) is not None:
        kind = "two_owners"
    elif await telegram_attachment.archive_actor(db, principal.user_id) is not None:
        kind = "telegram_attachment"
    elif settings.WEB_EMAIL_ATTACHMENT_ENABLED and await email_attachment.attached_email(db, principal.user_id) is not None:
        kind = "email_attachment"
    await db.commit()
    return LinkState(linked=kind is not None, kind=kind)


@router.post("/start", response_model=LinkIssue)
async def start(body: PasswordProof, request: Request, principal: Principal, db: DB):
    session, limited = await web_guard(request, principal, db)
    if limited:
        return limited
    proof = await execute(db, account_linking.start_email, session, body.password.get_secret_value())
    return LinkIssue(token=proof.secret, expires_at=proof.expires_at)


@router.post("/prove-email", status_code=204)
async def prove_email(body: EmailProof, request: Request, principal: Principal, db: DB):
    session, limited = await web_guard(request, principal, db)
    if limited:
        return limited
    await execute(db, account_linking.prove_email, body.token, session, body.password.get_secret_value())
    return Response(status_code=204)


@router.post("/preview", response_model=LinkPreview)
async def preview(body: LinkToken, request: Request, principal: Principal, db: DB):
    session, limited = await web_guard(request, principal, db)
    if limited:
        return limited
    counts = await execute(db, account_linking.preview, body.token, session)
    return LinkPreview.model_validate(counts)


@router.post("/confirm", status_code=204)
async def confirm(body: LinkConfirmation, request: Request, principal: Principal, db: DB):
    session, limited = await web_guard(request, principal, db)
    if limited:
        return limited
    await execute(db, account_linking.confirm, body.token, session, confirmed=body.confirm)
    return Response(status_code=204)


@router.post("/unlink", status_code=204)
async def unlink(body: PasswordProof, request: Request, principal: Principal, db: DB):
    session, limited = await web_guard(request, principal, db)
    if limited:
        return limited
    await execute(db, account_linking.unlink, session, body.password.get_secret_value())
    response = Response(status_code=204)
    response.delete_cookie(SESSION, **COOKIE)
    return response


def require_linking_config():
    if not (settings.WEB_API_ENABLED and settings.WEB_EMAIL_AUTH_ENABLED and settings.WEB_ACCOUNT_LINKING_ENABLED):
        raise HTTPException(403, "feature_disabled")
    if not valid_config():
        raise HTTPException(503, "temporarily_unavailable")


async def limit_bot_operation(operation, actor):
    try:
        allowed = await email_auth_rate.allow(operation, actor, str(actor), telegram_actor=True)
    except (RedisError, OSError, ValueError):
        raise HTTPException(503, "temporarily_unavailable") from None
    if not allowed:
        raise HTTPException(429, "rate_limited", headers={"Retry-After": str(email_auth_rate.WINDOW)})


async def bot_actor(actor: int = Depends(require_identity_actor)):
    require_linking_config()
    await limit_bot_operation("account-link-bot", actor)
    return actor


@internal.post("/account-link-issue")
async def issue_telegram_link(response: Response, db: DB, actor: int = Depends(bot_actor)):
    try:
        async with db.begin():
            grant = await account_linking.start_telegram(db, actor)
    except account_linking.InvalidLink:
        raise HTTPException(401, "login_token_invalid") from None
    except (SQLAlchemyError, OSError):
        raise HTTPException(503, "temporarily_unavailable") from None
    response.headers["Cache-Control"] = "private, no-store"
    return {"url": f"{settings.WEB_APP_ORIGIN}/link#t={grant.secret}", "expires_at": grant.expires_at}


@internal.post("/account-link-prove", status_code=204)
async def prove_telegram_link(request: Request, db: DB, actor: int = Depends(bot_actor)):
    # Use the verified actor before inspecting a body that can contain a credential.
    try:
        payload = LinkToken.model_validate_json(await request.body())
    except ValidationError:
        raise HTTPException(422, "invalid_request") from None
    try:
        async with db.begin():
            await account_linking.prove_telegram(db, payload.token, actor)
    except account_linking.InvalidLink:
        raise HTTPException(401, "login_token_invalid") from None
    except (SQLAlchemyError, OSError):
        raise HTTPException(503, "temporarily_unavailable") from None
    return Response(status_code=204, headers={"Cache-Control": "private, no-store"})


async def brands_actor(request: Request, actor: int = Depends(require_identity_actor)):
    if not settings.WEB_TELEGRAM_BRAND_SELECTION_ENABLED:
        raise HTTPException(403, "feature_disabled")
    require_linking_config()
    await limit_bot_operation("linked-web-brand-" + request.scope["route"].name, actor)
    return actor


async def brand_call(db, response, operation, *args):
    try:
        async with db.begin():
            result = await operation(db, *args)
    except telegram_brand_selection.SelectionUnavailable:
        raise HTTPException(404, "not_found") from None
    except (SQLAlchemyError, OSError):
        raise HTTPException(503, "temporarily_unavailable") from None
    response.headers["Cache-Control"] = "private, no-store"
    return result


@internal.get("/linked-web-brands")
async def list_linked_web_brands(response: Response, db: DB, actor: int = Depends(brands_actor),
                                 offset: int = Query(0, ge=0, le=10000, multiple_of=10)) -> WebBrandChoices:
    return await brand_call(db, response, telegram_brand_selection.list_choices, actor, offset)


@internal.get("/linked-web-brands/{project_id}")
async def preview_linked_web_brand(project_id: UUID, response: Response, db: DB,
                                   actor: int = Depends(brands_actor)) -> WebBrandChoice:
    return await brand_call(db, response, telegram_brand_selection.preview, actor, project_id)


@internal.put("/linked-web-brand-selection")
async def choose_linked_web_brand(body: ConfirmWebBrand, response: Response, db: DB,
                                  actor: int = Depends(brands_actor)) -> WebBrandChoice:
    return await brand_call(db, response, telegram_brand_selection.confirm, actor, body.project_id, body.brand_version)


@internal.delete("/linked-web-brand-selection", status_code=204)
async def clear_linked_web_brand(response: Response, db: DB, actor: int = Depends(brands_actor)):
    await brand_call(db, response, telegram_brand_selection.clear, actor)
    return Response(status_code=204, headers=dict(response.headers))
