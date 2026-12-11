# app/routers/tasks.py
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.telegram_admission import require_ready_profile
from app.security import authorize_legacy_request
from app.schemas import (
    TaskRead,
    TaskShort,
    TaskStartRequest,
    TaskAnswerRequest,
    TaskNeedInfoResponse,
    TaskDoneResponse,
)
from app.services.agent_registry import AgentRegistry
from app.services.task_history_service import TaskHistoryService
from app.services.task_pipeline import TaskPipelineService
from app.services.telegram_brand_selection import SelectedBrandContext
from app.services.user_service import UserService

router = APIRouter(prefix="/tasks", tags=["tasks"], dependencies=[Depends(authorize_legacy_request)])
task_pipeline = TaskPipelineService()


@router.get("/{task_id}", response_model=TaskRead)
async def get_task(task_id: int, session: AsyncSession = Depends(get_session)):
    task = await TaskHistoryService.get_task(session, task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    return task


@router.get("/by_user/{telegram_id}", response_model=list[TaskShort])
async def get_tasks_by_user(
    telegram_id: int,
    limit: int = Query(10, ge=1, le=50),
    session: AsyncSession = Depends(get_session),
):
    """
    История задач по конкретному юзеру (по telegram_id), последние N.
    """
    return await TaskHistoryService.get_recent_tasks_by_telegram_id(
        db_session=session,
        telegram_id=telegram_id,
        limit=limit,
    )


@router.post("/start", response_model=TaskNeedInfoResponse | TaskDoneResponse)
async def start_task(
    payload: TaskStartRequest,
    session: AsyncSession = Depends(get_session),
    brand_context: dict | SelectedBrandContext = Depends(require_ready_profile),
):
    if not AgentRegistry.is_supported(payload.agent_type):
        raise HTTPException(status_code=404, detail="Unknown agent type")

    user = await UserService.get_or_create(session, payload.user)
    response = await task_pipeline.start_task(
        db_session=session,
        agent_type=payload.agent_type,
        task_description=payload.task_description,
        answers=payload.answers or {},
        mode=payload.mode,
        request_id=uuid.uuid4().hex,
        user_id=str(payload.user.telegram_id) if payload.user else "anonymous",
        brand_context=brand_context,
    )

    return response


@router.post("/answer", response_model=TaskNeedInfoResponse | TaskDoneResponse)
async def answer_task(
    payload: TaskAnswerRequest,
    session: AsyncSession = Depends(get_session),
    brand_context: dict | SelectedBrandContext = Depends(require_ready_profile),
):
    session_data = await task_pipeline.get_session(session, payload.session_id)
    if not session_data:
        raise HTTPException(status_code=404, detail="Unknown session")
    current_reference = brand_context.reference if isinstance(brand_context, SelectedBrandContext) else None
    if session_data.web_brand_reference != current_reference:
        raise HTTPException(status_code=409, detail="web_brand_changed")

    response = await task_pipeline.answer(
        db_session=session,
        session_id=payload.session_id,
        key=payload.key,
        value=payload.value,
        brand_context=brand_context,
    )

    return response
