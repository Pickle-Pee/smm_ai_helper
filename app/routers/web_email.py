import re
from secrets import token_urlsafe

from fastapi import APIRouter, BackgroundTasks, Depends, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app import web_email_dto as dto
from app.db import get_session
from app.routers.web_sessions import COOKIE
from app.services import email_attachment, email_auth, email_auth_rate, email_outbox, web_auth, web_me
from app.services.password_policy import require_allowed_password
from app.web_security import EMAIL_ATTEMPT, SESSION, WebFailure, WebPrincipal, csrf, error, require_web_session
from app.web_session_dto import AuthSession

router = APIRouter(prefix="/v2/auth/email", tags=["auth"])
AUTH_ERRORS = {429: {"model": None}}


async def throttle(request, operation, subject=None) -> JSONResponse | None:
    ip = request.client.host if request.client else "unknown"
    if await email_auth_rate.allow(operation, ip, subject):
        return None
    response = error(429, "rate_limited")
    response.headers["Retry-After"] = str(email_auth_rate.WINDOW)
    return response


def wake_delivery(background: BackgroundTasks, job_id):
    if job_id is not None:
        background.add_task(email_outbox.wake, job_id)


def require_mail():
    if not email_outbox.configured():
        raise WebFailure(503, "temporarily_unavailable")


async def session_response(db, response, grant) -> AuthSession:
    row = await web_auth.authenticate(db, grant.secret)
    me = await web_me.project(db, row, web_me.memberships, login=False)
    response.set_cookie(SESSION, grant.secret, expires=grant.expires_at, **COOKIE)
    return AuthSession(csrf_token=csrf(row), me=me)


@router.post("/register", status_code=202, response_model=dto.Accepted, responses=AUTH_ERRORS)
@router.post("/resend-verification", status_code=202, response_model=dto.Accepted, responses=AUTH_ERRORS)
async def start_registration(body: dto.RegisterRequest, request: Request, response: Response,
                             background: BackgroundTasks, db: AsyncSession = Depends(get_session)):
    require_mail()
    if limited := await throttle(request, "verify-start", body.email):
        return limited
    require_allowed_password(body.password.get_secret_value())
    previous_browser = request.cookies.get(EMAIL_ATTEMPT, "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", previous_browser):
        previous_browser = ""
    resend = request.url.path.endswith("/resend-verification")
    browser = token_urlsafe(32) if resend or not previous_browser else previous_browser
    async with db.begin():
        await email_auth._serialize_address(db, body.email)
        if resend and previous_browser:
            await email_auth.supersede_registration(db, body.email, previous_browser)
        delivery = await email_auth.start_registration(db, body.email, body.name, browser)
        job_id = await email_outbox.enqueue(db, delivery, intentional_resend=resend)
    wake_delivery(background, job_id)
    response.set_cookie(EMAIL_ATTEMPT, browser, max_age=int(email_auth.TTL.total_seconds()), **COOKIE)
    return dto.Accepted()


@router.post("/verify", response_model=AuthSession, responses=AUTH_ERRORS)
async def verify(body: dto.FinishProof, request: Request, response: Response,
                 db: AsyncSession = Depends(get_session)):
    if limited := await throttle(request, "verify", body.token):
        return limited
    try:
        async with db.begin():
            grant = await email_auth.register(db, body.token, request.cookies.get(EMAIL_ATTEMPT),
                                              body.password.get_secret_value(), request.cookies.get(SESSION))
            result = await session_response(db, response, grant)
    except (email_auth.InvalidEmailProof, web_auth.InvalidLogin):
        raise WebFailure(401, "login_token_invalid") from None
    request.state.security_principal_id = result.me.user.id
    response.delete_cookie(EMAIL_ATTEMPT, **COOKIE)
    return result


@router.post("/login", response_model=AuthSession, responses=AUTH_ERRORS)
async def login(body: dto.LoginRequest, request: Request, response: Response,
                db: AsyncSession = Depends(get_session)):
    if limited := await throttle(request, "login", body.email):
        return limited
    try:
        async with db.begin():
            grant = await email_auth.login(db, body.email, body.password.get_secret_value(), request.cookies.get(SESSION))
            result = await session_response(db, response, grant)
        request.state.security_principal_id = result.me.user.id
        return result
    except email_auth.InvalidPassword:
        raise WebFailure(401, "unauthenticated") from None


