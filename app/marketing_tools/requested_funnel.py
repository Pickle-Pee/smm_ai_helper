"""Bind requested historical metrics to whole rows independently of model excerpts."""
from dataclasses import dataclass
import re

from .actual_funnel import (
    _CONSISTENCY_PATHS, _FORMULAS, _inconsistent_stages, _values,
    FunnelMetric, analyze_actual_funnel, preserve_historical_funnel,
)
from .observed_metrics import (
    _NAMED_MONTH, _RELATIVE_PERIOD, ObservationsNeeded, ObservedMetrics, equation, requested_precision,
)

_ASK = re.compile(r"\b(?:посчита\w*|рассчита\w*|вычисли\w*|покаж\w*|укаж\w*|дай|расч[её]т|каков[аы]?|какая)\b")
_COST = re.compile(r"\b(?:стоимость|стоимости|цен[ауые])\b")
_CONVERSION = re.compile(r"\b(?:конверси\w*|явк[ауи]|дол\w+ возврат\w*)\b")
_STEPS = re.compile(r"\b(?:воронку|с воронкой|ступени (?:базовой )?воронки|по этапам|промежуточн\w*)\b")
_PLAN_WITH_FUNNEL = re.compile(r"\b(?:предложи|подготовь|построй|составь)\w*\b.*\b(?:воронку|с воронкой)\b")
_STAGES = {
    "leads": r"заяв\w*|лид\w*", "bookings": r"запис\w*", "visits": r"визит\w*|посещени\w*",
    "sales": r"продаж\w*", "registrations": r"регистраци\w*", "attendees": r"участник\w*|участи\w*",
    "purchases": r"покуп\w*", "inquiries": r"запрос\w*|обращени\w*", "estimates": r"оцен\w*",
    "paid_orders": r"оплаченн\w* заказ\w*|оплат\w*", "returns": r"возврат\w*", "sessions": r"сесси\w*",
}
_OVERALL = re.compile(r"\b(?:общ|сквозн|итогов|суммарн)\w*\b")
_EACH = re.compile(r"\b(?:по кажд\w+ (?:канал|когорт|период|месяц)\w*|отдельно|раздельно|по (?:каналам|когортам|периодам|месяцам))\b")
_HEADER = re.compile(r"^(?:продукт|география|аудитория|цель|бюджет|ограничения):", re.I)
_NEGATED = re.compile(
    r"\b(?:не (?:нужно |надо )?(?:счита|рассчитыва|показыва|вычисля|включа|добавля|выводи|давай)|"
    r"без (?:расч[её]т|воронк)|исключи\w* (?:из плана )?воронк|воронк\w* не нужн)"
)
_HISTORY = re.compile(r"исходные метрики:|прошл\w* (?:месяц|квартал):|предыдущий поток:|факт,? период:")
_UNSAFE = re.compile(
    r"\b(?:это|данные)\s+(?:пример|план|прогноз|гипотеза)\b|"
    r"\b(?:(?:друг|разн)\w+ (?:канал|период|когорт|групп|недел|месяц|год|квартал)\w*|гипотетическ\w*|предположительн\w*|"
    r"ошибочн\w*|вместо|исправ\w*|отмен\w*|примерн\w*|возможно|или|смешан\w*)\b|"
    r"\d+\s*(?:₽|usd|eur|запис|заяв|визит|регистраци|участник|покуп)"
)


@dataclass(frozen=True)
class Cohort:
    source: str
    period: str
    metrics: tuple[FunnelMetric, ...]


def _stages(phrase):
    if re.search(r"\b(?:квалифицирован\w*|неоплачен\w*|повторн\w*|запрос\w* на запись|заяв\w* на демо)\b", phrase):
        raise ObservationsNeeded("historical_funnel")
    positions = sorted(
        (match.start(), key) for key, pattern in _STAGES.items()
        if (match := re.search(rf"\b(?:{pattern})\b", phrase))
    )
    return [key for _, key in positions]


