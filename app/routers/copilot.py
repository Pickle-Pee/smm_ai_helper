"""Authenticated, versioned HTTP binding; application work lives in services."""
from typing import Annotated
import logging

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from sqlalchemy.exc import SQLAlchemyError

from app.telegram_admission import require_ready_profile
from app.security import require_actor
from app.marketing_copilot.api_contracts import ExecuteRequest, ExecuteResponse, RunResponse, RunListResponse, StartedResponse, ErrorResponse
from app.marketing_copilot.api_errors import CopilotAPIError
from app.marketing_copilot.mentor import MentorAnswerRejected
from app.marketing_copilot.mentor_contracts import MentorExplanation, MentorQuestion, MentorAnswer, CaseFeedback, SavedFeedback, MentorHistory
from app.marketing_copilot.production import build_production_copilot_api
from app.services.telegram_brand_selection import SelectedBrandContext, SelectionUnavailable

log = logging.getLogger(__name__)


class CopilotRoute(APIRoute):
    error_model = ErrorResponse

    def get_route_handler(self):
        handler = super().get_route_handler()
        async def safe_handler(request):
            try:
                return await handler(request)
            except RequestValidationError:
                # FastAPI's default validation response echoes input values.
                return JSONResponse(status_code=422, content=self.error_model(code="invalid_request").model_dump(mode="json"))
            except CopilotAPIError as exc:
                return JSONResponse(status_code=exc.status, content=self.error_model(
                    code=exc.code, owned_site=exc.owned_site).model_dump(mode="json"))
            except SQLAlchemyError as exc:
                # A database failure is never a successful start. SQL errors can
                # contain bound user context: keep them out of ASGI tracebacks.
                log.error("Copilot database unavailable error_type=%s", type(exc).__name__)
                return JSONResponse(status_code=503, content=self.error_model(
                    code="temporarily_unavailable").model_dump(mode="json"))
            except SelectionUnavailable:
                raise HTTPException(409, "web_brand_changed") from None
            except HTTPException:
                raise
            except Exception as exc:
                # Keep the programming-error 500 boundary without allowing an
                # ASGI traceback to print bound input or chained provider data.
                log.error("Copilot request failed error_type=%s", type(exc).__name__)
                return JSONResponse(status_code=500, content=self.error_model(
                    code="temporarily_unavailable").model_dump(mode="json"))
        return safe_handler


router = APIRouter(prefix="/copilot", tags=["copilot-v1"], route_class=CopilotRoute,
    responses={status: {"model": ErrorResponse} for status in (404, 409, 422, 500, 503)})


def service(request: Request):
    return request.app.state.copilot_api


def start_copilot_api(app):
    app.state.copilot_api = build_production_copilot_api()


async def close_copilot_api(app):
    await app.state.copilot_api.close()


@router.post("/execute", response_model=ExecuteResponse, responses={202: {"model": StartedResponse}})
async def execute(payload: ExecuteRequest, response: Response, actor: int = Depends(require_actor),
                  brand=Depends(require_ready_profile), api=Depends(service)):
    options = {"selected": brand} if isinstance(brand, SelectedBrandContext) else {}
    result = await api.execute(actor, payload, **options)
    if isinstance(result, StartedResponse):
        response.status_code = 202
    return result


@router.get("/executions/{request_key}", response_model=ExecuteResponse)
async def saved_execution(request_key: Annotated[str, Path(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")],
                          actor: int = Depends(require_actor), api=Depends(service)):
    return await api.saved_execution(actor, request_key)


@router.get("/runs", response_model=RunListResponse)
async def recent_runs(limit: Annotated[int, Query(ge=1, le=50)] = 10,
                      offset: Annotated[int, Query(ge=0, le=10000)] = 0,
                      actor: int = Depends(require_actor), api=Depends(service)):
    return await api.reader.recent(actor, limit=limit, offset=offset)


@router.get("/runs/{run_id}", response_model=RunResponse)
async def get_run(run_id: Annotated[str, Path(pattern=r"^[0-9a-f]{64}$", max_length=64)],
                  actor: int = Depends(require_actor), api=Depends(service)):
    return await api.reader.get(actor, run_id)


@router.post("/runs/{run_id}/mentor", response_model=MentorExplanation, dependencies=[Depends(require_ready_profile)])
async def explain_run(run_id: Annotated[str, Path(pattern=r"^[0-9a-f]{64}$", max_length=64)],
                      actor: int = Depends(require_actor), api=Depends(service)):
    return await api.mentor.explain(actor, run_id)


@router.get("/runs/{run_id}/mentor", response_model=MentorExplanation)
async def saved_explanation(run_id: Annotated[str, Path(pattern=r"^[0-9a-f]{64}$", max_length=64)],
                            actor: int = Depends(require_actor), api=Depends(service)):
    return await api.mentor.get(actor, run_id)


@router.post("/runs/{run_id}/mentor/questions", response_model=MentorAnswer, dependencies=[Depends(require_ready_profile)])
async def question_run(run_id: Annotated[str, Path(pattern=r"^[0-9a-f]{64}$", max_length=64)], payload: MentorQuestion,
                       actor: int = Depends(require_actor), api=Depends(service)):
    try:
        return await api.mentor.question(actor, run_id, payload)
    except MentorAnswerRejected:
        raise CopilotAPIError(503, "execution_invalid") from None


@router.get("/runs/{run_id}/mentor/questions", response_model=MentorHistory)
async def mentor_history(run_id: Annotated[str, Path(pattern=r"^[0-9a-f]{64}$", max_length=64)],
                         limit: Annotated[int, Query(ge=1, le=50)] = 50,
                         actor: int = Depends(require_actor), api=Depends(service)):
    return await api.mentor.history(actor, run_id, limit=limit)


@router.post("/runs/{run_id}/mentor/feedback", response_model=SavedFeedback)
async def feedback_run(run_id: Annotated[str, Path(pattern=r"^[0-9a-f]{64}$", max_length=64)], payload: CaseFeedback,
                       actor: int = Depends(require_actor), api=Depends(service)):
    return await api.mentor.feedback(actor, run_id, payload)
