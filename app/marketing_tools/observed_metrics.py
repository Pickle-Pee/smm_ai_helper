"""Deterministic calculations on observed counts, separate from lead forecasts."""
from dataclasses import dataclass
from decimal import Context, Decimal, ROUND_HALF_UP, localcontext
import re

from .business_quantity import currency_mentions


class ObservationsNeeded(ValueError):
    def __init__(self, field):
        self.field = field


@dataclass(frozen=True)
class ObservedMetrics:
    rows: tuple[tuple[str, str], ...]
    table: bool
    formula: str | None = None


_COUNT = r"(?:[0-9]{1,3}(?: [0-9]{3}){1,4}|[0-9]{1,15})"
_AMOUNT = rf"{_COUNT}(?:[.,][0-9]{{1,8}})?"
_START = r"(?<![\w+−–—-])(?<![0-9][., ])"
_MONEY_UNIT = r"(?:₽|руб(?:лей|ля|ль)?|RUB|USD|US\$|EUR|€|\$|GBP|£|KZT|₸|BYN|Br|AED)"
_MONEY_AMOUNT = (r"(?:[0-9]{1,3}(?:,[0-9]{3}){1,4}\.[0-9]{1,8}|[0-9]{1,3}(?:\.[0-9]{3}){1,4},[0-9]{1,8}"
                 rf"|[0-9]{{1,3}}(?:[’'][0-9]{{3}}){{1,4}}(?:[.,][0-9]{{1,8}})?|{_AMOUNT})")
_MONEY = re.compile(_START + rf"({_MONEY_AMOUNT})\s*({_MONEY_UNIT})(?!\w)", re.I)
_PREFIX_MONEY = re.compile(_START + rf"({_MONEY_UNIT})\s*({_MONEY_AMOUNT})(?!\w|[., ][0-9])", re.I)
_RATIO = re.compile(_START + rf"({_COUNT})(?:\s+([а-яёa-z]+))?\s+(?:из|out of)\s+({_COUNT})(?![\w-]|[., ][0-9])", re.I)
_UNITS = {
    "посетители": r"посетител\w*", "обращения": r"обращени\w*",
    "лиды": r"лид(?:а|ов|ы)?|leads?", "заявки": r"заяв(?:ка|ок|ки|ку|ках)",
    "записи": r"запис(?:ей|и|ь|ях)|bookings?", "визиты": r"визит\w*|visits?",
    "продажи": r"продаж(?:а|и|у)?|sales?",
    "покупки": r"покуп(?:ка|ки|ок|ку)|purchases?", "заказы": r"заказ(?:а|ов|ы)?|orders?", "клики": r"клик\w*|clicks?",
}
_UNIT = "|".join(_UNITS.values())
_STAGE = re.compile(
    _START + rf"({_COUNT})\s+(?:состоявшихся\s+)?({_UNIT})\b"
    rf"|\b({_UNIT})\s*[:=]?\s*({_COUNT})(?![\w-]|[., ][0-9])", re.I)
_COST_NAMES = {
    "лиды": "CPL", "заявки": "Стоимость заявки", "записи": "Стоимость записи",
    "продажи": "Стоимость продажи",
    "визиты": "Стоимость визита", "покупки": "Стоимость покупки", "заказы": "Стоимость заказа",
    "обращения": "Стоимость обращения", "клики": "CPC", "посетители": "Стоимость посетителя",
}
_REQUESTED_ACTION = re.compile(
    rf"\b(?:стоимость|стоить?|цена|за|делени[ея] расходов на|cost per)\s+"
    rf"(?:од(?:ного|ной|ин|на|ну)\s+)?({_UNIT})\b", re.I)
_NAMED_MONTH = re.compile(
    r"\b(январ|феврал|март|апрел|ма(?=[йяе]\b)|июн|июл|август|сентябр|октябр|ноябр|декабр|"
    r"january|february|march|april|may|june|july|august|september|october|november|december)\w*\b"
    r"(?:\s+((?:19|20)[0-9]{2})\b)?", re.I)
_PERIOD_UNIT = r"(?:день|дн[яей]|сутки|недел\w*|месяц\w*|квартал\w*|год\w*|лет|days?|weeks?|months?|quarters?|years?)"
_PERIOD = re.compile(rf"\b(?:в|за|на|per|a|each)\s+({_PERIOD_UNIT})\b", re.I)
_YEAR = re.compile(r"\b(?:в|за|на|in|for|during)\s+((?:19|20)[0-9]{2})\b", re.I)
_RELATIVE_PERIOD = re.compile(
    r"\b(?:(прошл|предыдущ|эт|текущ|следующ)\w*\s+(день|дня|недел|месяц|квартал|год)\w*"
    r"|(this|last|next)\s+(day|week|month|quarter|year))\b", re.I)