def _metrics(task, values):
    available = {(base, target): metric for metric, (_, target, base) in _FORMULAS.items()
                 if base in values and target in values}
    paths = [tuple(stage for stage in path if stage in values) for path in _CONSISTENCY_PATHS]
    path = max(paths, key=len)
    selected = []

    def add(base, target):
        if (base, target) not in available:
            raise ObservationsNeeded("historical_funnel")
        selected.append(available[base, target])

    if _inconsistent_stages(values) or not path:
        raise ObservationsNeeded("historical_funnel")
    steps = _STEPS.search(task)
    if steps and not re.search(r"только (?:общ|сквозн)", task):
        if len(path) < 2:
            raise ObservationsNeeded("historical_funnel")
        for base, target in zip(path, path[1:]):
            add(base, target)
    for cost in _COST.finditer(task):
        phrase = re.split(r"[.;!?]|\bконверси", task[cost.end():], maxsplit=1)[0]
        stages = _stages(phrase)
        if re.search(r"\bих\s+(?:прошлую\s+)?$", task[:cost.start()]):
            stages = _stages(task[:cost.start()].split("метриками")[-1])
        if re.search(r"\b(?:всех|каждого)\s+этап", phrase):
            stages = list(path)
        if not stages:
            raise ObservationsNeeded("historical_funnel")
        for stage in stages:
            add(stage, "spend")
    for conversion in _CONVERSION.finditer(task):
        if conversion[0].startswith("явк"):
            add("registrations", "attendees")
        elif conversion[0].startswith("дол"):
            add("paid_orders", "returns")
        else:
            phrase = re.split(r"[.;!?,]|\b(?:стоимост|конверси|дол\w+ возврат|предложи)", task[conversion.end():], 1)[0]
            stages = _stages(phrase)
            if len(stages) == 2:
                add(*stages)
            elif stages:
                raise ObservationsNeeded("historical_funnel")
            elif "sessions" in values:
                add("sessions", "paid_orders")
            elif _OVERALL.search(task[:conversion.start()]) or len(path) == 2:
                add(path[0], path[-1])
            elif not steps:
                raise ObservationsNeeded("historical_funnel")
    if not selected:
        raise ObservationsNeeded("historical_funnel")
    for metric in selected:
        if not values[_FORMULAS[metric][2]]:
            raise ObservationsNeeded("zero_stage")
    return tuple(dict.fromkeys(selected))


def _scope(task, rows):
    """Select only explicit, matching labels. Never combine operands across rows."""
    months = list(_NAMED_MONTH.finditer(task))
    if months:
        selected = []
        for month in months:
            matches = [r for r in rows if (m := _NAMED_MONTH.search(r[1])) and m[1].casefold() == month[1]
                       and (not month[2] or month[2] == m[2])]
            if not matches:
                raise ObservationsNeeded("historical_funnel")
            selected.extend(matches)
        rows = selected
    for date in re.findall(r"\b\d{4}-\d\d(?:-\d\d)?\b", task):
        rows = [r for r in rows if r[1].partition(",")[0] == date]
    for period in _RELATIVE_PERIOD.finditer(task):
        rows = [r for r in rows if period[0] in r[1].casefold()]
    for label in re.finditer(r"\b(канал[аеу]?|когорт[аыеу])\s+([\w-]+)\b", task):
        role = "канал" if label[1].startswith("канал") else "когорта"
        rows = [r for r in rows if r[1].casefold().endswith(f"{role} {label[2]}")]
    for channel in re.finditer(r"\b(?:для|в|по)\s+([a-z][\w-]*|яндекс\w*|телеграм\w*|вк|рся)\b", task):
        rows = [r for r in rows if r[1].casefold().endswith("канал " + channel[1])]
    if not rows or len(rows) > 1 and (not _EACH.search(task) or len({p.casefold() for _, p, _ in rows}) != len(rows)):
        raise ObservationsNeeded("historical_funnel")
    return rows


