from datetime import datetime, timedelta, timezone
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from fastapi.encoders import jsonable_encoder
from starlette.concurrency import run_in_threadpool
from sqlalchemy.ext.asyncio import AsyncSession

from app import web_session_dto as dto
from app.db import get_session
from app.services import privacy_erasure, privacy_export, web_auth, web_me
from app.services.image_storage import purge_owner_images
from app.web_security import (
    ATTEMPT, EMAIL_ATTEMPT, SESSION, WebFailure, WebPrincipal, csrf, optional_principal, require_web_session,
)

router = APIRouter(prefix="/v2", tags=["auth"])
COOKIE = dict(path="/", secure=True, httponly=True, samesite="lax")
DB = Annotated[AsyncSession, Depends(get_session)]
Principal = Annotated[WebPrincipal, Depends(require_web_session)]
MAX_SESSION_ID = 2**63 - 1


def membership_reader() -> web_me.Memberships:
    return web_me.memberships


@router.post("/auth/telegram/challenge")
async def challenge(body: dto.TelegramExchangeRequest, response: Response,
                    db: AsyncSession = Depends(get_session)) -> dto.TelegramBrowserChallenge:
    async with db.begin():
        attempt = await web_auth.challenge(db, body.token)
        payload = dto.TelegramBrowserChallenge(confirmation_code=attempt.code, expires_at=attempt.expires_at)
    remaining = max(0, int((attempt.expires_at - datetime.now(timezone.utc)).total_seconds()))
    response.set_cookie(ATTEMPT, attempt.cookie, max_age=remaining, **COOKIE)
    return payload


@router.post("/auth/telegram/exchange")
async def exchange(body: dto.TelegramExchangeRequest, request: Request, response: Response,
                   db: AsyncSession = Depends(get_session),
                   reader: web_me.Memberships = Depends(membership_reader)) -> dto.AuthSession:
    attempt = request.cookies.get(ATTEMPT)
    if not attempt:
        raise web_auth.InvalidLogin()
    async with db.begin():
        grant = await web_auth.exchange(db, body.token, attempt, request.cookies.get(SESSION))
        row = await web_auth.authenticate(db, grant.secret)
        me = await web_me.project(db, row, reader, login=True)
        payload = dto.AuthSession(csrf_token=csrf(row), me=me)
    response.set_cookie(SESSION, grant.secret, expires=grant.expires_at, **COOKIE)
    response.delete_cookie(ATTEMPT, **COOKIE)
    request.state.security_principal_id = me.user.id
    return payload


@router.get("/auth/csrf")
async def get_csrf(principal: WebPrincipal = Depends(require_web_session),
                   db: AsyncSession = Depends(get_session)) -> dto.CsrfToken:
    result = dto.CsrfToken(csrf_token=csrf(principal.session))
    await db.commit()
    return result


@router.get("/me")
async def get_me(principal: WebPrincipal = Depends(require_web_session), db: AsyncSession = Depends(get_session),
                 reader: web_me.Memberships = Depends(membership_reader)) -> dto.Me:
    result = await web_me.project(db, principal.session, reader, login=False)
    await db.commit()
    return result


@router.get("/me/privacy/export")
async def export_personal_data(
    principal: Principal, db: DB, response: Response,
    section: privacy_export.ExportSection = "profile", after: UUID | None = None,
) -> dto.PersonalDataExport:
    if principal.session.created_at + timedelta(minutes=10) <= datetime.now(timezone.utc):
        raise WebFailure(403, "fresh_auth_required")
    if section == "profile" and after is not None:
        raise WebFailure(422, "invalid_request")
    items, cursor = await privacy_export.account_export(db, principal.user_id, section, after)
    await db.commit()
    response.headers["Content-Disposition"] = f'attachment; filename="brenvio-{section}.json"'
    return dto.PersonalDataExport(section=section, items=jsonable_encoder(items), next_after=cursor)


@router.post("/me/privacy/erase", status_code=204)
async def erase_personal_account(
    body: dto.ConfirmPersonalDataErasure, principal: Principal, db: DB,
) -> Response:
    owner, session_id = principal.user_id, principal.session.id
    await db.commit()
    try:
        async with db.begin():
            folders = await privacy_erasure.erase_account(db, owner, session_id)
        await run_in_threadpool(purge_owner_images, folders)
    except privacy_erasure.RecentAuthenticationRequired:
        raise WebFailure(403, "fresh_auth_required") from None
    except privacy_erasure.ErasureNeedsReview:
        raise WebFailure(409, "privacy_scope_requires_review") from None
    except OSError:
        raise WebFailure(503, "temporarily_unavailable") from None
    result = Response(status_code=204)
    for cookie in (SESSION, ATTEMPT, EMAIL_ATTEMPT):
        result.delete_cookie(cookie, **COOKIE)
    return result


@router.post("/auth/logout", status_code=204)
async def logout(request: Request, principal: WebPrincipal | None = Depends(optional_principal),
                 db: AsyncSession = Depends(get_session)) -> Response:
    if principal is not None:
        await web_auth.revoke(db, request.cookies[SESSION])
    await db.commit()
    response = Response(status_code=204)
    response.delete_cookie(SESSION, **COOKIE)
    return response


@router.get("/auth/sessions")
async def sessions(principal: Principal, db: DB, limit: Annotated[int, Query(ge=1, le=50)] = 20,
                   before_id: Annotated[int | None, Query(ge=1, le=MAX_SESSION_ID)] = None) -> dto.ActiveSessions:
    rows, cursor = await web_auth.list_sessions(db, principal.user_id, limit=limit, before_id=before_id)
    result = dto.ActiveSessions(items=[
        dto.ActiveSession(
            id=str(row.id), proof_method=row.proof_method, issued_at=row.created_at,
            idle_expires_at=row.idle_expires_at, absolute_expires_at=row.absolute_expires_at,
            is_current=row.id == principal.session.id,
        ) for row in rows
    ], next_before_id=str(cursor) if cursor is not None else None)
    await db.commit()
    return result


async def revoke_sessions(db, principal, *, target_id=None, preserve_current=False) -> Response:
    owner, current = principal.user_id, principal.session.id
    await db.commit()
    try:
        async with db.begin():
            changed = await web_auth.revoke_account_sessions(
                db, owner, current, target_id=target_id, preserve_current=preserve_current,
            )
    except web_auth.InvalidLogin:
        raise WebFailure(401, "unauthenticated") from None
    if target_id is not None and not changed:
        raise WebFailure(404, "not_found")
    response = Response(status_code=204)
    if not preserve_current and (target_id is None or target_id == current):
        response.delete_cookie(SESSION, **COOKIE)
    return response


@router.delete("/auth/sessions/{session_id}", status_code=204)
async def revoke_session(session_id: Annotated[int, Path(ge=1, le=MAX_SESSION_ID)],
                         principal: Principal, db: DB) -> Response:
    return await revoke_sessions(db, principal, target_id=session_id)


@router.post("/auth/sessions/revoke-others", status_code=204)
async def revoke_other_sessions(principal: Principal, db: DB) -> Response:
    return await revoke_sessions(db, principal, preserve_current=True)


@router.post("/auth/sessions/revoke-all", status_code=204)
async def revoke_all_sessions(principal: Principal, db: DB) -> Response:
    return await revoke_sessions(db, principal)
