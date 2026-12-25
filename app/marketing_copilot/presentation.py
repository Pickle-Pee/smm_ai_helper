"""Deterministic public projections of fully accepted results; no model calls."""
import re
from urllib.parse import urlsplit, urlunsplit

from app.marketing_orchestrator.strategy import LEAD_DEFINITION_MISSING, WEEKLY_MEASUREMENT_MISSING
from app.marketing_tools.observed_metrics import ObservedMetrics
from app.marketing_tools.financial_metrics import QUESTIONS
from app.module_execution.executors.common import plain
from app.module_execution.executors.creator import CreatorExecutor
from app.module_execution.executors.claim_support import strategy_claim
from app.module_execution.executors.schemas import CompetitorOutput, PositioningOutput, CreatorOutput
from app.module_execution.executors.intelligence_schemas import CalendarStrategyOutput, MarketOutput, StrategyOutput, ExperimentsOutput
from app.module_execution.executors.market_analysis import market_observation_sources
from app.module_registry import ModuleId
from app.product_context.contracts import KnowledgeKind
from app.product_context.projection import PRODUCT_TRUTH_FIELDS
from app.services.safe_http import validate_url, UnsafeURL
from . import api_contracts as dto
from .market_request import sample_calculations

SCHEMAS = {ModuleId.COMPETITOR_ANALYSIS: CompetitorOutput, ModuleId.POSITIONING: PositioningOutput,
    ModuleId.CREATOR: CreatorOutput, ModuleId.MARKET_ANALYSIS: MarketOutput,
    ModuleId.VIRTUAL_CMO: StrategyOutput, ModuleId.EXPERIMENTS: ExperimentsOutput}


_BUSINESS_QUESTIONS = {
    **QUESTIONS,
    "one_competitor_url": "Для этого анализа выберите одного конкурента и пришлите одну ссылку на его страницу.",
    "market_research_source": "Для анализа рынка нет доступных данных. Укажите рабочую ссылку или повторите задачу и добавьте выдержку, например из интервью, с указанием места и периода наблюдений. Формат — Источник A: «текст наблюдения».",
    "product": "Какой продукт или услугу вы предлагаете?",
    "business_goal": "Какого результата вы хотите достичь?",
    "target_or_target_hypothesis": "Кто ваша целевая аудитория?",
    "product_truth": "Какие свойства продукта или условия услуги вы можете подтвердить?",
    "customer_job_or_need": "Какую задачу клиента решает продукт?",
    "relevant_alternative": "Чем клиент может заменить продукт?",
}


def clarification_actions(clarification, message):
    if clarification.code in {"strategy_resources_unclear", "output_shape_unclear"}:
        return list(clarification.blocking_reasons)
    if re.search("[а-яё]", message, re.I):
        if len(clarification.alternatives) == 1:
            fields = clarification.alternatives[0]
            if tuple(fields) == ("cohort_counts",):
                if re.search(r"\bCPL\b", message, re.I) and re.search(r"рабоч\w* д", message, re.I):
                    return ["Сколько рабочих дней было в отчётном периоде или сколько всего лидов получили за него?"]
                if all(re.search(part, message, re.I) for part in ("конверси", "заяв", "оплат", "выходн")):
                    return ["Сколько заявок из этой группы фактически оплатили за весь период, включая выходные? "
                            "Исключите оплаты по более ранним заявкам."]
            if fields and all(key in _BUSINESS_QUESTIONS for key in fields):
                return [_BUSINESS_QUESTIONS[key] for key in fields]
        return ["Уточните задачу или дополните исходные данные."]
    if clarification.code == "single_competitor_required":
        return ["Choose one competitor and provide a single URL for this analysis."]
    if clarification.alternatives == (("market_research_source",),):
        return ["No usable market evidence is available. Provide an accessible link or repeat the request with an excerpt in this format — Source A: “observation, location and period”."]
    return ["Supply the missing business context or review the source observations."]


def owned_result(acquired, *, candidates=False):
    snapshot = acquired.snapshot
    return dto.OwnedSiteResult(outcome=acquired.outcome.value,
        snapshot_id=snapshot.snapshot_id if snapshot else None,
        candidates=[dto.ConfirmationCandidate(statement_id=s.statement_id, field=s.field.value,
            statement=s.text, source_url=snapshot.canonical_url) for s in snapshot.statements
            if s.kind is KnowledgeKind.OBSERVATION and s.field in PRODUCT_TRUTH_FIELDS]
            if snapshot and candidates else [])


def limitations(result, wire):
    return list(dict.fromkeys([*wire.limitations, *wire.assumptions,
                              *(item.description for item in result.normalized_result.limitations if item.description)]))[:64]