def historical_rows(message):
    """Keep verbatim spans for masking historical spend in current strategy resources."""
    rows, instructions = [], []
    for line in message.splitlines():
        if _HEADER.match(line.strip()):
            continue
        for sentence in re.split(r"(?<=[.!?])\s+", line.strip()):
            period, values, _ = _values(sentence, named=True)
            if period:
                rows.append((sentence, period, values))
            else:
                instructions.append(sentence.casefold())
    return rows, " ".join(instructions)


def _check_limits(message, metrics):
    for constraint in re.findall(r"^[ \t]*Ограничения:[ \t]*(.+)$", message, re.I | re.M):
        for clause in re.split(r"[.;!?]", constraint.casefold()):
            if not _NEGATED.search(clause):
                continue
            for metric in metrics:
                _, top, base = _FORMULAS[metric]
                pattern = _COST if top == "spend" else _CONVERSION
                if match := pattern.search(clause):
                    stages = _stages(clause[match.end():])
                    affected = base if top == "spend" else top
                    if not stages or affected in stages:
                        raise ObservationsNeeded("historical_funnel")


def requested_cohorts(message, *, direct=False):
    """None delegates other grammars. An empty tuple suppresses an unrequested calculation."""
    rows, task = historical_rows(message)
    if not rows and direct:
        return None
    task = re.sub(r"\b(оцен\w*) стоимости\b", r"\1", task)
    clauses = re.split(r"[.!?;]|,\s+(?=(?:но |а )?не |посчита|рассчита)|\s+(?=без расч[её]та)", task)
    active = " ".join(part + "." for part in clauses if not _NEGATED.search(part))
    antecedent = re.search(r"\bих\s+(?:прошлую\s+)?стоимость", active)
    requests = [part for part in active.split(".")
                if _ASK.search(part) or _PLAN_WITH_FUNNEL.search(part) or antecedent and "метриками " in part]
    asks = ". ".join(requests)
    if not (_COST.search(asks) or _CONVERSION.search(asks) or re.search(r"\bворонк\w*", asks)):
        if _NEGATED.search(task) or rows and _COST.search(task):
            return ()
        if not rows or direct:
            return None
        # A strategy may require its existing baseline without an explicit
        # calculation. An invented model metric is not a scenario requirement.
        if len(rows) != 1 or _UNSAFE.search(task):
            return ()
        source, period, _ = rows[0]
        _, metrics = preserve_historical_funnel(source, None, ())
        _check_limits(message, metrics)
        return (Cohort(source, period, metrics),) if metrics else ()
    if not rows and not _HISTORY.search(task):
        return None
    if _UNSAFE.search(task) or _HISTORY.search(task) or re.search(r"\b(?:неизвестн\w*|не задан\w*)\b", asks):
        raise ObservationsNeeded("historical_funnel")
    cohorts = tuple(Cohort(line, period, _metrics(asks, values))
                    for line, period, values in _scope(active, rows))
    if sum(len(row.metrics) for row in cohorts) > 8:
        raise ObservationsNeeded("historical_funnel")
    _check_limits(message, {metric for row in cohorts for metric in row.metrics})
    return cohorts


def strategy_report(cohorts, message):
    places = requested_precision(message)
    if len(cohorts) == 1:
        row, = cohorts
        return tuple(analyze_actual_funnel(row.source, row.metrics, named=True, places=places))
    # Planning facts are canonicalized as a set. Keep the scope on each
    # equation, even if the numeric results for two channels are identical.
    return tuple(f"{row.period} · {line}" for row in cohorts
                 for line in analyze_actual_funnel(row.source, row.metrics, named=True, places=places)[1:-1])


def direct_report(cohorts, message):
    rows = []
    places = requested_precision(message)
    for row in cohorts:
        _, values, currency = _values(row.source, named=True)
        for metric in row.metrics:
            label, top, base = _FORMULAS[metric]
            value = equation(values[top], values[base], currency if top == "spend" else "%", places)
            rows.append((f"{row.period} · {label}", value))
    return ObservedMetrics(tuple(rows), table=len(rows) > 1)
