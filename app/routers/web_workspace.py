from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app import web_workspace_dto as dto
from app.db import get_session
from app.services import web_workspace as threads
from app.services import workspace_requests as requests
from app.services import workspace_images as images
from app.services import workspace_telegram_origins as telegram_origins
from app.services.web_workspace_mentor import project_mentor
from app.web_security import WebFailure, WebPrincipal, require_web_session
from app.web_shared_history_dto import TelegramOrigin, TelegramOriginEligibility, TelegramOriginInput

router = APIRouter(prefix="/v2", tags=["workspace"])
DB = Annotated[AsyncSession, Depends(get_session)]
Principal = Annotated[WebPrincipal, Depends(require_web_session)]
MAX_SEQUENCE = (1 << 63) - 1


def graph_reader(request):
    return getattr(getattr(request.app.state, "copilot_api", None), "reader", None)


@router.get("/projects/{project_id}/threads")
async def list_threads(project_id: UUID, db: DB, principal: Principal,
                       limit: int = Query(20, ge=1, le=50),
                       cursor: str | None = Query(None, max_length=512, pattern=r"^[A-Za-z0-9_-]+$")) -> dto.ThreadList:
    result = await requests.read_threads(db, principal.user_id, project_id, limit, cursor)
    await db.commit()
    return result


@router.post("/projects/{project_id}/threads", status_code=201, responses={200: {"model": dto.Thread}})
async def create_thread(project_id: UUID, body: dto.ThreadCreate, response: Response, db: DB,
                        principal: Principal, idempotency_key: UUID | None = Header(None)) -> dto.Thread:
    result, created = await threads.create_thread(db, principal.user_id, project_id, body, idempotency_key)
    result = await requests.read_thread(db, principal.user_id, result.id)
    await db.commit()
    response.status_code = 201 if created else 200
    return result


@router.get("/threads/{thread_id}")
async def get_thread(thread_id: UUID, db: DB, principal: Principal) -> dto.Thread:
    result = await requests.read_thread(db, principal.user_id, thread_id)
    await db.commit()
    return result


@router.patch("/threads/{thread_id}")
async def rename_thread(thread_id: UUID, body: dto.ThreadRename, db: DB, principal: Principal) -> dto.Thread:
    result = await requests.rename_thread(db, principal.user_id, thread_id, body.title)
    await db.commit()
    return result


@router.delete("/threads/{thread_id}", status_code=204)
async def remove_thread(thread_id: UUID, db: DB, principal: Principal) -> Response:
    await requests.remove_thread(db, principal.user_id, thread_id)
    await db.commit()
    return Response(status_code=204, headers={"Cache-Control": "private, no-store"})


@router.get("/threads/{thread_id}/messages")
async def list_messages(thread_id: UUID, request: Request, db: DB, principal: Principal,
                        limit: int = Query(50, ge=1, le=100),
                        before_seq: int | None = Query(None, ge=1, le=MAX_SEQUENCE),
                        after_seq: int | None = Query(None, ge=0, le=MAX_SEQUENCE)) -> dto.ThreadMessagesPage:
    result = await requests.list_messages(db, principal.user_id, thread_id, limit, before_seq, after_seq, graph_reader(request))
    await db.commit()
    return result


@router.post("/threads/{thread_id}/messages", responses={202: {"model": dto.MessageResult}})
async def submit(thread_id: UUID, body: dto.SubmitMessage, request: Request, response: Response, db: DB,
                 principal: Principal) -> dto.MessageResult:
    api = getattr(request.app.state, "copilot_api", None)
    if api is None:
        raise WebFailure(503, "temporarily_unavailable")
    uid = principal.user_id
    message_id, context, payload = await requests.prepared(db, uid, thread_id, body, api.reader)
    job_id = None
    if body.image is not None:
        job_id = await images.admit(db, message_id, context, payload)
        context = None
    await db.commit()
    if job_id is not None:
        await images.wake(job_id)
    if not await requests.execute_prepared(api, context, payload):
        await requests.abort_preclaim(db, message_id)
        await db.commit()
    result = await requests.execution_result(db, uid, message_id, api.reader)
    await db.commit()
    if result.state in {"queued", "running", "pending"}:
        response.status_code = 202
    if result.state in {"pending", "queued"}:
        response.headers["Retry-After"] = "2"
    return result