@router.post("/forgot-password", status_code=202, response_model=dto.Accepted, responses=AUTH_ERRORS)
async def forgot_password(body: dto.EmailRequest, request: Request, background: BackgroundTasks,
                          db: AsyncSession = Depends(get_session)):
    require_mail()
    if limited := await throttle(request, "reset-start", body.email):
        return limited
    async with db.begin():
        await email_auth._serialize_address(db, body.email)
        delivery = await email_auth.start_reset(db, body.email)
        job_id = await email_outbox.enqueue(db, delivery)
    wake_delivery(background, job_id)
    return dto.Accepted()


@router.post("/reset-password", status_code=204, responses=AUTH_ERRORS)
async def reset_password(body: dto.FinishProof, request: Request, db: AsyncSession = Depends(get_session)):
    if limited := await throttle(request, "reset", body.token):
        return limited
    try:
        async with db.begin():
            await email_auth.reset_password(db, body.token, body.password.get_secret_value())
    except email_auth.InvalidEmailProof:
        raise WebFailure(401, "login_token_invalid") from None
    return Response(status_code=204)


@router.post("/change-password", response_model=AuthSession, responses=AUTH_ERRORS)
async def change_password(body: dto.ChangePassword, request: Request, response: Response,
                          principal: WebPrincipal = Depends(require_web_session), db: AsyncSession = Depends(get_session)):
    user_id = principal.user_id
    # Release the dependency's session lock before acquiring the credential lock.
    await db.commit()
    if limited := await throttle(request, "change-password", str(user_id)):
        return limited
    try:
        async with db.begin():
            grant = await email_auth.change_password(
                db, user_id, request.cookies[SESSION], body.current_password.get_secret_value(), body.new_password.get_secret_value(),
            )
            return await session_response(db, response, grant)
    except web_auth.InvalidLogin:
        raise WebFailure(401, "unauthenticated") from None
    except email_auth.InvalidPassword:
        raise WebFailure(403, "forbidden") from None


@router.post("/attachment/start", status_code=202, response_model=dto.Accepted, responses=AUTH_ERRORS)
async def start_attachment(body: dto.EmailRequest, request: Request, background: BackgroundTasks,
                           principal: WebPrincipal = Depends(require_web_session), db: AsyncSession = Depends(get_session)):
    require_mail()
    if limited := await throttle(request, "email-attachment-start", str(principal.user_id)):
        return limited
    try:
        delivery = await email_attachment.start(db, principal.session.id, body.email)
        job_id = await email_outbox.enqueue(db, delivery)
        await db.commit()
    except email_auth.InvalidEmailProof:
        raise WebFailure(403, "forbidden") from None
    wake_delivery(background, job_id)
    return dto.Accepted()


@router.post("/attachment/confirm", response_model=AuthSession, responses=AUTH_ERRORS)
async def confirm_attachment(body: dto.ConfirmAttachment, request: Request, response: Response,
                             principal: WebPrincipal = Depends(require_web_session), db: AsyncSession = Depends(get_session)):
    user_id, session_id = principal.user_id, principal.session.id
    await db.commit()
    if limited := await throttle(request, "email-attachment-confirm", str(user_id)):
        return limited
    try:
        async with db.begin():
            grant = await email_attachment.confirm(db, session_id, request.cookies[SESSION], body.token,
                                                   body.password.get_secret_value())
            return await session_response(db, response, grant)
    except (email_auth.InvalidEmailProof, web_auth.InvalidLogin):
        raise WebFailure(403, "forbidden") from None


@router.post("/attachment/unlink", status_code=204, responses=AUTH_ERRORS)
async def unlink_attachment(body: dto.UnlinkAttachment, request: Request,
                            principal: WebPrincipal = Depends(require_web_session), db: AsyncSession = Depends(get_session)):
    user_id, session_id = principal.user_id, principal.session.id
    await db.commit()
    if limited := await throttle(request, "email-attachment-unlink", str(user_id)):
        return limited
    try:
        async with db.begin():
            await email_attachment.unlink(db, session_id, user_id, body.password.get_secret_value())
    except (email_auth.InvalidEmailProof, email_auth.InvalidPassword):
        raise WebFailure(403, "forbidden") from None
    return Response(status_code=204)
