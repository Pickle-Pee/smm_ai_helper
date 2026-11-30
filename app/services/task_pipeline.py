from __future__ import annotations

import asyncio
import logging
import uuid
from time import monotonic
from typing import Any, Dict, Optional

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.services.agent_runner import AgentRunner
from app.services.task_completion_service import TaskCompletionService
from app.services.task_finalization_service import TaskFinalizationService, TaskFinalizationUnavailable
from app.services.clarification_service import ClarificationService
from app.services.qc_service import QCService
from app.services.task_image_service import TaskImageService
from app.services.task_router import TaskRouter
from app.services.task_session_service import TaskSessionService, TaskSessionState
from app.services.telegram_brand_selection import SelectedBrandContext, SelectionUnavailable, selected_brand_provider

logger = logging.getLogger(__name__)


class TaskPipelineService:
    """Coordinates the full multi-step task pipeline."""

    def __init__(self) -> None:
        self.task_router = TaskRouter()
        self.clarification_service = ClarificationService()
        self.agent_runner = AgentRunner()
        self.qc_service = QCService()
        self.task_image_service = TaskImageService()

    async def start_task(
        self,
        db_session: AsyncSession,
        agent_type: str,
        task_description: str,
        answers: Dict[str, Any],
        mode: str,
        request_id: str = "-",
        user_id: str = "anonymous",
        *,
        brand_context: Dict[str, Any] | SelectedBrandContext | None = None,
    ) -> Dict[str, Any]:
        session_state = TaskSessionState(
            session_id=uuid.uuid4().hex,
            agent_type=agent_type,
            task_description=task_description,
            mode=mode,
            answers=answers or {},
            request_id=request_id,
            user_id=user_id,
            web_brand_reference=brand_context.reference if isinstance(brand_context, SelectedBrandContext) else None,
        )
        await TaskSessionService.save(db_session, session_state)
        await db_session.commit()
        return await self._execute_session(db_session, session_state.session_id, brand_context=brand_context)

    async def answer(
        self,
        db_session: AsyncSession,
        session_id: str,
        key: str,
        value: str,
        *,
        brand_context: Dict[str, Any] | SelectedBrandContext | None = None,
    ) -> Dict[str, Any]:
        return await self._execute_session(db_session, session_id, answer=(key, value), brand_context=brand_context)

    async def _execute_session(self, db_session, session_id, answer=None, *, brand_context=None):
        timeout = settings.TASK_FINALIZATION_TIMEOUT_SECONDS
        lease_seconds = timeout + 30  # Cancellation/cleanup margin; no lease renewals.
        deadline = monotonic() + lease_seconds + 5
        while True:
            state = await TaskFinalizationService.acquire(db_session, session_id, lease_seconds, answer)
            if state is not None:
                break
            if monotonic() >= deadline:
                raise TaskFinalizationUnavailable("Task is still executing; retry this session")
            await asyncio.sleep(0.1)  # acquire committed; no connection/lock is held while waiting.
        reference = brand_context.reference if isinstance(brand_context, SelectedBrandContext) else None
        if state.completed_response is not None:
            if state.web_brand_reference != reference:
                raise SelectionUnavailable()
            return state.completed_response
        try:
            if state.web_brand_reference != reference:
                raise SelectionUnavailable()
            state.brand_context = brand_context.fields if isinstance(brand_context, SelectedBrandContext) else brand_context or {}
            # One execution attempt per request. A retry needs a new claim.
            with selected_brand_provider(int(state.user_id) if reference else None, reference):
                async with asyncio.timeout(timeout):
                    return await self._continue_session(db_session, state)
        except BaseException as exc:
            try:
                async with asyncio.timeout(5):
                    await db_session.rollback()
                    await TaskFinalizationService.release(db_session, state)
            except BaseException:
                # Process death or unavailable DB is recovered by lease expiry.
                logger.warning("task_claim_cleanup_failed", extra={"session_id": session_id})
            if isinstance(exc, TimeoutError):
                raise TaskFinalizationUnavailable("Task execution timed out; retry this session") from exc
            raise

    async def get_session(
        self,
        db_session: AsyncSession,
        session_id: str,
    ) -> Optional[TaskSessionState]:
        return await TaskSessionService.get(db_session, session_id)

    async def _continue_session(
        self,
        db_session: AsyncSession,
        session_state: TaskSessionState,
    ) -> Dict[str, Any]:
        await TaskFinalizationService.check_owned(db_session, session_state)
        decision, usage = await self.task_router.route(
            session_state.agent_type,
            session_state.task_description,
            session_state.generation_answers,
        )

        clarification_response = await self._handle_clarification(
            db_session=db_session,
            session_state=session_state,
            decision=decision,
        )
        if clarification_response:
            return clarification_response

        result = await self._run_agent_with_qc(
            db_session=db_session,
            session_state=session_state,
            decision=decision,
        )

        return await self._finalize_session(
            db_session=db_session,
            session_state=session_state,
            result=result,
            usage=usage,
        )

    async def _handle_clarification(
        self,
        db_session: AsyncSession,
        session_state: TaskSessionState,
        decision: Dict[str, Any],
    ) -> Dict[str, Any] | None:
        needs_clarification = decision.get("needs_clarification", False)
        max_questions = 6

        if not needs_clarification or session_state.questions_asked >= max_questions:
            return None

        remaining = max_questions - session_state.questions_asked
        next_questions = decision.get("next_questions") or []
        if next_questions:
            questions = next_questions
        else:
            await TaskFinalizationService.check_owned(db_session, session_state)
            questions = await self.clarification_service.generate_questions(
                session_state.task_description, session_state.generation_answers, remaining,
            )

        session_state.questions_asked += len(questions)
        await TaskFinalizationService.finish_clarification(db_session, session_state)

        return {
            "status": "need_info",
            "session_id": session_state.session_id,
            "questions": questions[:3],
        }

    async def _run_agent_with_qc(
        self,
        db_session: AsyncSession,
        session_state: TaskSessionState,
        decision: Dict[str, Any],
    ) -> Dict[str, Any]:
        model = decision["model"]
        max_output_tokens = int(decision["max_output_tokens"])

        await TaskFinalizationService.check_owned(db_session, session_state)
        result = await self.agent_runner.run(
            agent_type=session_state.agent_type,
            task_description=session_state.task_description,
            answers=session_state.generation_answers,
            model=model,
            max_output_tokens=max_output_tokens,
        )

        needs_qc = bool(decision.get("needs_qc", False)) or result.get("confidence") == "low"
        if not needs_qc:
            return result

        await TaskFinalizationService.check_owned(db_session, session_state)
        issues = await self.qc_service.find_issues(
            session_state.task_description,
            result["content"],
        )
        if not issues:
            return result

        await TaskFinalizationService.check_owned(db_session, session_state)
        revised_result = await self.agent_runner.run(
            agent_type=session_state.agent_type,
            task_description=session_state.task_description,
            answers=session_state.generation_answers,
            model=model,
            max_output_tokens=max_output_tokens,
            qc_issues=issues,
        )
        revised_result["warnings"] = (revised_result.get("warnings") or []) + issues
        return revised_result

    async def _finalize_session(
        self,
        db_session: AsyncSession,
        session_state: TaskSessionState,
        result: Dict[str, Any],
        usage: Dict[str, Any],
    ) -> Dict[str, Any]:
        await TaskFinalizationService.check_owned(db_session, session_state)
        image_payload = await self.task_image_service.generate_for_task_session(session_state)

        response = {
            "status": "done",
            "session_id": session_state.session_id,
            "result": result,
            "image": image_payload,
        }
        completed = await TaskCompletionService.complete(db_session, session_state, response)
        self._log_task_completed(session_state, usage)
        return completed

    @staticmethod
    def _log_task_completed(
        session_state: TaskSessionState,
        usage: Dict[str, Any],
    ) -> None:
        logger.info(
            "task_completed",
            extra={
                "request_id": session_state.request_id,
                "user_id": session_state.user_id,
                "agent_type": session_state.agent_type,
                "tokens": usage.get("total_tokens", "-") if usage else "-",
            },
        )
