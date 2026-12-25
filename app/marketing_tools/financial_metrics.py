"""Small, closed grammar for observed financial metrics. No free-form operands."""
from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Context, Decimal, ROUND_HALF_UP, localcontext

from .observation_periods import align_periods
from .business_quantity import currency_mentions
from .observed_metrics import (
    ObservationsNeeded, ObservedMetrics, _CORRECTION, _COUNT, _MONEY_AMOUNT, _MONEY_UNIT, _NAMED_MONTH,
    _PERIOD, _RELATIVE_PERIOD, _check_period, _fmt, _observed_spend,
)

QUESTIONS = {
    "historical_funnel": "Уточните нужные этапы и период одной группы. Для стоимости укажите расход с валютой. Если групп несколько, приведите каждую отдельной строкой и укажите, какие сравнить.",
    "zero_stage": "Уточните базу расчёта. При нуле на исходном этапе показатель не определён.",
    "conversion_base": "Укажите два этапа одной группы в формате «сколько перешло из скольких», например «Конверсия: 3 из 20».",
    "observed_count": "Повторите запрос с расходами, валютой и числом лидов или других целевых действий за тот же период.",
    "observed_spend": "Повторите запрос с суммой расходов, валютой и числом целевых действий за один период.",
    "roi_unsupported": "Автоматический расчёт ROI недоступен. Выручка сама по себе не определяет прибыль от инвестиций.",
    "cohort_counts": "Укажите итоги для одного объекта и периода. Для среднего за день укажите число календарных или рабочих дней.",
    "cac_basis": "Укажите полные затраты на привлечение с валютой и число новых клиентов за тот же период.",
    "roas_basis": "Укажите расходы на рекламу и выручку, приписанную этой рекламе, в одной валюте.",
    "romi_basis": "Укажите расходы на маркетинг и инкрементальную валовую прибыль до этих расходов.",
    "aov_basis": "Укажите выручку с валютой и количество заказов за тот же период.",
    "gross_basis": "Укажите выручку и себестоимость реализованной продукции в одной валюте.",
    "sales_basis": "Укажите число проданных единиц и цену одной единицы с валютой.",
    "cpa_basis": "Укажите расходы с валютой и число целевых действий за тот же период.",
    "change_basis": "Укажите исходное и конечное значение одного показателя с одинаковыми единицами.",
    "financial_scope": "Уточните точные данные в одной валюте для одного объекта, источника и периода.",
    "positive_denominator": "Показатель не определён. Укажите положительное основание для деления.",
}

_CHANGE = (r"динамик\w*|изменени\w*|изменил\w*|вырос\w*|снизил\w*|упал\w*|рост|change\w*|growth|grew|dropped|"
           r"процентн\w* пункт\w*|percentage points?")
_ROI = re.compile(r"\b(?:roi|return on investment)\b", re.I)
_METRICS = {
    "cac": r"cac|стоимость привлечения (?:нового )?клиента|customer acquisition cost",
    "roas": r"roas|return on ad spend",
    "romi": r"romi|return on marketing investment",
    "cpa": r"cpa|стоимость (?:целевого )?действия|cost per action",
    "aov": r"средн\w* чек\w*|average order value|aov",
    "margin": r"(?:валов\w* )?маржинальност\w*|gross (?:profit )?margin",
    "gross": r"валов\w* прибыл\w*|gross profit",
    "sales": r"выручк\w*|revenue",
}
_TARGETS = {key: re.compile(rf"\b(?:{words})\b", re.I) for key, words in _METRICS.items()}
_CHANGE_REQUEST = re.compile(rf"\b(?:{_CHANGE})\b", re.I)
_ASK_SALES = re.compile(r"\b(?:посчита\w*|рассчита\w*|каков\w*|какая|сколько|calculate|what is|sold|продан\w*)\b", re.I)
_FOLLOWUP = re.compile(r"(?:а |and |what about |тогда )?(?:каков\w* |какая |какой |рассчитай |посчитай |calculate )?"
                       rf"(?:{'|'.join(_METRICS.values())})[?.! ]*", re.I)
_OBSERVED_REQUEST = re.compile(
    r"\b(?:cpl|cpc|конверси\w*|conversion|(?:стоимость|стоит|цена) (?:одно\w* )?"
    r"(?:запис\w*|заявк\w*|визит\w*|лид\w*|покупк\w*|продаж\w*|клик\w*)|cost per (?:visit|booking))\b", re.I)
_NON_CALCULATION = re.compile(
    r"\b(?:стратеги\w*|пост(?:а|ов|ы)?|напиши\w*|что такое|креатив\w*|"
    r"write|strategy|draft|translate)\b", re.I)