_DAY = r"(?:0?[1-9]|[12][0-9]|3[01])"
_MONTH = r"(?:0?[1-9]|1[0-2])"
_DATE = rf"(?:{_DAY}\.{_MONTH}\.[0-9]{{4}}|[0-9]{{4}}-{_MONTH}-{_DAY})"
_DATE_RANGE = re.compile(
    rf"(?<![\w+−–—-])(?:{_DATE}\s*[-–—]\s*{_DATE}\b|"
    rf"{_DAY}\s*[-–—]\s*{_DAY}\s+(?:января|февраля|марта|апреля|мая|июня|июля|августа|"
    rf"сентября|октября|ноября|декабря)\b)", re.I)
_STANDALONE_COUNT = re.compile(
    rf"\s*(?:(?:cpl|cpc)\s*:\s*)?(?:за (?:этот же|тот же) период\s+)?(?:(?:получено|получили|итого|результат)\s*:?\s*)?"
    rf"{_COUNT}\s+(?:состоявшихся\s+)?(?:{_UNIT})\s*", re.I)
_STANDALONE_SPEND = re.compile(r"\s*(?:расход[ыа]?|потрачено|потратили|затраты|spend|spent)\s*:?\s*", re.I)
_CONVERSION = re.compile(r"\b(?:конверси\w*|процент\w*|дол[яюи]|conversion)\b", re.I)
_CONVERSION_TARGET = re.compile(rf"\bконверси\w*\s+в\s+({_UNIT})\b", re.I)
_DIVISION = re.compile(_START + rf"({_AMOUNT})\s*[/÷]\s*({_COUNT})(?![\w-]|[., ][0-9])")
_COST = re.compile(r"\b(?:стоимост\w*|стоить?|цен[ау]|делени\w*|cpl|cpc|cost per)\b", re.I)
_PRECISION = re.compile(r"до (одного|двух|тр[её]х|четыр[её]х|[0-6]) зна(?:к|ка|ков)\b", re.I)
_AMBIGUOUS = re.compile(r"\b(?:около|примерно|более|менее|свыше|минимум|максимум|порядка|или|or|about|around|approximately)\b|"
                        r"\b(?:не|минус|плюс|not|minus)\s+[0-9]|"
                        r"[0-9]\s*[-–—+]\s*[0-9]|[+−-]\s*[0-9]|\bот\s+[0-9]+\s+до\b", re.I)
_NON_COUNT = re.compile(
    rf"\s*(?:%|процент\w*\b|percent\b|тыс(?:яч\w*)?\b|млн\b|thousand\b|million\b|{_PERIOD_UNIT}\b)", re.I)
_PERCENTAGE_POINTS = re.compile(r"\b(?:процентн\w* пункт\w*|percentage points?|п\.\s*п\.)", re.I)


def _number(value):
    return Decimal(value.replace(" ", "").replace(",", "."))


def _observed_spend(amount):
    # Observed costs allow fractional cents. A single separator before three
    # digits may be either a grouping mark or a decimal point.
    if re.fullmatch(r"[1-9][0-9]{0,2}[.,][0-9]{3}", amount):
        raise ObservationsNeeded("observed_spend")
    if "," in amount and "." in amount:
        amount = amount.replace("," if amount.rindex(".") > amount.rindex(",") else ".", "")
    return _number(amount.replace("’", "").replace("'", ""))


def _fmt(number):
    return format(number.normalize(), "f").replace(".", ",")


def equation(numerator, denominator, unit, places=None):
    if denominator <= 0:
        raise ObservationsNeeded("positive_denominator")
    if unit == "%" and numerator > denominator:
        raise ObservationsNeeded("cohort_counts")
    with localcontext(Context(prec=34, rounding=ROUND_HALF_UP)):
        value = numerator / denominator
        expression = f"{_fmt(numerator)}/{_fmt(denominator)}"
        if unit == "%":
            value *= 100
            expression += " × 100"
        rounded = value.quantize(Decimal(1).scaleb(-(2 if places is None else places)))
        answer = _fmt(rounded) if places is None else format(rounded, "f").replace(".", ",")
        return f"{expression} = {answer}" + ("%" if unit == "%" else f" {unit}")