def source_url(evidence):
    for prefix in ("Observable public page: ", "Observed source page (its assertions are not independently verified): "):
        if evidence.provenance.startswith(prefix):
            candidate = evidence.provenance[len(prefix):].split(";", 1)[0]
            try:
                validate_url(candidate)
                parsed = urlsplit(candidate)
                return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
            except (UnsafeURL, ValueError):
                return None
    return None


def sources(result):
    values = []
    observed = (market_observation_sources(result.normalized_result)
                if result.module_id is ModuleId.MARKET_ANALYSIS else {})
    for claim in result.normalized_result.claims:
        for record in observed.get(claim.declared_output_name, ()):
            url = source_url(record)
            excerpt = str(claim.value)[:72]
            if url:
                label = f'Источник наблюдения «{excerpt}»'
            else:
                reference = record.provenance.removeprefix("Supplied source excerpt: ")[:120]
                label = f'Источник наблюдения «{excerpt}» — {reference} (предоставленный отрывок)'
            values.append(dto.SourceSummary(label=label, url=url))
    for evidence in result.normalized_result.evidence:
        url = source_url(evidence)
        label = "Public page; published assertions are not independently verified" if url else (
            "Supplied business context; not independently verified" if evidence.source_class.value == "FIRST_PARTY"
            else "Caller-supplied source excerpt; not independently verified")
        values.append(dto.SourceSummary(label=label, url=url))
    unique = []
    for value in values:
        if value not in unique:
            unique.append(value)
    return unique[:64]


_COPY_ONLY = re.compile(
    r"\b(?:только (?:готов\w* )?(?:текст\w*|пост\w*|объявлени\w*)|без (?:пояснений|комментариев)"
    r"|не добавляй(?:те)? (?:пояснения|комментарии)|(?:copy|text|posts?|ads?) only|no comment(?:s|ary))\b", re.I)


def creator_brief_presentation(result):
    wire = CreatorOutput.model_validate(plain(result.payload))
    brief = next((row.text for row in wire.outputs if row.output_name == "visual_briefs"), None)
    # Keep the existing wire envelope readable by the approved rollback pair.
    return dto.Post(headline="Текстовый бриф", body=brief, cta="", limitations=limitations(result, wire))


def module_presentation(result, *, message="", calendar_weeks=None, calendar_layout=None, funnel_report=(), resource_report=(), operating_schedule=None):
    schema = CalendarStrategyOutput if calendar_layout or calendar_weeks is not None else SCHEMAS[result.module_id]
    wire = schema.model_validate(plain(result.payload))
    limits = limitations(result, wire)
    if result.module_id is ModuleId.CREATOR:
        # The service requires full gate acceptance before projecting standalone
        # results. Every Creator result carries a generic capability notice.
        # Only that notice may be omitted. Keep all task-specific caveats.
        if _COPY_ONLY.search(message):
            limits = [note for note in limits if note != CreatorExecutor.limitation]
        labels = {"body": "текст публикации", "headline": "заголовок", "cta": "призыв к действию"}
        limits = [re.sub(r"\bpost\.(body|headline|cta)\b", lambda m: labels[m[1].lower()], note, flags=re.I)
                  for note in limits]
        return dto.Post(**wire.post.model_dump(), limitations=limits)
    if result.module_id is ModuleId.VIRTUAL_CMO:
        from app.marketing_tools.strategy_resources import named_spending_uses, proposed_allocations, proposed_weekly_time

        stored = {c.declared_output_name: strategy_claim(c.value) for c in result.normalized_result.claims}
        weekly_time = None
        if operating_schedule is not None:
            weekly_time = proposed_weekly_time(operating_schedule)
            if operating_schedule.pilot_weeks is not None:
                resource_report = (*resource_report, f"Длительность пилота — {operating_schedule.pilot_weeks} нед.")
            if operating_schedule.spending_limit is not None:
                spend_items = next((statement.items for statement in wire.outputs
                                    if statement.output_name == "resource_priorities"), ())
                resource_report = (*resource_report, *proposed_allocations(operating_schedule, named_spending_uses(spend_items)))
        labels = {
            "site_claim": "На сайте заявлено (не подтверждено владельцем)",
            "supplied_context": "Предоставленный контекст (не независимо проверенный факт)",
            "parent_claim": "Контекст принятого родительского утверждения",
            "unknown": "Контекст источника (происхождение не подтверждено)",
        }
        def quote_label(statement, context):
            claim = stored.get(statement.output_name)
            matches = [c.attribution for c in claim.numeric_context
                       if c.support_id == context.support_id and c.quote == context.quote] if claim else []
            attribution = matches[0] if matches and len(set(matches)) == 1 else "unknown"
            return labels[attribution] + " (дословная цитата, не подтверждение вывода): «" + context.quote + "»"
        sections = {}
        for statement in wire.outputs:
            name = statement.output_name.rstrip(".")
            items = statement.items
            if name == "roadmap" and calendar_layout:
                if calendar_layout.unit == "week" and calendar_layout.detail == "weekly":
                    items = calendar_layout.labels()
                    items = [f"{label}. {action}" for label, action in zip(items, statement.items, strict=True)]
                if weekly_time:
                    items = [f"{item}\nВ неделю. {weekly_time}" for item in items]
            elif name == "roadmap" and calendar_weeks is not None:
                items = [f"Неделя {week}. {action}" for week, action in enumerate(items, 1)]
                if weekly_time:
                    items = [
                        f"Неделя {week}. {weekly_time}" if operating_schedule.weekly_hours == "0" else f"{item}\n{weekly_time}"
                        for week, item in enumerate(items, 1)
                    ]
            section = dto.RoadmapSection if name == "roadmap" else dto.StrategySection
            summary = statement.text
            if name == "resource_priorities" and resource_report:
                combined = "\n\n".join((summary, *resource_report))
                if len(combined) <= 4000:
                    summary = combined
                else:
                    limits = list(dict.fromkeys((*resource_report, *limits)))[:64]
            sections[name] = section(text=summary, items=items,
                numeric_context=[quote_label(statement, item) for item in statement.numeric_context])
        return dto.Strategy(**sections, funnel_report=list(funnel_report), limitations=limits)
    if result.module_id is ModuleId.EXPERIMENTS:
        return dto.Experiments(designs=[dto.Experiment(**e.model_dump(exclude={"related_strategic_claim_ids"}))
            for e in wire.experiments], limitations=limits)
    samples = [dto.SourceSummary(label=label) for label in sample_calculations(result, message)]
    return dto.Findings(kind=result.module_id.value.lower(), findings=[dto.Finding(
        topic=s.output_name.rstrip("."), text=s.text, kind=s.kind, confidence=s.confidence) for s in wire.outputs],
        sources=[*samples, *sources(result)][:64], limitations=limits)