def asks_for_observations(text: str) -> bool:
    """Keep content, forecasting and conceptual requests on the conversation path."""
    if marker := _CORRECTION.match(text.lstrip()):
        text = text.lstrip()[marker.end():]
    if _NON_CALCULATION.search(text) or re.match(r"\s*рассчитай (?:лиды|количество лидов|сколько лидов)\b", text, re.I):
        return False
    # A heading or an explicit calculation request can introduce a
    # fact/plan comparison. Keep planning instructions conversational.
    if re.search(r"\b(?:план|forecast)\b", text, re.I):
        observed = re.search(r"\b(?:факт(?:у|ически)?|actual|потратили|получили|получено)\b", text, re.I)
        requested = re.search(r"\b(?:посчитай\w*|рассчитай\w*|calculate|compute)\b|[:?]", text, re.I)
        if not (observed or requested and re.search(r"\b(?:план|forecast)\s*[:=—-]?\s*\d", text, re.I)):
            return False
    if standalone_question(text) is not None:
        return True
    requested = [key for key, pattern in _TARGETS.items() if pattern.search(text)]
    if requested == ["sales"] and not _ASK_SALES.search(text):
        requested = []
    if re.search(r"\b(?:зачем|почему|для чего|why|how to)\b", text, re.I):
        return False
    if not re.search(r"\d", text) and re.search(r"\b(?:объясни\w*|explain|what is)\b", text, re.I):
        return False
    change = _CHANGE_REQUEST.search(text) and _OBSERVATION.search(text)
    return bool((requested or _ROI.search(text) or _OBSERVED_REQUEST.search(text) or change)
                and re.search(r"\d|[?]|посчита|рассчита|calculate", text, re.I))


_UNCERTAIN = re.compile(
    r"\b(?:возврат\w*|refund\w*|returns?|около|примерно|более|менее|или|or|about|around|approximately|"
    r"не|нет|not|minus|минус|плюс|максимум|минимум|от|тыс\w*|млн|thousand|million|план\w*|цель|forecast|"
    r"чист\w*|net|оборот\w*|turnover|ожида\w*|по-другому|вместо|без|excluding|exclude|instead|"
    r"вчера|сегодня|завтра|yesterday|today|tomorrow)\b|[+−-]\s*\d|\d\s*[-–—]\s*\d", re.I)
_SCOPE = re.compile(
    r"\b(?:магазин\w*|филиал\w*|воронк\w*|кампани\w*|проект\w*|точк[аиу]|объект\w*|источник\w*|"
    r"store\w*|branch\w*|project\w*|campaign\w*|source\w*|funnel\w*|вк|vk|telegram|телеграм\w*|"
    r"яндекс\w*|google|instagram|инстаграм\w*|друг\w*|another)\b", re.I)

_MONEY = rf"(?:{_MONEY_AMOUNT}\s*{_MONEY_UNIT}|{_MONEY_UNIT}\s*{_MONEY_AMOUNT})"
_EXPENSE = r"(?:расход\w*|затрат\w*)"
_MONEY_ROLES = {
    "incremental": rf"инкрементальн\w* валов\w* прибыл\w* до (?:{_EXPENSE} на маркетинг|маркетинговых расходов)"
                   r"|incremental gross profit before marketing (?:costs?|spend|expenses)",
    "attributed": r"атрибутированн\w* (?:рекламн\w* )?выручк\w*|attributed (?:ad )?revenue",
    "acquisition": rf"(?:полн\w* )?{_EXPENSE} на привлечение(?: (?:новых )?клиентов)?|(?:customer )?acquisition costs?",
    "ads": rf"{_EXPENSE} на рекламу|рекламн\w* {_EXPENSE}|ad(?:vertising)? (?:spend|expenses|costs?)",
    "marketing": rf"{_EXPENSE} на маркетинг|маркетингов\w* {_EXPENSE}|marketing (?:spend|expenses|costs?)",
    "cogs": r"себестоимост\w*(?: реализованной продукции)?|прямые затраты|cogs|cost of goods sold",
    "gross": r"валов\w* прибыл\w*|gross profit",
    "revenue": r"выручк\w*|revenue",
    "spend": rf"{_EXPENSE}|потратил\w*|потрачено|spend|spent|costs?",
    "price": r"по|цена(?: за единицу)?|at|unit price",
}
_COUNT_ROLES = {
    "customers": r"нов(?:ых|ый|ого|ые) клиент\w*|new customers?",
    "orders": r"заказ(?:а|ов|ы)?|orders?",
    "actions": r"целев\w* действи\w*|target actions?|conversions?",
    "units": r"продан\w*|sold",
}


