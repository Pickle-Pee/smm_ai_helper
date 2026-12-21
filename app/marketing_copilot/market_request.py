"""Literal market excerpts are unverified data. They grant no fetch permissions."""
import re

from app.marketing_orchestrator.strategy import explicitly_requests_market_research
from app.marketing_tools.observed_metrics import ObservationsNeeded, observed_metrics
from app.module_registry import ModuleId

from .http_context import entry


_COMPETITOR = re.compile(r"\b(?:анализ\w*|сравн\w*|исследовани\w*)\s+конкурент\w*|\bcompetitor analysis\b", re.I)
_QUOTE = re.compile(
    r"\b(?:источник(?:а)?|source)\s+([\w.-]{1,60})\s*:\s*"
    r"(?:«([^»]{1,4000})»|„([^“]{1,4000})“|“([^”]{1,4000})”|\"([^\"\n]{1,4000})\")", re.I)
_OWNER = re.compile(
    r"(?:^|[.!?]\s+)((?:у владельца|по данным владельца|владелец сообщает|(?:только )?данные владельца)"
    r"\b[^.!?\n]{1,500})(?=[.!?\n]|$)", re.I)
_OWNER_FUNNEL = re.compile(
    r"(?:у владельца|(?:только )?данные владельца)"
    r"(?: за (?:январь|февраль|март|апрель|май|июнь|июль|август|сентябрь|октябрь|ноябрь|декабрь))?"
    r"\s*[:—–]?\s*\d+ (?:заяв(?:ка|ки|ок)|обращени(?:е|я|й)|лид(?:а|ов)?)"
    r"(?:,\s*| и )\d+ (?:заказ(?:а|ов)?|продаж(?:а|и)?|покуп(?:ка|ки|ок))\s*", re.I)


def market_request(message):
    return explicitly_requests_market_research(message) and not _COMPETITOR.search(message)


def inline_sources(message):
    return [{"source_reference": match[1], "excerpt": next(group for group in match.groups()[1:] if group),
             "source_class": "EXTERNAL_SECONDARY"} for match in _QUOTE.finditer(message)]


def market_entries(message, entries):
    # Inline excerpts stay distinct from caller-authorized URLs and public source fields.
    keys = {item.semantic_key for item in entries}
    sources = inline_sources(message)
    if sources and "inline_market_excerpts" not in keys:
        entries.append(entry("inline_market_excerpts", sources))
    owner = _OWNER.search(_QUOTE.sub(" ", message))
    if owner and "internal_sales_data" not in keys:
        entries.append(entry("internal_sales_data", owner[1]))


def sample_calculations(result, message):
    """Report arithmetic separately from the module's validated research claims."""
    if result.module_id is not ModuleId.MARKET_ANALYSIS:
        return
    records = {record.provenance for record in result.normalized_result.evidence}
    request = _QUOTE.sub(" ", message)
    if (re.search(r"\bконверси\w*\b", request, re.I)
            and any(p.endswith("; fact_id=http.request.internal_sales_data") for p in records)):
        # A single adjacent, historical funnel. Never combine owner and external counts.
        owners = _OWNER.findall(request)
        if len(owners) == 1 and _OWNER_FUNNEL.fullmatch(owners[0]):
            try:
                report = observed_metrics("Конверсия: " + owners[0])
            except ObservationsNeeded:
                report = None
            if report and len(report.rows) == 1:
                funnel, value = report.rows[0]
                yield f"По данным владельца, {funnel}: {value}. Это не оценка рынка и не прогноз."
    if not re.search(r"\b(?:дол[яюи]|процент\w*)\b", request, re.I):
        return
    for source in inline_sources(message):
        title = source["source_reference"]
        if "Supplied source excerpt: " + title not in records:
            continue
        try:
            report = observed_metrics("Доля: " + source["excerpt"])
        except ObservationsNeeded:
            continue
        if report and len(report.rows) == 1 and report.rows[0][1].endswith("%"):
            yield f'{title}, доля в приведённой выборке: {report.rows[0][1]}. На другие рынки доля не переносится.'
