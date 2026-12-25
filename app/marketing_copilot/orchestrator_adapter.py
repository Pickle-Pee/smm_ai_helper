"""Adapt proposals to existing planning contracts without invoking the planner."""
from dataclasses import astuple, replace
import re

from app.marketing_orchestrator import (
    AuthorizedContextFact, PlanningContext, PlanningInputKey, RequestInterpretation, Sensitivity,
)
from app.module_registry import ModuleId
from app.marketing_orchestrator.strategy import (
    explicit_audience_message_count, explicit_audience_segment_count, explicit_channel_count, explicit_creator_deliverables, explicit_hypothesis_count,
    explicitly_requests_lead_definition, parse_calendar_weeks, public_copy_task, requested_measurement_clause,
)
from app.marketing_tools.actual_funnel import analyze_actual_funnel, comparable_weekday_checks, dialogue_payment_report
from app.marketing_tools.requested_funnel import requested_cohorts, strategy_report
from app.marketing_tools.business_quantity import item_count, quoted_prices
from app.marketing_tools.calendar_plan import resolve_calendar
from app.marketing_tools.strategy_resources import StrategyScheduleTerms, pilot_schedule, strategy_resource_limits

from .channel_scope import explicit_channel_scope, needs_channel_choice
from .execution_policy import publication_calendar
from .contracts import CopilotContractError, ExecutionDecision, ExecutionMode
from .strategy_evidence import ResolvedStrategyEvidence


_ADS = re.compile(
    r"\b(один|одно|два|две|три|четыре|пять|шесть|семь|восемь|девять|десять|one|two|three|four|five|six|\d+)\s+"
    r"(?:(?:отдельн\w*|разн\w*|готов\w*|вариант\w*|separate|distinct|complete)\s+)*"
    r"(?:(?:рекламн\w* )?объявлени[еяй]|рекламн\w* текст\w*|ads?|advertisements?)\b", re.I)
_FIELD = re.compile(r"\b(заголов\w*|headline|основной текст|текст|body|cta|призыв(?: к действию)?)\s*[:—-]?\s*$", re.I)
_USP = re.compile(r"\b(\d+|один|два|три|четыре|пять|шесть)\s+(?:вариант\w*\s+)?(?:позиционирования и )?УТП\b", re.I)


class UnclearOutput(ValueError):
    """Ask before dispatch when a bounded output cannot be represented."""


def _count(matches, maximum, label):
    values = {item_count(m[1]) if len(m[1]) < 20 else None for m in matches}
    if not values:
        return None
    if len(values) != 1 or None in values or max(values) > maximum:
        raise UnclearOutput(f"Уточните количество {label} от 1 до {maximum}.")
    return values.pop()


_CTA = re.compile(r'\b(?:cta|призыв(?:ом)?(?: к действию)?|(?:точной )?фразой|end with)\s*[:—-]?\s*'
                  r'[«“„"]([^»”“"\n]{1,300})[»”“"]', re.I)
_COPY_BOUND = re.compile(
    r"\b(?:до|не более(?: чем)?|at most|up to)\s+([1-9]\d{0,3})\s+(слов\w*|знак\w*|символ\w*|words?|characters?)\b", re.I)


def _requests(pattern, message):
    masked = re.sub(r'«[^»]*»|"[^"\n]*"|“[^”]*”', " ", message)
    for clause in re.split(r"[.!?;\n]|,\s*(?=(?:теперь|сейчас|напиши|предложи)\b)", masked, flags=re.I):
        if re.search(r"\b(?:ранее|прежде|раньше|уже|был[ои]|история|пример|previously|previous)\b", clause, re.I):
            continue
        for match in pattern.finditer(clause):
            if not re.search(r"\b(?:не(?:\s+\w+)?|без|вместо|not|without)\s*$", clause[:match.start()], re.I):
                yield match


