"""Cross-channel archive projections, fenced by the live account link."""
import re
from pydantic import ValidationError
from sqlalchemy import select

from app.copilot_topics import FUNNEL_ASSUMPTIONS, FUNNEL_FORMULAS, finding_heading, funnel_value
from app.marketing_copilot.api_errors import CopilotAPIError
from app.marketing_copilot.api_contracts import DirectResponse, Findings, ModuleResponse, Post
from app.marketing_copilot.execution_store import RESPONSE
from app.marketing_copilot.mentor import COMPANION_TYPE, CaseMentorService
from app.marketing_copilot.mentor_contracts import MentorAnswer
from app.config import settings
from app.models import MarketingArtifact, MarketingRun, ProjectDiscussionTurn, ProjectSession, User
from app.services import account_linking, email_attachment, telegram_attachment
from app.services.brand_profile_service import BrandProfileService
from app.services.identity_service import IdentityService
from app.services.image_storage import resolve_telegram_image_path
from app.services.project_history_service import ProjectHistoryService, parse_public_id, source_brand_reference
from app.services.telegram_brand_selection import access as brand_access
from app.web_security import WebFailure
from app.web_telegram_archive_dto import ArchiveBrand, ArchiveConversation, ArchiveItem, ArchiveMessage, ArchivePage, ArchiveResult, ArchiveSection
from app.web_telegram_archive_dto import ArchiveDiscussion, ArchiveTurn
from app.workflows.presentation import render_artifact

STRATEGY_HEADINGS = {
    "strategic_diagnosis": "Стратегический диагноз",
    "main_growth_constraint": "Главное ограничение роста",
    "strategic_priorities": "Стратегические приоритеты",
    "trade_offs": "Компромиссы",
    "resource_priorities": "Приоритеты ресурсов",
    "strategic_bets": "Стратегические ставки",
    "roadmap": "План действий",
    "risks": "Риски",
    "decision_triggers": "Условия пересмотра решений",
}
WORKFLOW_HEADINGS = {
    "analysis": "Анализ конкурента",
    "creative": "Креативный пакет",
    "mentor": "Объяснение решения",
}


async def linked_actor(db, principal):
    if principal.session.proof_method != "email":
        raise WebFailure(409, "telegram_identity_required")
    first_actor = await telegram_attachment.archive_actor(db, principal.user_id)
    if first_actor is not None:
        return first_actor
    if settings.WEB_EMAIL_ATTACHMENT_ENABLED and await email_attachment.attached_email(db, principal.user_id):
        actor = await email_attachment.telegram_actor(db, principal.user_id)
        if actor is not None:
            return actor
    source = await account_linking.linked_telegram_source(db, principal.user_id)
    if source is None:
        raise WebFailure(409, "telegram_identity_required")
    return source[1]


async def page(db, principal, **filters):
    actor = await linked_actor(db, principal)
    scope = await brand_access(db, actor)
    proof = scope.proof_key if scope and scope.owner_id == principal.user_id else ""
    result = await ProjectHistoryService.recent_in_session(db, actor, archive_proof=proof, **filters)
    items = [
        ArchiveItem(**{name: item[name] for name in ArchiveItem.model_fields})
        for item in result["items"]
    ]
    return ArchivePage(items=items, next_offset=result["next_offset"])


async def _authorize_source_brand(db, principal, actor, kind, source):
    reference = source_brand_reference(kind, source)
    if reference is not None:
        scope = await brand_access(db, actor)
        if scope is None or scope.owner_id != principal.user_id or scope.proof_key != reference.get("proof_key"):
            raise WebFailure(404, "not_found")


async def authorized_conversation(db, actor, public_id, *, allow_legacy=True):
    history = ProjectHistoryService(None)
    try:
        kind, _ = parse_public_id(public_id)
        if kind != "conversation" and not (kind == "legacy" and allow_legacy):
            raise WebFailure(404, "not_found")
        _, source = await history.authorize(db, actor, public_id, lock=not db.info.get("recovery_read"))
    except CopilotAPIError as exc:
        raise WebFailure(exc.status, exc.code) from None
    return source


async def conversation(db, principal, public_id):
    actor = await linked_actor(db, principal)
    source = await authorized_conversation(db, actor, public_id)
    rows = await ProjectHistoryService.conversation_messages(db, source, limit=51)
    messages = [
        ArchiveMessage(role=row.role, text=row.text[:4000])
        for row in reversed(rows[:50]) if row.role in {"user", "assistant"}
    ]
    return ArchiveConversation(messages=messages, older_messages_omitted=len(rows) > 50)