def _operand_pattern():
    # Match the entire role, including required qualifiers, before binding the amount.
    alternatives = []
    for roles, number in ((_MONEY_ROLES, _MONEY), (_COUNT_ROLES, _COUNT)):
        for key, words in roles.items():
            label = rf"\b(?:{words})\b"
            alternatives.append(rf"(?P<{key}>{label}\s*[:=]?\s*{number}(?!\w)|(?<!\w){number}\s+{label})")
    return re.compile("|".join(alternatives), re.I)


_OPERAND = _operand_pattern()
# Only harmless question framing may remain after the complete roles and
# known time expressions are consumed. Unknown qualifiers can change the
# cohort, period or whether an amount is an upper bound.
_FRAMING = re.compile(
    r"\b(?:посчитай(?:те)?|рассчитай(?:те)?|вычисли(?:те)?|како[йв]|какая|какова|сколько|"
    r"и|если|при|за|в|а|тогда|пожалуйста|объясни(?:те)?|расч[её]т|поправка|исправление|уточнение|"
    r"штук(?:а|и)?|таблиц[аеу]|units?|what is|what about|calculate|compute|and|explain|please|"
    r"correction|for|in|if|table)\b", re.I)
_STANDALONE_RATIO = re.compile(
    rf"{_COUNT}\s+(?:оплат(?:а|ы)?|продаж(?:а|и)?|payments?|sales?)\s+(?:из|out of)\s+"
    rf"{_COUNT}\s+(?:диалог(?:ов|а)?|заяв(?:ка|ок|ки)|лид(?:ов|а)?|leads?|dialogues?)[.?]?", re.I)
_STANDALONE_CPL = re.compile(rf"{_COUNT}\s+(?:заяв(?:ка|ок|ки)|лид(?:ов|а)?) при расходах {_MONEY}[.?]?", re.I)
_PAIRS = {
    frozenset(("acquisition", "customers")): "CAC",
    frozenset(("ads", "attributed")): "ROAS",
    frozenset(("marketing", "incremental")): "ROMI",
    frozenset(("revenue", "orders")): "Средний чек",
    frozenset(("revenue", "cogs")): "Валовая маржинальность",
}


def standalone_question(message):
    """Infer a measure only for an entire, unqualified two-fact message."""
    text = " ".join(message.split())
    if not text or not text[0].isdigit():
        return None
    if _STANDALONE_RATIO.fullmatch(text):
        return "Конверсия: " + text
    if _STANDALONE_CPL.fullmatch(text):
        return "CPL: " + text
    matches = list(_OPERAND.finditer(text))
    if (len(matches) == 2 and not text[:matches[0].start()] and
            text[matches[0].end():matches[1].start()].strip() in (",", ".", "и") and
            text[matches[1].end():].strip() in ("", ".", "?")):
        metric = _PAIRS.get(frozenset(m.lastgroup for m in matches))
        if metric:
            return f"{metric}: {text}"
    return None


_VALUE = re.compile(_MONEY_AMOUNT)
_OBSERVATION = re.compile(rf"(?<!\w)(?:{_MONEY}|{_MONEY_AMOUNT}\s*%|{_COUNT}\s+(?:заказ\w*|orders?|лид\w*|leads?))(?!\w)", re.I)


@dataclass(frozen=True)
class Facts:
    values: dict[str, Decimal]
    currency: str | None
    assume_cogs: bool


def _check_scope(text):
    if _UNCERTAIN.search(text) or len(_SCOPE.findall(text)) > 1:
        raise ObservationsNeeded("financial_scope")


def _facts(text):
    _check_scope(text)
    operands = list(_OPERAND.finditer(text))
    roles = {m.lastgroup for m in operands}
    factors, remainder = align_periods(text, [m.span() for m in operands],
                                       ratio=not roles.intersection({"cogs", "price"}))
    timed = remainder != text
    if timed and ("price" in roles or _RELATIVE_PERIOD.search(text)):
        raise ObservationsNeeded("financial_scope")
    _check_period(remainder)
    if _NAMED_MONTH.search(text) and (timed or _PERIOD.search(text) or _RELATIVE_PERIOD.search(text)):
        raise ObservationsNeeded("financial_scope")
    values = {}
    units = currency_mentions(text)
    if len(units) > 1:
        raise ObservationsNeeded("financial_scope")

    for match in operands:
        key = match.lastgroup
        if key in values:
            raise ObservationsNeeded("financial_scope")
        values[key] = _observed_spend(_VALUE.search(match[0])[0]) * factors[match.span()]

    remainder = _OPERAND.sub(" ", remainder)
    for pattern in (*_TARGETS.values(), _NAMED_MONTH, _PERIOD, _RELATIVE_PERIOD, _FRAMING):
        remainder = pattern.sub(" ", remainder)
    if remainder.strip(" .,?!:—–"):
        raise ObservationsNeeded("financial_scope")
    return Facts(values, next(iter(units), None), "прямые затраты" in text.casefold())