def _copy_requirements(message, *, variants=None):
    count = _count(_requests(_ADS, message), 5, "объявлений") or variants
    calls = {match[1].strip() for match in _CTA.finditer(message) if match[1].strip()}
    requirements = {}
    if count:
        requirements["ad_count"] = count
        if re.search(r"\b(?:перв\w* (?:текст )?для|втор\w* для|(?:разн\w*|двух|тр[её]х|[23]) (?:сегмент\w*|аудитори\w*)"
                     r"|для\s+[^.!?\n]{1,180}?(?:\s+и|[,;])\s+отдельно\s+для"
                     r"|for\s+[^.!?\n]{1,180}?(?:\s+and|[,;])\s+separately\s+for"
                     r"|first for|second for|segments|audiences)\b", message, re.I):
            requirements["distinct_audiences"] = True
        explicit_groups = re.search(r"\b(двух|тр[её]х|[23]) (?:разн\w* )?(?:аудитори\w*|сегмент\w*)", message, re.I)
        if explicit_groups and count != (2 if explicit_groups[1].casefold() in {"двух", "2"} else 3):
            raise UnclearOutput("Уточните, сколько объявлений подготовить для каждой аудитории.")
        if count > 3 and not re.search(r"\b(?:разн\w*|отдельно для|различн\w*)\b", message, re.I):
            requirements.pop("distinct_audiences", None)
        prices = quoted_prices(message, explicit=True)
        if len(prices) == 1 and not re.search(
                r"\b(?:без цен\w*|не (?:указывай|добавляй|упоминай)\w* цен\w*|no prices?)\b", message, re.I):
            requirements["price"] = prices.pop()
    if len(calls) == 1:
        requirements["cta"] = calls.pop()
    for match in _COPY_BOUND.finditer(message):
        unit = "max_words" if match[2].casefold().startswith(("слов", "word")) else "max_characters"
        if field := _FIELD.search(message[:match.start()]):
            name = field[1].casefold()
            prefix = ("headline" if name.startswith(("заголов", "headline")) else
                      "cta" if name.startswith(("cta", "призыв")) else "body")
            unit = prefix + "_" + unit
        requirements[unit] = min(requirements.get(unit, 10000), int(match[1]))
    if len(calls) > 1:
        raise UnclearOutput("Укажите один итоговый призыв для каждого объявления.")
    if re.search(r"\b(?:с (?:обязательным )?(?:cta|призывом)|добавь (?:cta|призыв))\b", message, re.I):
        requirements["require_cta"] = True
    if re.search(r"\b(?:без (?:cta|призыва)|no cta)\b", message, re.I):
        if "cta" in requirements or requirements.get("require_cta"):
            raise UnclearOutput("Нужен ли призыв к действию?")
        requirements["cta"] = ""
    if not requirements:
        return ()
    return (AuthorizedContextFact("request.copy.format", "creator_copy_format", requirements,
            source="Output shape and exact text requested by the user", module_relevance=frozenset({ModuleId.CREATOR})),)


def explicit_calendar_weeks(intent, message=""):
    """Use the current request. Semantic-only callers need a matching literal quote."""
    if message:
        calendar = resolve_calendar(message)
        return calendar.weeks if calendar else None
    weeks = parse_calendar_weeks(intent.calendar_horizon)
    return weeks if weeks == parse_calendar_weeks(intent.requested_output) else None