@router.post("/messages/{message_id}/cancel")
async def cancel_pending(message_id: UUID, request: Request, db: DB, principal: Principal) -> dto.MessageResult:
    result = await requests.cancel_pending(db, principal.user_id, message_id, graph_reader(request))
    await db.commit()
    return result


@router.get("/threads/{thread_id}/requests/{request_key}")
async def get_request(thread_id: UUID, request_key: dto.RequestKey, request: Request, db: DB,
                      principal: Principal) -> dto.MessageResult:
    message_id = await requests.resolve_key(db, principal.user_id, thread_id, request_key)
    result = await requests.execution_result(db, principal.user_id, message_id, graph_reader(request))
    await db.commit()
    return result


@router.get("/messages/{message_id}")
async def get_message(message_id: UUID, request: Request, db: DB, principal: Principal) -> dto.MessageResult:
    result = await requests.execution_result(db, principal.user_id, message_id, graph_reader(request))
    await db.commit()
    return result


@router.get("/messages/{message_id}/result")
async def get_result(message_id: UUID, request: Request, db: DB, principal: Principal) -> dict:
    result = await requests.execution_result(db, principal.user_id, message_id, graph_reader(request), result_only=True)
    await db.commit()
    return result


@router.get("/messages/{message_id}/artifacts/{artifact_id}", response_class=Response,
            responses={200: {"content": {"image/png": {"schema": {"type": "string", "format": "binary"}}}}})
async def image_artifact(message_id: UUID, artifact_id: str, db: DB, principal: Principal):
    path = await requests.authorized_image(db, principal.user_id, message_id, artifact_id)
    await db.commit()
    data = await run_in_threadpool(images.read_artifact, path)
    return Response(data, media_type="image/png", headers={"Cache-Control": "private, no-store"})


def mentor_runtime(request):
    api = getattr(request.app.state, "copilot_api", None)
    if api is None:
        raise WebFailure(503, "temporarily_unavailable")
    return api


@router.get("/messages/{message_id}/mentor")
async def get_explanation(message_id: UUID, request: Request, db: DB, principal: Principal) -> dto.MentorExplanationResult:
    return await project_mentor(db, principal.user_id, message_id, mentor_runtime(request), "saved")


@router.post("/messages/{message_id}/mentor")
async def explain(message_id: UUID, request: Request, db: DB, principal: Principal) -> dto.MentorExplanationResult:
    return await project_mentor(db, principal.user_id, message_id, mentor_runtime(request), "explain")


@router.get("/messages/{message_id}/mentor/questions")
async def mentor_history(message_id: UUID, request: Request, db: DB, principal: Principal,
                         limit: int = Query(50, ge=1, le=50)) -> dto.MentorHistoryResult:
    return await project_mentor(db, principal.user_id, message_id, mentor_runtime(request), "history", limit=limit)


@router.get("/messages/{message_id}/mentor/questions/{request_key}")
async def get_mentor_question(message_id: UUID, request_key: dto.RequestKey, request: Request,
                              db: DB, principal: Principal) -> dto.MentorAnswerResult:
    return await project_mentor(db, principal.user_id, message_id, mentor_runtime(request), "receipt", request_key=request_key)


@router.post("/messages/{message_id}/mentor/questions")
async def ask_mentor(message_id: UUID, body: dto.WorkspaceMentorQuestion, request: Request,
                     db: DB, principal: Principal) -> dto.MentorAnswerResult:
    return await project_mentor(db, principal.user_id, message_id, mentor_runtime(request), "question", question=body)


@router.get("/projects/{project_id}/telegram-origin")
async def telegram_origin_preview(project_id: UUID, db: DB, principal: Principal,
                                  source_public_id: str = Query(max_length=24)) -> TelegramOriginEligibility:
    result = await telegram_origins.preview(db, principal, project_id, source_public_id)
    await db.commit()
    return result


@router.post("/projects/{project_id}/telegram-origin")
async def attach_telegram_origin(project_id: UUID, body: TelegramOriginInput, db: DB,
                                 principal: Principal) -> TelegramOrigin:
    if body.confirm is not True:
        raise WebFailure(422, "invalid_request")
    result = await telegram_origins.attach(db, principal, project_id, body.source_public_id)
    await db.commit()
    return result