def _with_previous(text, previous):
    current = _facts(text)
    if not previous or len(previous.encode("utf-8")) >= 597:
        return current
    if not _FOLLOWUP.fullmatch(text):
        return current
    # History must be the immediately preceding scoped user input. Do not copy
    # model numbers or merge partial requests belonging to a different cohort.
    _check_period(previous + " " + text)
    return _facts(previous)


def _rounded(value, *, signed=False):
    result = value.quantize(Decimal("0.01"))
    return ("+" if signed and result > 0 else "") + _fmt(result or Decimal(0))


_MONTH_ORDER = dict(zip(
    "январ феврал март апрел ма июн июл август сентябр октябр ноябр декабр "
    "january february march april may june july august september october november december".split(),
    list(range(12)) * 2, strict=True))


def _change(text):
    _check_scope(text)
    observations = list(_OBSERVATION.finditer(text))
    if len(observations) != 2 or re.search(r"\d|%", _OBSERVATION.sub("", text)):
        raise ObservationsNeeded("change_basis")
    before, after = observations
    start_marker = re.search(r"\b(?:с|from)\s*$", text[:before.start()], re.I)
    ordered = start_marker and re.fullmatch(r"\s*(?:до|to)\s*", text[before.end():after.start()], re.I)
    # Strip only a matched "from <a> to <b>" pair. A stray "up to"
    # inside a named period denotes an upper bound, not an observation.
    remainder = (text[:start_marker.start()] + " " + text[after.end():] if ordered
                 else _OBSERVATION.sub(" ", text))
    for pattern in (*_TARGETS.values(), _NAMED_MONTH, _CHANGE_REQUEST, _FRAMING):
        remainder = pattern.sub(" ", remainder)
    remainder = re.sub(r"\b(?:как|конверси\w*|абсолютн\w*|относительн\w*|"
                       r"how|did|conversion|absolute|relative)\b", " ", remainder, flags=re.I)
    if remainder.strip(" .,?!:—–"):
        raise ObservationsNeeded("change_basis")
    months = [m.casefold() for m, _ in _NAMED_MONTH.findall(text)]
    # For implicit period ordering, require one named measure and a bare
    # amount in each period. Never compare revenue with the next month's cost.
    measures = [key for key, pattern in _TARGETS.items() if pattern.search(text)]
    if len(measures) > 1 or re.search(r"\b(?:расход\w*|затрат\w*|себестоимост\w*|прибыл\w*|"
                                      r"costs?|spend|expenses|profit)\b", text, re.I):
        raise ObservationsNeeded("change_basis")
    if not ordered and not (len(months) == 2 and _MONTH_ORDER[months[0]] < _MONTH_ORDER[months[1]]
                            and len(measures) == 1
                            and _NAMED_MONTH.search(text[:before.start()])
                            and _NAMED_MONTH.search(text[before.end():after.start()])):
        raise ObservationsNeeded("change_basis")

    def unit(value):
        if "%" in value:
            return "п.п."
        if money := currency_mentions(value):
            return next(iter(money))
        return "заказов" if re.search("заказ|order", value, re.I) else "лидов"

    suffix = unit(before[0])
    if suffix != unit(after[0]) or len(currency_mentions(text)) > 1 or currency_mentions(_OBSERVATION.sub("", text)):
        raise ObservationsNeeded("change_basis")
    start, end = (_observed_spend(_VALUE.search(m[0])[0]) for m in observations)
    # Matching suffixes alone do not establish the requested dimension.
    conversion = re.search(r"\b(?:конверси\w*|conversion)\b", text, re.I)
    points = re.search(r"\b(?:процентн\w* пункт\w*|percentage points?)\b", text, re.I)
    if (conversion and measures) or ((conversion or "margin" in measures) and max(start, end) > 100):
        raise ObservationsNeeded("change_basis")
    if conversion or points or set(measures) & {"margin", "roas", "romi"}:
        if suffix != "п.п.":
            raise ObservationsNeeded("change_basis")
    if set(measures) & {"sales", "gross", "cac", "cpa", "aov"} and not currency_mentions(before[0]):
        raise ObservationsNeeded("change_basis")
    delta = end - start
    expr = f"{_fmt(end)} − {_fmt(start)}"
    relative = (f"({expr})/{_fmt(start)} × 100 = {_rounded(delta / start * 100, signed=True)}%"
                if start else "не определена при нулевой базе")
    return (("Абсолютная динамика", f"{expr} = {_rounded(delta, signed=True)} {suffix}"),
            ("Относительная динамика", relative)), "Конечное минус исходное, относительное изменение к исходному"