def _brief_limits(context, message, limits):
    """Keep complete owner-supplied scope in the existing bounded strategy report."""
    fields = {fact.label: fact.value for fact in context.project_context
              if fact.authorized and fact.sensitivity is not Sensitivity.SECRET
              and fact.source == "CURRENT_REQUEST:Authenticated request business input; not independently verified"
              and isinstance(fact.value, str)}
    lines = []
    prior = limits[-1] + " " if len(limits) == 4 else ""
    for label, key in (("География", "geography"), ("Цель", "business_goal"),
                       ("Бюджет", "economics"), ("Ограничения", "economics")):
        values = re.findall(rf"^{label}:[ \t]*(.*)$", message, re.M | re.I)
        if len(values) != 1 or key not in fields:
            continue
        value = values[0].strip()
        # A combined economics field may contain historical metrics before the
        # constraints. Never report a partial sentence or a truncated number.
        if not value or len(value) > 400:
            continue
        if label == "Бюджет":
            # The structured economics field starts with the current budget.
            # Do not match a historical amount or a prefix missing its period.
            if fields[key] != value:
                remainder = []
                for other in ("Исходные метрики", "Ограничения"):
                    matches = re.findall(rf"^{other}:[ \t]*(.*)$", message, re.M | re.I)
                    if len(matches) == 1:
                        remainder.append(matches[0].strip())
                if fields[key] != " ".join((value, *remainder)):
                    continue
        elif key == "economics":
            if fields[key] != value and not fields[key].endswith(". " + value):
                continue
        elif fields[key] != value:
            continue
        # Do not let a long field displace complete shorter fields or
        # any previously calculated operating limits.
        line = f"{label}: {value}"
        if len(prior + "Из брифа. " + " ".join((*lines, line))) <= 800:
            lines.append(line)
    if not lines:
        return limits
    return (*limits[:3], prior + "Из брифа. " + " ".join(lines))