def _check_period(text):
    text = _MONEY.sub(" ", text.casefold())
    dates = _NAMED_MONTH.findall(text)
    years = {year for _, year in dates if year} | set(_YEAR.findall(text))
    relative = set(_RELATIVE_PERIOD.findall(text))
    units = {unit[:4] for unit in _PERIOD.findall(text)}
    units.update((ru or en)[:4] for _, ru, _, en in relative)
    if (len({month for month, _ in dates}) > 1 or len(years) > 1 or len(units) > 1
            or len(set(_DATE_RANGE.findall(text))) > 1 or len(relative) > 1):
        raise ObservationsNeeded("cohort_counts")


def _stage_key(name):
    return next(k for k, pattern in _UNITS.items() if re.fullmatch(pattern, name, re.I))


def _stages(text):
    stages = []
    for match in _STAGE.finditer(text):
        if match[4] and (_NON_COUNT.match(text, match.end()) or _MONEY.match(text, match.start(4))):
            raise ObservationsNeeded("cohort_counts")
        count, name = (match[1], match[2]) if match[1] else (match[4], match[3])
        key = _stage_key(name)
        stages.append((key, _number(count)))
    if len(set(key for key, _ in stages)) != len(stages):
        raise ObservationsNeeded("cohort_counts")
    return stages


def _cost_rows(text, places):
    # A separate spend requires its own clause, unit and denominator. Never sum currencies.
    parts = re.split(r"(?<!\bруб)[.!?;\n](?![0-9])", text, flags=re.I)
    if any(currency_mentions(_MONEY.sub(" ", part), beside_number=True) for part in parts):
        # A second unit outside our numeric grammar cannot be dropped.
        raise ObservationsNeeded("observed_spend")
    groups = [part for part in parts if _MONEY.search(part)]
    if not groups:
        raise ObservationsNeeded("observed_spend")
    if len(groups) > 12:
        raise ObservationsNeeded("cohort_counts")
    detached = [i for i, part in enumerate(parts)
                if part not in groups and _STAGE.search(part) and not _RATIO.search(part)]
    if detached:
        # A plain adjacent count may come first. In that case the following
        # spend must also stand alone, with no switch of project or period.
        if (len(groups) != 1 or len(detached) != 1 or abs(detached[0] - parts.index(groups[0])) != 1
                or _STAGE.search(_MONEY.sub(" ", groups[0]))
                or not _STANDALONE_COUNT.fullmatch(parts[detached[0]])):
            raise ObservationsNeeded("cohort_counts")
        if detached[0] < parts.index(groups[0]) and not _STANDALONE_SPEND.fullmatch(_MONEY.sub(" ", groups[0])):
            raise ObservationsNeeded("cohort_counts")
        groups[0] += ". " + parts[detached[0]]
    targets = {_stage_key(match[1]) for match in _REQUESTED_ACTION.finditer(text)}
    cpl = re.search(r"\bcpl\b", text, re.I)
    if re.search(r"\bcpc\b", text, re.I):
        targets.add("клики")
    for group in groups:
        amounts = list(_MONEY.finditer(group))
        if len(amounts) != 1 or re.search(
            r"\b(?:цена продукта|выручк\w*|прибыл\w*|доход\w*|чек|revenue|profit|income)\b", group, re.I
        ):
            raise ObservationsNeeded("cohort_counts")
        _check_period(group if len(groups) > 1 else text)
        amount, currency = amounts[0].groups()
        if currency.lower().startswith("руб"):
            currency = "₽"
        stages = _stages(_MONEY.sub(" ", group))
        wanted = targets.copy()
        if cpl:
            wanted.add("лиды" if any(key == "лиды" for key, _ in stages) else "заявки")
        if not wanted or not wanted.issubset(dict(stages)):
            raise ObservationsNeeded("observed_count")
        label = ""
        if len(groups) > 1:
            prefix = group.partition(":")[0].strip()
            if ":" not in group or len(prefix) > 80 or not prefix:
                raise ObservationsNeeded("cohort_counts")
            label = prefix + " · "
        for key, value in stages:
            if key in wanted:
                yield label + _COST_NAMES[key], equation(_observed_spend(amount), value, currency, places)