def clean(value, limit=4000):
    if not isinstance(value, str):
        return None
    return value.strip()[:limit] or None


def string_list(value):
    if not isinstance(value, list):
        return []
    return [item for entry in value[:20] if (item := clean(entry, 500))]


async def brand(db, principal):
    actor = await linked_actor(db, principal)
    owner = await IdentityService.resolve_telegram_user_id(db, actor)
    profile = await BrandProfileService.get_by_user_id(db, owner) if owner is not None else None
    if profile is None:
        raise WebFailure(404, "not_found")
    return ArchiveBrand(
        brand_name=clean(profile.brand_name, 255), product_description=clean(profile.product_description),
        audience=clean(profile.audience), tone=clean(profile.tone),
        goals=string_list(profile.goals), channels=string_list(profile.channels),
    )


def module_section(result: Findings | Post):
    if isinstance(result, Post):
        return "Публикация", "\n\n".join((result.headline, result.body, result.cta))
    text = "\n\n".join(f"{finding_heading(row.topic)}\n{row.text}" for row in result.findings)
    return "Выводы анализа", text


FUNNEL_HEADING = "Расчёт по воронке"


def graph_sections(run, *, include_limitations=True):
    if run.strategy is not None:
        for key, heading in STRATEGY_HEADINGS.items():
            part = getattr(run.strategy, key)
            yield heading, "\n\n".join([part.text, *part.items, *part.numeric_context])
        if run.strategy.funnel_report:
            yield FUNNEL_HEADING, "\n".join(run.strategy.funnel_report)
    if run.experiments is not None:
        for index, experiment in enumerate(run.experiments.designs, start=1):
            yield f"Эксперимент {index}", "\n".join((
                experiment.hypothesis, experiment.target_metric, experiment.intervention,
                experiment.expected_signal, experiment.failure_condition,
                *experiment.minimum_required_inputs, *experiment.time_resource_constraints,
            ))
    for detail in run.details:
        yield module_section(detail)
    if include_limitations and run.limitations:
        yield "Ограничения", "\n".join(run.limitations)


def receipt_sections(source):
    try:
        stored = RESPONSE.validate_python((source.state_json or {})["response"])
    except (ValidationError, KeyError, TypeError):
        return []
    return copilot_sections(stored)


def copilot_sections(stored):
    if isinstance(stored, ModuleResponse):
        return [module_section(stored.result)]
    if isinstance(stored, DirectResponse):
        calc = stored.calculation
        if calc.calculation_type == "observed_metrics":
            return [("Расчёт", "\n".join(f"{key} — {value}" for key, value in calc.outputs.items()))]
        outputs = {"clicks": "Клики", "leads": "Лиды", "required_traffic": "Необходимый трафик", "required_budget": "Необходимый бюджет"}
        return [("Расчёт", "\n".join([FUNNEL_FORMULAS[calc.formula], *(
            f"{label} — {funnel_value(value)}" for key, label in outputs.items() if (value := getattr(calc.outputs, key)) is not None
        ), *(FUNNEL_ASSUMPTIONS.get(note, note) for note in calc.assumptions)]))]
    return []


async def _visible_result_source(db, principal, public_id):
    actor = await linked_actor(db, principal)
    history = ProjectHistoryService(None)
    try:
        kind, source = await history.authorize(db, actor, public_id, lock=not db.info.get("recovery_read"))
        await _authorize_source_brand(db, principal, actor, kind, source)
        view = history.projection(actor)
        if not await db.scalar(select(view.c.public_id).where(view.c.public_id == public_id)):
            raise WebFailure(404, "not_found")
    except CopilotAPIError as exc:
        raise WebFailure(exc.status, exc.code) from None
    return actor, kind, source


async def _workflow_archive(db, source):
    rows = (await db.scalars(select(MarketingArtifact).where(MarketingArtifact.run_id == source.run_id))).all()
    artifacts = ProjectHistoryService._workflow_artifacts(rows, source.run_id)
    if "creative" not in artifacts:
        return artifacts, []
    # Select the same row as the accepted workflow projection.
    creative = {row.artifact_key: row for row in rows}["creative"].payload_json
    refs = creative.get("images")
    if not isinstance(refs, list):
        return artifacts, []
    ids = list(dict.fromkeys(
        ref["image_id"] for ref in refs[:3] if isinstance(ref, dict)
        and isinstance(ref.get("image_id"), str) and re.fullmatch(r"[a-f0-9]{32}", ref["image_id"])
    ))
    return artifacts, ids