_RATIOS = {
    "cac": ("CAC", "acquisition", "customers", "Затраты на привлечение / новые клиенты"),
    "roas": ("ROAS", "attributed", "ads", "Атрибутированная выручка / рекламные расходы"),
    "romi": ("ROMI", "incremental", "marketing", "(Инкрементальная валовая прибыль до маркетинга − маркетинг) / маркетинг × 100%"),
    "aov": ("Средний чек", "revenue", "orders", "Выручка / заказы"),
    "cpa": ("CPA", "spend", "actions", "Расходы / целевые действия"),
}


def _calculate(target, facts):
    values, currency = facts.values, facts.currency
    if target in _RATIOS:
        label, top, base, formula = _RATIOS[target]
        if target == "cpa" and "ads" in values:
            top = "ads"
            label = "CPA по рекламным расходам"
        if set(values) != {top, base}:
            raise ObservationsNeeded(target + "_basis")
        n, d = values[top], values[base]
        if not d:
            raise ObservationsNeeded("positive_denominator")
        if target == "romi":
            equation = f"({_fmt(n)} − {_fmt(d)})/{_fmt(d)} × 100 = {_rounded((n - d) / d * 100)}%"
        else:
            suffix = "x" if target == "roas" else f" {currency}"
            equation = f"{_fmt(n)}/{_fmt(d)} = {_rounded(n / d)}{suffix}"
        return ((label, equation),), formula
    if target == "sales":
        if set(values) != {"units", "price"}:
            raise ObservationsNeeded("sales_basis")
        n, price = values["units"], values["price"]
        return (("Выручка", f"{_fmt(n)} × {_fmt(price)} = {_rounded(n * price)} {currency}"),), "Проданные единицы × цена"
    if set(values) == {"revenue", "gross"} and target == "margin":
        revenue, gross = values["revenue"], values["gross"]
        if gross > revenue:
            raise ObservationsNeeded("gross_basis")
        rows = []
        formula = "Валовая прибыль / выручка × 100%"
    elif set(values) == {"revenue", "cogs"}:
        revenue, cost = values["revenue"], values["cogs"]
        gross = revenue - cost
        label = "Валовая прибыль"
        if facts.assume_cogs:
            label += " (прямые затраты приняты за себестоимость)"
        rows = [(label, f"{_fmt(revenue)} − {_fmt(cost)} = {_rounded(gross)} {currency}")]
        formula = "Выручка − себестоимость"
        if target == "margin":
            formula += ", валовая прибыль / выручка × 100%"
    else:
        raise ObservationsNeeded("gross_basis")
    if target == "margin":
        if not revenue:
            raise ObservationsNeeded("positive_denominator")
        rows.append(("Валовая маржинальность", f"{_fmt(gross)}/{_fmt(revenue)} × 100 = {_rounded(gross / revenue * 100)}%"))
    return tuple(rows), formula


def financial_metrics(message: str, previous: str | None = None) -> ObservedMetrics | None:
    text = " ".join(message.split())
    # ROI is outside the closed calculator. Do not silently substitute
    # revenue, marketing return or an unverified conversational answer.
    if _ROI.search(text):
        raise ObservationsNeeded("roi_unsupported")
    requested = [key for key, pattern in _TARGETS.items() if pattern.search(text)]
    change = _CHANGE_REQUEST.search(text) and _OBSERVATION.search(text)
    if not change and (not requested or requested == ["sales"] and not _ASK_SALES.search(text)):
        return None
    with localcontext(Context(prec=50, rounding=ROUND_HALF_UP)):
        if change:
            rows, formula = _change(text)
        else:
            target = requested[0]
            if len(set(requested) & _RATIOS.keys()) > 1:
                raise ObservationsNeeded("financial_scope")
            rows, formula = _calculate(target, _with_previous(text, previous))
    return ObservedMetrics(rows, bool(re.search(r"\b(?:таблиц|table)", text, re.I)), formula)