def _conversion_rows(text, places):
    _check_period(text)
    if _PERCENTAGE_POINTS.search(text):
        raise ObservationsNeeded("cohort_counts")
    target = _CONVERSION_TARGET.search(text)
    # A requested destination ("в покупку: 12 заявок") is not a reported count.
    text = _CONVERSION_TARGET.sub(" ", text)
    ratios = list(_RATIO.finditer(text))
    if ratios:
        if len(ratios) != 1:
            raise ObservationsNeeded("cohort_counts")
        ratio, = ratios
        if (_NON_COUNT.match(text, ratio.end()) or _MONEY.match(text, ratio.start(1))
                or _MONEY.match(text, ratio.start(3)) or _NON_COUNT.match(text, ratio.end(1))):
            raise ObservationsNeeded("cohort_counts")
        if target and ratio[2] and not re.fullmatch(_UNITS[_stage_key(target[1])], ratio[2], re.I):
            raise ObservationsNeeded("cohort_counts")
        numerator, denominator = _number(ratio[1]), _number(ratio[3])
        # A separate spend clause may have its own counts in a compound report.
        # All other reported stages must agree with the explicit fraction.
        facts = text
        if _COST.search(text):
            facts = "; ".join(part for part in re.split(r"[.!?;\n](?![0-9])", text)
                              if _RATIO.search(part) or not _MONEY.search(part))
        if any(value not in (numerator, denominator) for _, value in _stages(facts)):
            raise ObservationsNeeded("cohort_counts")
        yield "Конверсия", equation(numerator, denominator, "%", places)
        return
    stages = _stages(text)
    if len(stages) < 2:
        raise ObservationsNeeded("conversion_base")
    if target:
        destination = _stage_key(target[1])
        if destination not in dict(stages):
            raise ObservationsNeeded("cohort_counts")
        if len(stages) == 2 and stages[0][0] == destination:
            stages.reverse()
    adjacent = re.search(r"\b(?:соседн\w*|кажд\w+ этап\w*|поэтапн\w*|по этапам)\b", text, re.I)
    overall = re.search(r"\b(?:общ|итогов)\w+ конверси", text, re.I)
    if len(stages) > 2 and not (adjacent or overall):
        raise ObservationsNeeded("cohort_counts")
    if len(stages) == 2 or adjacent:
        for (start, base), (end, count) in zip(stages, stages[1:]):
            yield f"{start} → {end}", equation(count, base, "%", places)
    if len(stages) > 2 and overall:
        yield "Общая конверсия", equation(stages[-1][1], stages[0][1], "%", places)


def observed_metrics(message: str) -> ObservedMetrics | None:
    """Return None for the separate, whole-message forecasting grammar."""
    text = message.replace("\u00a0", " ").replace("\u202f", " ")
    # A user replacing a strategy with a standalone calculation supplies a new
    # cohort. Never borrow amounts or denominators from the discarded strategy.
    _, boundary, latest = text.rpartition("\n\nУточнение пользователя:\n")
    if boundary and re.search(r"\bвместо (?:стратегии|плана)\b", latest, re.I):
        text = latest
    # Normalize before splitting clauses or looking for counts. Otherwise a
    # prefix amount can disappear from a mixed spend or become a stage count.
    text = _PREFIX_MONEY.sub(r"\2 \1", text.replace("د.إ", "AED"))
    conversion = _CONVERSION.search(text)
    divisions = list(_DIVISION.finditer(text))
    cost = _COST.search(text) or (divisions and _REQUESTED_ACTION.search(text))
    if not (conversion or cost) or re.match(r"\s*рассчитай (?:лиды|количество лидов|сколько лидов)\b", text, re.I):
        return None
    if _AMBIGUOUS.search(_DATE_RANGE.sub(" ", text)):
        raise ObservationsNeeded("cohort_counts")
    precision = _PRECISION.search(text)
    places = None
    if precision:
        token = precision[1].casefold().replace("ё", "е")
        places = int(token) if token.isdigit() else ("", "одного", "двух", "трех", "четырех").index(token)
    rows = []
    if conversion:
        rows.extend(_conversion_rows(text, places))
    if cost:
        rows.extend(_cost_rows(text, places))
    if not 1 <= len(rows) <= 12 or len(dict(rows)) != len(rows):
        raise ObservationsNeeded("cohort_counts")
    # An explicit equation must agree with the independently extracted stage counts.
    for division in divisions:
        numerator, denominator = map(_number, division.groups())
        if not denominator:
            raise ObservationsNeeded("positive_denominator")
        if not any(answer.startswith(f"{_fmt(numerator)}/{_fmt(denominator)} ") for _, answer in rows):
            raise ObservationsNeeded("cohort_counts")
    return ObservedMetrics(tuple(rows), bool(re.search(r"\bтаблиц", text, re.I)))