COVERAGE_MESSAGES = {
    "market_research_not_supplied": "Market research was not supplied.",
    "competitor_research_not_supplied": "Competitor research was not supplied.",
    "only_one_competitor_analyzed": "Only one competitor was analyzed.",
    "economics_unavailable": "Economics are unavailable; profitability and affordability remain unknown.",
    "experiments_disabled": "Experiments are temporarily disabled.",
    LEAD_DEFINITION_MISSING: "The requested qualified lead definition is missing.",
    WEEKLY_MEASUREMENT_MISSING: "One or more roadmap weeks are missing the requested measurable checkpoint.",
}


def coverage_presentation(raw, nodes):
    if not raw or raw.get("schema_version") != "evidence_coverage.v1":
        return None
    messages = []
    for item in raw.get("limitations", []):
        code = item.get("code")
        if code == "optional_node_failed":
            module = nodes.get(item.get("node_id"))
            messages.append({ModuleId.COMPETITOR_ANALYSIS: "One competitor analysis is unavailable.",
                ModuleId.MARKET_ANALYSIS: "Market research is unavailable.",
                ModuleId.EXPERIMENTS: "Experiments are unavailable."}.get(module, "An optional result is unavailable."))
        else:
            messages.append(COVERAGE_MESSAGES.get(code, "Evidence coverage is limited."))
    return dto.Coverage(competitors_supplied=raw.get("competitors_supplied", 0),
        competitors_accepted=raw.get("competitors_accepted", 0), limitations=list(dict.fromkeys(messages)))


def calculation_presentation(value):
    if isinstance(value, ObservedMetrics):
        formulas = []
        if any(answer.endswith("%") for _, answer in value.rows):
            formulas.append("целевые действия / исходное число × 100%")
        if any(not answer.endswith("%") for _, answer in value.rows):
            formulas.append("расходы / число действий")
        return dto.ObservedCalculation(outputs=dict(value.rows), table=value.table,
                                       row_order=[label for label, _ in value.rows], formula=value.formula or ", ".join(formulas))
    inputs = {k: str(v) for k, v in value.inputs.model_dump().items() if k != "target" and v is not None}
    outputs = {k: str(getattr(value, k)) for k in ("clicks", "leads", "required_traffic", "required_budget")
               if getattr(value, k) is not None}
    return dto.Calculation(calculation_type=value.inputs.target.value, formula=value.formula,
        inputs=dto.CalculationInputs(**inputs), outputs=dto.CalculationOutputs(**outputs), assumptions=list(value.assumptions))