class OrchestratorAdapter:
    def adapt(self, decision: ExecutionDecision, context: PlanningContext, *,
              message: str = "", strategy_evidence: ResolvedStrategyEvidence | None = None
              ) -> tuple[RequestInterpretation, PlanningContext]:
        if type(decision) is not ExecutionDecision or type(context) is not PlanningContext:
            raise CopilotContractError("Adapter requires ExecutionDecision and resolved PlanningContext")
        decision = ExecutionDecision.model_validate(decision)
        if decision.mode not in {ExecutionMode.SINGLE_MODULE, ExecutionMode.WORKFLOW}:
            raise CopilotContractError("Conversation/direct-tool proposals do not have an Orchestrator selector")
        intent = decision.intent
        constraints = (*intent.constraints, *context.constraints)
        assumptions = context.assumptions
        business_goal = intent.business_goal
        if business_goal is None:
            scenario = decision.scenario_key or "explicit_single_module_v1"
            # Strategy's required goal consumer also permits module-scoped input.
            goal_module = ModuleId.VIRTUAL_CMO if scenario == "strategy_builder_v1" else decision.module_id
            # Resolution already owns layer precedence and presence masks. Carry
            # only an existing typed goal verbatim; labels/excerpts in other slots
            # and decision_goal are not permission to infer a commercial objective.
            business_goal = next((
                fact.value for fact in (*context.project_context, *context.known_facts)
                if fact.input_key is PlanningInputKey.BUSINESS_GOAL
                and fact.authorized and fact.sensitivity is not Sensitivity.SECRET
                and fact.source and type(fact.value) is str and fact.value.strip()
                and (scenario in fact.scenario_relevance or goal_module in fact.module_relevance)
            ), None)
        if business_goal is None:
            # Legacy interpretation requires non-empty business_goal; preserve absence
            # explicitly instead of fabricating a commercial objective.
            business_goal = "UNSPECIFIED"
            assumptions += ("Business goal was not supplied; no business objective is inferred.",)
        if intent.external_evidence_required:
            constraints += ("External evidence is required; supplied references are not verified evidence.",)
        if intent.provided_urls or intent.source_references:
            # References remain in decision.intent until a caller resolves/authorizes
            # them. Do not promote arbitrary reference text to facts or instructions.
            constraints += ("Request references require caller resolution and authorization before use as evidence.",)
        strategy = decision.scenario_key == "strategy_builder_v1"
        funnel_report = ()
        if strategy:
            funnel_report = comparable_weekday_checks(message)
            cohorts = requested_cohorts(message)
            if cohorts is not None:
                funnel_report += strategy_report(cohorts, message)
                intent = intent.model_copy(update={"actual_funnel": cohorts[0].source if len(cohorts) == 1 else None})
            elif intent.funnel_metrics:
                funnel_report += tuple(analyze_actual_funnel(intent.actual_funnel, dict.fromkeys(intent.funnel_metrics)))
            elif not funnel_report:
                funnel_report = dialogue_payment_report(message)
        calendar = resolve_calendar(message) if strategy and message else None
        cadence = None
        if strategy and publication_calendar(message):
            if not calendar or calendar.unit != "week" or calendar.detail == "daily":
                raise UnclearOutput("Укажите длительность календаря публикаций в неделях и частоту в неделю.")
            frequency = re.sub(r"\bдважды\b", "два раза", message, flags=re.I)
            frequency = re.sub(r"\bтрижды\b", "три раза", frequency, flags=re.I)
            cadence = _count(re.finditer(
                r"\b(\d+|один|одна|два|две|три|четыре|пять|шесть|семь)\s+(?:пост\w*|публикаци\w*|раз\w*)"
                r"\s*(?:(?:в\s+|каждую\s+|/\s*)недел\w*|еженедельно)\b", frequency, re.I), 3,
                "публикаций в неделю") or 1
            if re.search(r"\b(?:без времени|нет времени|ноль часов|0 часов)\b", message, re.I):
                raise UnclearOutput("Сколько времени можно выделить на публикации?")
            calendar = replace(calendar, detail="weekly")
        weeks = calendar.weeks if calendar else (explicit_calendar_weeks(intent) if strategy and not message else None)
        limits = ()
        requirements = ()
        schedule = ()
        requested_output = intent.requested_output
        if calendar and calendar.detail == "weekly":
            measurement = requested_measurement_clause(message)
            if measurement and measurement not in requested_output:
                requested_output += "\n" + measurement
        if strategy and strategy_evidence is not None:
            strategy_evidence = replace(strategy_evidence, resources=replace(
                strategy_evidence.resources, calendar_weeks=weeks))
            limits = strategy_evidence.report(intent.actual_funnel)
            requirements = tuple(dict.fromkeys(deliverable.kind for deliverable in strategy_evidence.deliverables))
            budget = strategy_evidence.resources.budget
            if budget is not None and budget[0] == 0:
                # A zero allocation is already reported. Do not instruct the
                # strategist to choose paid uses or create paid stages.
                requirements = tuple(kind for kind in requirements if kind != "budget_allocation")
                constraints += ("Платное продвижение исключено. Используйте только бесплатные действия.",)
            elif strategy_evidence.resources.unsupported_schedule_currency:
                requirements = tuple(kind for kind in requirements if kind != "budget_allocation")
                constraints += ("Сохраните исходный бюджет. Не распределяйте суммы и не меняйте валюту.",)
            excerpts = tuple(dict.fromkeys(item.source for item in strategy_evidence.deliverables))
            if excerpts:
                requested_output += "\nExplicit user deliverables:\n" + "\n".join(excerpts)
            if limits:
                requirements = ("resources", *requirements)
            schedule_terms = astuple(strategy_evidence.schedule(intent.actual_funnel, requirements))
            if any(value is not None for value in schedule_terms):
                schedule = schedule_terms
        elif strategy:
            limits = strategy_resource_limits(message, calendar_weeks=weeks, actual_funnel=intent.actual_funnel)
        if strategy:
            if count := explicit_channel_count(message):
                terms = StrategyScheduleTerms(*schedule)
                if terms.pilot_channels is None:
                    schedule = astuple(replace(terms, pilot_channels=count))
                    if "channel_pilot" not in requirements:
                        requirements = (*requirements, "channel_pilot")
            reported = _brief_limits(context, message, limits)
            if reported != limits and "resources" not in requirements:
                requirements = ("resources", *requirements)
            limits = reported
            # A total for a finite pilot is not a recurring weekly allowance.
            # Only use a complete owner budget that survived structured brief matching.
            if count and not (strategy_evidence and (strategy_evidence.fixed_split
                    or strategy_evidence.resources.included_reserve is not None)):
                try:
                    terms, note = pilot_schedule(message, limits, StrategyScheduleTerms(*schedule))
                except ValueError as exc:
                    raise UnclearOutput(str(exc)) from exc
                if note:
                    schedule = astuple(terms)
                    limits = (*limits[:-1], limits[-1] + " " + note)
        introductory_message, variants, brief = explicit_creator_deliverables(message) if strategy else (False, None, None)
        copy_task = public_copy_task(message) if strategy else None
        audience_messages = explicit_audience_message_count(message) if strategy else None
        ads = ()
        if strategy and not audience_messages and (variants or any(_requests(_ADS, message))):
            ads = _copy_requirements(message, variants=variants)
            copy_task = copy_task or message.splitlines()[0][:1000]
        interpretation = RequestInterpretation(
            requested_output=requested_output, decision_goal=intent.decision_goal,
            business_goal=business_goal, intent=intent.kind.value, object=intent.subject,
            depth=decision.mode.value, mode="PLANNING_ONLY", constraints=constraints,
            requested_module=decision.module_id, scenario_key=decision.scenario_key,
            public_copy_task=copy_task,
            ready_post_requested=strategy and (intent.ready_post_requested or introductory_message or bool(copy_task)),
            post_variant_count=variants if audience_messages is None else None, visual_brief=brief,
            calendar_weeks=weeks, calendar_layout=astuple(calendar) if calendar else None, resource_limits=limits, strategy_requirements=requirements,
            strategy_schedule=schedule,
            funnel_report=funnel_report,
            forward_requested_deliverables=(decision.scenario_key == "strategy_builder_v1" and bool(message.strip())),
            audience_message_count=audience_messages,
            hypothesis_count=explicit_hypothesis_count(message) if strategy else None,
            audience_segment_count=explicit_audience_segment_count(message) if strategy else None,
            qualified_lead_definition_requested=(decision.scenario_key == "strategy_builder_v1"
                                                 and explicitly_requests_lead_definition(message)),
        )
        extra_facts = _copy_requirements(message) if decision.module_id is ModuleId.CREATOR else ads
        if strategy and audience_messages and re.search(r"[а-яё]", message, re.I) and not re.search(
                r"\b(?:английск\w*|english)\b", message, re.I):
            extra_facts += (AuthorizedContextFact("request.copy.language", "publication_language", "ru",
                source="Language of the requested audience messages", module_relevance=frozenset({ModuleId.CREATOR})),)
        if cadence:
            calls = {m[1].strip() for m in _CTA.finditer(message)}
            if len(calls) > 1:
                raise UnclearOutput("Какой призыв использовать в календаре?")
            publication = {"per_week": cadence, "exact_cta": next(iter(calls), None)}
            extra_facts += (AuthorizedContextFact("request.calendar.publications", "publication_schedule", publication,
                source="Publication rows per week", module_relevance=frozenset({ModuleId.VIRTUAL_CMO})),)
        if (strategy or decision.module_id is ModuleId.POSITIONING) and (count := _count(_requests(_USP, message), 3, "УТП")):
            extra_facts += (AuthorizedContextFact("request.usp.count", "usp_count", count,
                source="Explicit requested USP count", module_relevance=frozenset({ModuleId.POSITIONING})),)
        if strategy and (channels := explicit_channel_scope(message, clarify=True)):
            if cadence and needs_channel_choice(channels):
                raise UnclearOutput("Какие площадки можно использовать для публикаций?")
            # An optional owner restriction, never a new required slot or URL role.
            extra_facts += (AuthorizedContextFact("request.strategy.channels", "channel_scope", channels,
                source="Explicit channel restriction in the current request",
                module_relevance=frozenset({ModuleId.VIRTUAL_CMO, ModuleId.CREATOR})),)
        resolved = PlanningContext(
            project_context=(*context.project_context, *extra_facts), known_facts=context.known_facts,
            upstream_findings=context.upstream_findings, assumptions=assumptions,
            constraints=constraints, available_tools=context.available_tools,
        )
        return interpretation, resolved
