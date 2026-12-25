"""Owner-scoped, repeatable, read-only graph projections without execution/wakeups."""
from datetime import timezone

from pydantic import ValidationError
from sqlalchemy import select, text

from app.models import MarketingRun, User
from app.marketing_orchestrator.strategy import (
    calendar_layout, requested_calendar_weeks, requested_visual_brief, strategy_funnel_report, strategy_operating_schedule,
    strategy_resource_report,
)
from app.orchestration_runtime.contracts import WORKFLOW_TYPE
from app.orchestration_runtime.errors import RuntimeContractError
from app.services.workspace_execution import SCOPE_KEY
from . import api_contracts as dto
from .api_errors import CopilotAPIError, ProviderUnavailable
from .presentation import coverage_presentation, creator_brief_presentation, module_presentation


class GraphRunReader:
    def __init__(self, sessions, graph_service):
        self.sessions, self.graph = sessions, graph_service

    async def recent(self, telegram_id: int, *, limit=10, offset=0):
        if telegram_id is None:
            raise CopilotAPIError(404, "not_found")
        if not 1 <= limit <= 50 or not 0 <= offset <= 10000:
            raise CopilotAPIError(422, "invalid_request")
        async with self.sessions() as session, session.begin():
            await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
            # Project only public metadata, never load input/state/error or artifacts.
            rows = (await session.execute(select(
                MarketingRun.run_id, MarketingRun.status, MarketingRun.created_at, MarketingRun.updated_at,
            ).join(User).where(MarketingRun.workflow_type == WORKFLOW_TYPE,
                User.telegram_id == telegram_id, MarketingRun.input_json.has_key(SCOPE_KEY).is_not(True)).order_by(
                MarketingRun.created_at.desc(), MarketingRun.run_id.desc()).offset(offset).limit(limit + 1))).all()
            return dto.RunListResponse(items=[dto.RunSummary(
                run_id=row.run_id, status=dto.RunStatus(row.status.upper()),
                created_at=row.created_at.replace(tzinfo=timezone.utc),
                updated_at=row.updated_at.replace(tzinfo=timezone.utc),
            ) for row in rows[:limit]],
                next_offset=offset + limit if len(rows) > limit and offset + limit <= 10000 else None)

    async def get(self, telegram_id: int, run_id: str):
        if telegram_id is None:
            raise CopilotAPIError(404, "not_found")
        query = select(MarketingRun).join(User).where(User.telegram_id == telegram_id,
                                                     MarketingRun.input_json.has_key(SCOPE_KEY).is_not(True))
        return await self._get(query, run_id)

    async def get_for_owner(self, owner_id: int, run_id: str):
        """Read a graph for an internally verified owner.

        Channel adapters must authorize the source before delegation. This
        method checks core ownership; it grants no access to a project.
        """
        if owner_id is None:
            raise CopilotAPIError(404, "not_found")
        return await self._get(select(MarketingRun).where(MarketingRun.user_id == owner_id), run_id)

    async def _get(self, owner_query, run_id: str):
        async with self.sessions() as session, session.begin():
            # One committed snapshot prevents a worker's atomic completion from
            # being observed as mismatching Jobs/artifacts across SELECTs.
            await session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
            run = await session.scalar(owner_query.where(
                MarketingRun.run_id == run_id, MarketingRun.workflow_type == WORKFLOW_TYPE))
            if run is None:
                raise CopilotAPIError(404, "not_found")
            try:
                # Reuse exact persisted identity, dependency and full-claim gate
                # validation. These helpers only SELECT/evaluate; never lock/write.
                revision, plan = await self.graph._plan(session, run_id)
                jobs, accepted = await self.graph._graph_state(session, run_id, revision, plan)
                status = dto.RunStatus(run.status.upper())
                presentations = []
                for node in plan.nodes:
                    if node.node_id not in accepted:
                        continue
                    result = accepted[node.node_id]
                    brief = requested_visual_brief(node.context_packet)
                    if brief is None or brief[1]:
                        presentations.append(module_presentation(result,
                            calendar_layout=calendar_layout(node.context_packet),
                            calendar_weeks=requested_calendar_weeks(node.context_packet),
                            funnel_report=strategy_funnel_report(node.context_packet),
                            resource_report=strategy_resource_report(node.context_packet),
                            operating_schedule=strategy_operating_schedule(node.context_packet)))
                    if brief is not None:
                        presentations.append(creator_brief_presentation(result))
                coverage = coverage_presentation(run.state_json, {n.node_id: n.module_id for n in plan.nodes})
                limits = list(dict.fromkeys([*(coverage.limitations if coverage else []),
                    *(v for p in presentations for v in p.limitations)]))[:64]
                failure = None
                if status is dto.RunStatus.BLOCKED:
                    # Only explicitly allowlisted public meanings cross this boundary.
                    message = "Additional context or an accessible source is required."
                    if run.error == "external_observation_missing":
                        message = "No cited external observation was accepted for the requested market research."
                    failure = dto.PublicFailure(code="context_required", message=message,
                        actions=["Review the supplied context and sources, then submit a new request key."])
                elif status is dto.RunStatus.FAILED:
                    failure = dto.PublicFailure(code="result_unavailable", message="The request could not be completed.",
                        actions=["Contact support with the run ID or submit a new request key."])
                return dto.RunResponse(run_id=run_id, status=status,
                    strategy=next((p for p in presentations if isinstance(p, dto.Strategy)), None),
                    experiments=next((p for p in presentations if isinstance(p, dto.Experiments)), None),
                    details=[p for p in presentations if isinstance(p, (dto.Findings, dto.Post))],
                    evidence_coverage=coverage, limitations=limits, failure=failure)
            except (RuntimeContractError, ValidationError) as exc:
                # Invalid persisted contracts must not expose partially trusted data.
                raise ProviderUnavailable() from exc