async def image_path(db, principal, public_id, image_id):
    actor, kind, source = await _visible_result_source(db, principal, public_id)
    if kind == "workflow":
        _, ids = await _workflow_archive(db, source)
        if image_id in ids and (path := resolve_telegram_image_path(image_id, str(actor))) is not None:
            return path
    raise WebFailure(404, "not_found")


async def result(db, principal, public_id, graph_reader):
    _, kind, source = await _visible_result_source(db, principal, public_id)
    image_ids = []
    try:
        if kind == "task" and source.status == "done" and isinstance(source.result, dict):
            sections = [("Результат задачи", source.result.get("content"))]
        elif kind == "workflow":
            artifacts, image_ids = await _workflow_archive(db, source)
            sections = [
                (WORKFLOW_HEADINGS[step], render_artifact({**artifact, "evidence": []}))
                for step, artifact in artifacts.items()
            ]
        elif kind == "graph":
            if graph_reader is None:
                raise WebFailure(503, "temporarily_unavailable")
            sections = graph_sections(await graph_reader.get_for_owner(source.user_id, source.run_id))
        elif kind == "receipt":
            sections = receipt_sections(source)
        else:
            sections = []
    except CopilotAPIError as exc:
        raise WebFailure(exc.status, exc.code) from None
    visible = [ArchiveSection(heading=heading, text=text) for heading, value in sections if (text := clean(value))]
    if not visible:
        raise WebFailure(404, "not_found")
    return ArchiveResult(sections=visible[:20], image_ids=image_ids)


def mentor_turn(value, source_run_id):
    try:
        question = clean(value["request"]["question"])
        answer = MentorAnswer.model_validate(value["value"])
        if answer.run_id != source_run_id:
            return None
        reply = clean("\n\n".join(answer.paragraphs))
    except (ValidationError, KeyError, TypeError):
        return None
    return ArchiveTurn(question=question or "", reply=reply or "")


async def discussion(db, principal, public_id, *, limit, offset):
    actor = await linked_actor(db, principal)
    try:
        kind, source = await ProjectHistoryService(None).authorize(db, actor, public_id, lock=not db.info.get("recovery_read"))
        await _authorize_source_brand(db, principal, actor, kind, source)
    except CopilotAPIError as exc:
        raise WebFailure(exc.status, exc.code) from None
    if kind == "graph":
        query = select(MarketingArtifact.payload_json).join(
            MarketingRun, MarketingRun.run_id == MarketingArtifact.run_id,
        ).where(
            MarketingRun.run_id == CaseMentorService.companion_id(source.run_id),
            MarketingRun.user_id == source.user_id, MarketingRun.workflow_type == COMPANION_TYPE,
            MarketingRun.input_json["source_run_id"].astext == source.run_id,
            MarketingArtifact.artifact_type == "case_mentor_answer.v1",
        ).order_by(MarketingArtifact.id.desc())
        rows = (await db.scalars(query.offset(offset).limit(limit + 1))).all()
        turns = [turn for value in reversed(rows[:limit]) if (turn := mentor_turn(value, source.run_id)) is not None]
    elif kind in {"workflow", "task", "conversation"}:
        source_id = {"workflow": "run_id", "task": "id", "conversation": "user_id"}[kind]
        query = select(ProjectDiscussionTurn.question, ProjectDiscussionTurn.reply).join(
            ProjectSession, ProjectSession.session_id == ProjectDiscussionTurn.session_id,
        ).join(User, User.id == ProjectSession.owner_id).where(
            User.telegram_id == actor, ProjectSession.public_id == public_id,
            ProjectSession.source_type == kind, ProjectSession.source_id == str(getattr(source, source_id)),
            ProjectDiscussionTurn.actor_id == actor, ProjectDiscussionTurn.status == "completed",
        ).order_by(ProjectDiscussionTurn.created_at.desc(), ProjectDiscussionTurn.turn_id.desc())
        rows = (await db.execute(query.offset(offset).limit(limit + 1))).all()
        turns = [ArchiveTurn(question=row.question[:4000], reply=row.reply[:4000]) for row in reversed(rows[:limit])]
    else:
        raise WebFailure(404, "not_found")
    following = offset + limit if len(rows) > limit and offset + limit <= 10000 else None
    return ArchiveDiscussion(turns=turns, next_offset=following)
