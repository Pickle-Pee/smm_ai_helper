from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from app.config import settings
from app.routers.internal_web_login import router as internal_web_login_router
from app.routers.web_documents import router as web_documents_router
from app.routers.web_projects import router as web_projects_router
from app.routers.web_usage import router as web_usage_router
from app.routers.web_workspace import router as web_workspace_router
from app.routers.web_shared_history import bot_router as bot_shared_history_router, router as web_shared_history_router
from app.routers.web_telegram_archive import router as web_telegram_archive_router
from app.routers.web_sessions import router as web_sessions_router
from app.web_security import WebBoundary, valid_config
from app.routers.web_email import router as web_email_router
from app.routers.account_links import internal as internal_account_links, router as account_links_router
from app.logging import setup_logging
from app.security_audit import SecurityAudit
from app.readiness import readiness
from app.release_barrier import ReleaseBarrier
from app.services import email_auth_rate
from app.services.task_finalization_service import TaskFinalizationUnavailable
from app.routers.workflows import router as workflow_router, delivery_router
from app.routers.copilot import router as copilot_router, start_copilot_api, close_copilot_api
from app.routers.projects import router as projects_router
from app.services.telegram_brand_selection import SelectionUnavailable
from app.routers import (
    agents_router,
    brand_profile_router,
    chat_router,
    images_router,
    tasks_router,
)

setup_logging()

app = FastAPI(title="SMM Swarm API")
app.add_middleware(WebBoundary)
app.add_middleware(ReleaseBarrier)
app.add_middleware(SecurityAudit)


@app.exception_handler(TaskFinalizationUnavailable)
async def task_finalization_unavailable(_request, exc):
    return JSONResponse(status_code=503, content={"detail": str(exc)}, headers={"Retry-After": "5"})


@app.exception_handler(SelectionUnavailable)
async def web_brand_selection_changed(_request, _exc):
    return JSONResponse(status_code=409, content={"detail": "web_brand_changed"})


@app.on_event("startup")
async def on_startup():
    if not settings.BOT_BACKEND_TOKEN.strip():
        raise ValueError("Backend requires BOT_BACKEND_TOKEN")
    if settings.RELEASE_BARRIER_STATE_FILE:
        token = settings.RELEASE_BARRIER_TOKEN.get_secret_value()
        if len(token.encode()) < 32 or token == settings.BOT_BACKEND_TOKEN:
            raise ValueError("Release barrier requires a separate token of at least 32 bytes")
    if settings.WEB_API_ENABLED and not valid_config():
        raise ValueError("Web API requires a valid HTTPS origin and a separate CSRF secret")
    if settings.WEB_API_ENABLED and settings.WEB_EMAIL_AUTH_ENABLED:
        if not email_auth_rate.configured():
            raise ValueError("Email authentication requires a separate rate limit secret")
        if not email_auth_rate.valid_proxy_peers():
            raise ValueError("Email authentication requires an explicit proxy IP allowlist")
    Path(settings.IMAGE_STORAGE_PATH).mkdir(parents=True, exist_ok=True)
    start_copilot_api(app)


@app.on_event("shutdown")
async def on_shutdown():
    await close_copilot_api(app)


app.include_router(internal_web_login_router)
app.include_router(web_sessions_router)
app.include_router(web_email_router)
app.include_router(account_links_router)
app.include_router(internal_account_links)
app.include_router(web_projects_router)
app.include_router(web_documents_router)
app.include_router(web_usage_router)
app.include_router(web_workspace_router)
app.include_router(web_shared_history_router)
app.include_router(bot_shared_history_router)
app.include_router(web_telegram_archive_router)
app.include_router(agents_router)
app.include_router(tasks_router)
app.include_router(images_router)
app.include_router(chat_router)
app.include_router(brand_profile_router)
app.include_router(workflow_router)
app.include_router(delivery_router)
app.include_router(copilot_router)
app.include_router(projects_router)


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.get("/ready")
async def ready():
    ready = await readiness(getattr(app.state, "copilot_api", None))
    return JSONResponse(status_code=200 if ready else 503,
                        content={"status": "ready" if ready else "unavailable"})
