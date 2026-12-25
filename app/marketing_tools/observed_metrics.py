"""Deterministic calculations on observed counts, separate from lead forecasts."""
from dataclasses import dataclass
from decimal import Context, Decimal, ROUND_HALF_UP, localcontext
import re

from .business_quantity import currency_mentions
from .observation_periods import ObservationsNeeded, align_periods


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
_EVENT = rf"(?:{_UNIT}|оплат(?:а|ы)?|payments?)"
_ABSENT = r"(?:нет|не\s+(?:был[оаи]?|состоял\w*|произошл\w*)|отмен[её]н\w*)"
_RETRACTED_STAGE = re.compile(
    rf"\b(?:{_EVENT}\s+{_ABSENT}|{_ABSENT}\s+(?:ни одной\s+)?{_EVENT})\b", re.I)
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
_CONVERSION = re.compile(r"\b(?:конверси\w*|процент\w*|дол[яюи]|conversion)\b", re.I)
_CORRECTION = re.compile(
    r"\b(?:поправка|исправление|исправляю|уточнение|уточняю|correction)\s*[:.,!]\s*", re.I)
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
    # A range already owns its month. A second named month outside it
    # (even the same month) can denote a different reporting window.
    ranges = set(_DATE_RANGE.findall(text))
    if ranges:
        outside = _DATE_RANGE.sub(" ", text)
        if len(ranges) > 1 or _NAMED_MONTH.search(outside) or _RELATIVE_PERIOD.search(outside):
            raise ObservationsNeeded("cohort_counts")
    dates = _NAMED_MONTH.findall(text)
    years = {year for _, year in dates if year} | set(_YEAR.findall(text))
    relative = set(_RELATIVE_PERIOD.findall(text))
    units = {unit[:4] for unit in _PERIOD.findall(text)}
    units.update((ru or en)[:4] for _, ru, _, en in relative)
    if (len({month for month, _ in dates}) > 1 or len(years) > 1 or len(units) > 1
            or len(relative) > 1 or (relative and dates)):
        raise ObservationsNeeded("cohort_counts")


def _stage_key(name):
    return next(k for k, pattern in _UNITS.items() if re.fullmatch(pattern, name, re.I))


def _stages(text, factors=None):
    stages = []
    for match in _STAGE.finditer(text):
        if match[4] and (_NON_COUNT.match(text, match.end()) or _MONEY.match(text, match.start(4))):
            raise ObservationsNeeded("cohort_counts")
        count, name = (match[1], match[2]) if match[1] else (match[4], match[3])
        key = _stage_key(name)
        stages.append((key, _number(count) * (factors[match.span()] if factors else 1)))
    if len(set(key for key, _ in stages)) != len(stages):
        raise ObservationsNeeded("cohort_counts")
    return stages


_NO_DATA = r"(?:нет (?:данных|сведений)|(?:данных|сведений) нет)"
_EXTERNAL_CONTEXT = r"(?:о|об|про) (?:конкурент\w*|поставщик\w*|рынке|рынок|отрасл\w*)"
_EXTERNAL_GAP = re.compile(
    rf"(?:^|(?<=[.!?;\n]))\s*(?:{_EXTERNAL_CONTEXT} {_NO_DATA}|{_NO_DATA} {_EXTERNAL_CONTEXT})"
    r"\s*(?=[.!?;\n]|$)", re.I,
)
_UNSAFE_BASIS = re.compile(
    r"\b(?:возврат\w*|скидк\w*|refund\w*|returns?|discount\w*|(?<!не )прогноз\w*|планир\w*|ожида\w*|"
    rf"кроме|исключ(?:ени|и|ая)\w*|except|не\s?полн\w*|{_NO_DATA}|неизвестн\w*|отсутству\w*|"
    r"missing|incomplete|unknown|не вошл\w*|(?<!вместо )план(?:а|у|ом|е|ы|ов)?|цел(?:ь|ью|и|ей)|planned|plan|target|"
    r"forecast\w*|projected|expected|планов\w*|до\s+\d+(?!\d|\s+знак)|up to|дополнительно|частичн\w*|"
    r"на канал|на филиал|без уч[её]та|плюс|включая|including|excluding|"
    r"понедельник\w*|вторник\w*|сред[ау]|четверг\w*|пятниц\w*|суббот\w*|воскресень\w*|"
    r"будет(?! стоить)|будут|через день|по будням|по выходным|каждые|через каждые|"
    r"с кажд\w*|на проект|в час|за смену|в смену|сут|смен[ау]|every other|on weekdays|"
    r"друг(?:ого|ом|ой|ая|ие)|разн\w*|another|different|вчера|сегодня|yesterday|today|"
    r"по\s+\d+\s+(?:лид\w*|заяв\w*)\s+на|(?:на|по|для|из)\s+(?:кажд\w*|одн\w*)\s+"
    r"(?:канал\w*|филиал\w*|источник\w*)|(?:per|each)\s+(?:channel|branch|source))\b", re.I)
_SCOPE = re.compile(r"\b(?:проект\w*|воронк\w*|funnels?|филиал\w*|когорт\w*|источник\w*|канал\w*|кампани\w*|магазин\w*|"
                    r"projects?|branches|branch|cohorts?|sources?|channels?|campaigns?|"
                    r"вк|вконтакте|телеграм\w*|telegram|vk|instagram|google|яндекс\w*|facebook)\b", re.I)
_CHANNEL = re.compile(r"(?:канал|channel)\s+[\w-]+", re.I)
_UNIT_SPEND = re.compile(r"\s*(?:за|на|per|/)\s*(?:(?:од\w+|one|1)\s+)?(?:лид\w*|заяв\w*|"
                          r"запис\w*|визит\w*|клик\w*|продаж\w*|lead|booking|visit|click)\b", re.I)


# Unconsumed qualifiers can change the basis just as much as another
# currency. Only discard framing after removing the exact matched facts.
_COST_FRAMING = re.compile(
    r"\b(?:посчитай(?:те)?|рассчитай(?:те)?|вычисли(?:те)?|покажи(?:те)?|сколько|како[йв]|"
    r"какова|какая|стоит|стоить|(?<=сколько )будет|стоимост[ьи]|цена|средн(?:ий|яя)|"
    r"пожалуйста|получили|получено|получив|получали|было|вышло|пришло|пришли|набралось|"
    r"потратил[аи]?|потратили|потрачено|расход(?:ы|а|ов|ах)?|затрат[ыа]?|бюджет|"
    r"рекламн(?:ые|ый)|на рекламу|на продвижение|общ(?:ий|ие)|итого|всего|за|в|и|если|при|"
    r"этот же период|одинаковый период|тот же период|по|(?:офис|кабинет|office|отч[её]т|менеджер|код|номер) №?\s*\d+|вместо стратегии нужен (?:только )?расчёт|"
    r"для тестовой мастерской|тестовом примере|синтетический пример|uat|составили|"
    r"верни|ответь|ответ|одним предложением|деления|число|как|только|арифметик[ау]|арифметическое|"
    r"таблиц[аеу]|округли|рублях|формул\w*|с|cpl|cpc|calculate|compute|what is|what's|"
    r"spend|spent|ad spend|total|in total|and|got|received|please|in|if|for|table|same period)\b", re.I)


def _check_cost_framing(text, spans, *, labeled):
    chars = list(text)
    for start, end in spans:
        chars[start:end] = " " * (end - start)
    rest = "".join(chars)
    if labeled:
        rest = rest.partition(":")[2]
    units = currency_mentions(text)
    if len(units) > 1:
        raise ObservationsNeeded("observed_spend")
    rest = re.sub(rf"\b(?:{_MONEY_UNIT})\b", " ", rest, flags=re.I)
    rest = re.sub(rf"(?:{_DATE_RANGE.pattern})(?:\s+(?:19|20)\d{{2}}(?:\s+года)?)?", " ", rest, flags=re.I)
    for pattern in (_NAMED_MONTH, _YEAR, _RELATIVE_PERIOD, _DIVISION,
                    _PRECISION, _REQUESTED_ACTION, _COST_FRAMING):
        rest = pattern.sub(" ", rest)
    if rest.strip(" \t\n\r.,?!:;—–=()"):
        raise ObservationsNeeded("cohort_counts")


# Only an unqualified sequence establishes an implicit funnel. Keep the
# question and shared context outside it, but never silently skip an
# unknown qualifier between two stages (a cohort, location, partial count).
_STAGE_LINK = re.compile(
    r"\b(?:из них|из которых|из этих заявок|только|по факту|за|в|года?|получили|получено|было|стали|всего|из|и|"
    r"пришл[ои]|закрыли|получали|вышло|состоялось|в том числе|затем|далее|"
    r"in|for|and|of|total|got|received|then)\b", re.I)


_CUSTOMER_GROUP = re.compile(
    r"\b(нов|постоянн|повторн|стар|действующ|new|existing|returning)\w*"
    r"(?=\s+(?:клиент\w*|покупател\w*|customers?)\b|(?:ым|им)\b)", re.I)


def _check_stage_links(remainder, spans):
    # A different population may also frame the chain from both ends.
    if len(set(_CUSTOMER_GROUP.findall(remainder.casefold()))) > 1:
        raise ObservationsNeeded("cohort_counts")
    for (_, end), (start, _) in zip(spans, spans[1:]):
        gap = remainder[end:start]
        for pattern in (_DATE_RANGE, _NAMED_MONTH, _YEAR, _RELATIVE_PERIOD, _STAGE_LINK):
            gap = pattern.sub(" ", gap)
        if gap.replace("->", " ").strip(" \t\r\n.,;=():—–→"):
            raise ObservationsNeeded("cohort_counts")


def _aligned_stages(text, amounts=(), *, labeled=False):
    if len(_SCOPE.findall(re.sub("вымышленный проект", "", text, flags=re.I))) > 1:
        raise ObservationsNeeded("cohort_counts")
    masked = _MONEY.sub(lambda m: " " * len(m[0]), text)
    spans = [m.span() for m in _STAGE.finditer(masked)] + [m.span() for m in amounts]
    factors, remainder = align_periods(text, spans)
    timed = remainder != text
    if timed and (_NAMED_MONTH.search(text) or _RELATIVE_PERIOD.search(text)
                  or _DATE_RANGE.search(text) or _YEAR.search(_MONEY.sub(" ", text))):
        raise ObservationsNeeded("cohort_counts")
    _check_period(remainder)
    if amounts:
        if _RATIO.search(text):
            if not _CONVERSION.search(text):
                raise ObservationsNeeded("cohort_counts")
            # Compound reports may include an independent conversion fraction.
            # Mask its clause, retaining all spend qualifiers at their offsets.
            def framing(match):
                clause = match[0]
                if not _MONEY.search(clause) and (_RATIO.search(clause) or _REQUESTED_ACTION.search(clause)
                                                  or not re.search(r"\d", clause)):
                    return " " * len(clause)
                return clause

            remainder = re.sub(r"[^;.!?\n]+", framing, remainder)
        _check_cost_framing(remainder, spans, labeled=labeled)
    else:
        _check_stage_links(remainder, spans)
    return _stages(masked, factors), factors, timed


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
        # Adjacent facts share the full-message scope and framing checks below.
        if (len(groups) != 1 or len(detached) != 1 or abs(detached[0] - parts.index(groups[0])) != 1
                or _STAGE.search(_MONEY.sub(" ", groups[0]))):
            raise ObservationsNeeded("cohort_counts")
    targets = {_stage_key(match[1]) for match in _REQUESTED_ACTION.finditer(text)}
    cpl = re.search(r"\bcpl\b", text, re.I)
    if re.search(r"\bcpc\b", text, re.I):
        targets.add("клики")
    channels = []
    labels = set()
    for group in groups:
        amounts = list(_MONEY.finditer(group))
        if len(amounts) != 1 or re.search(
            r"\b(?:цена продукта|выручк\w*|прибыл\w*|доход\w*|чек|revenue|profit|income)\b", group, re.I
        ):
            raise ObservationsNeeded("cohort_counts")
        if _UNIT_SPEND.match(group, amounts[0].end()):
            raise ObservationsNeeded("observed_spend")
        if len(groups) == 1:
            group = text
            amounts = list(_MONEY.finditer(group))
        if (not targets and not cpl) or not _STAGE.search(_MONEY.sub(" ", group)):
            raise ObservationsNeeded("observed_count")
        stages, factors, timed = _aligned_stages(group, amounts, labeled=len(groups) > 1)
        spend = _observed_spend(amounts[0][1]) * factors[amounts[0].span()]
        currency = amounts[0][2]
        if currency.lower().startswith("руб"):
            currency = "₽"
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
            if prefix.casefold() in labels:
                raise ObservationsNeeded("cohort_counts")
            labels.add(prefix.casefold())
            label = prefix + " · "
        for key, value in stages:
            if key in wanted:
                yield label + _COST_NAMES[key], equation(spend, value, currency, places)
                if cpl and label and _CHANNEL.fullmatch(prefix) and key == "лиды":
                    if timed:
                        raise ObservationsNeeded("cohort_counts")
                    channels.append((spend, value, currency))
    if len(channels) == len(groups) and len(groups) > 1:
        _check_period(text)
        if (len(currency_mentions(text)) != 1 or _NAMED_MONTH.search(text) or _RELATIVE_PERIOD.search(text)
                or _DATE_RANGE.search(text) or _YEAR.search(text)):
            raise ObservationsNeeded("cohort_counts")
        yield "Общий CPL", equation(sum(x for x, _, _ in channels),
                                   sum(y for _, y, _ in channels), channels[0][2], places)


# A payment log alone says nothing about which leads converted. Accept
# the new pair only when the entire remaining clause binds it to the base.
_PAYMENT = re.compile(_START + rf"({_COUNT})\s+оплат(?:а|ы)?\b", re.I)
_ATTRIBUTED = re.compile(
    r"(?:конверсия\s*:\s*)?(?:получено|получили)?\s*BASE\s*[.,;]\s*"
    r"из (?:этих заявок|них)\s+(?:закрывали\s+)?PAID\s*[.,;]?\s*"
    r"(?:(?:посчитай|рассчитай)(?:те)?\s+(?:итоговую\s+)?конверсию)?[.?!]?", re.I)


def _payment_conversion(text, places):
    base = _STAGE.search(text)
    paid = _PAYMENT.search(text)
    if not base or not base[2] or _stage_key(base[2]) != "заявки" or base.end() > paid.start():
        raise ObservationsNeeded("conversion_base")
    factors, rest = align_periods(text, [base.span(), paid.span()])
    rest = rest[:base.start()] + "BASE" + rest[base.end():paid.start()] + "PAID" + rest[paid.end():]
    if not _ATTRIBUTED.fullmatch(" ".join(rest.split())):
        raise ObservationsNeeded("cohort_counts")
    return equation(_number(paid[1]) * factors[paid.span()], _number(base[1]) * factors[base.span()], "%", places)


def _conversion_rows(text, places):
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
        _check_period(text)
        _, rest = align_periods(text, [ratio.span(1), ratio.span(3)])
        if rest != text or len(_SCOPE.findall(text)) > 1:
            raise ObservationsNeeded("cohort_counts")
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
    if _PAYMENT.search(text):
        if target:
            raise ObservationsNeeded("cohort_counts")
        yield "заявки → оплаты", _payment_conversion(text, places)
        return
    if len(list(_STAGE.finditer(text))) < 2:
        raise ObservationsNeeded("conversion_base")
    stages, _, _ = _aligned_stages(text)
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
    with localcontext(Context(prec=50, rounding=ROUND_HALF_UP)):
        return _observed_metrics(message)


def requested_precision(text):
    precision = _PRECISION.search(text)
    if precision:
        token = precision[1].casefold().replace("ё", "е")
        return int(token) if token.isdigit() else ("", "одного", "двух", "трех", "четырех").index(token)
    return None


def _observed_metrics(message):
    """Return None for the separate, whole-message forecasting grammar."""
    text = message.replace("\u00a0", " ").replace("\u202f", " ")
    # A user replacing a strategy with a standalone calculation supplies a new
    # cohort. Never borrow amounts or denominators from the discarded strategy.
    _, boundary, latest = text.rpartition("\n\nУточнение пользователя:\n")
    if boundary and re.search(r"\bвместо (?:стратегии|плана)\b", latest, re.I):
        text = latest
    if marker := _CORRECTION.match(text.lstrip()):
        text = text.lstrip()[marker.end():]
    # Normalize before splitting clauses or looking for counts. Otherwise a
    # prefix amount can disappear from a mixed spend or become a stage count.
    text = _PREFIX_MONEY.sub(r"\2 \1", text.replace("د.إ", "AED"))
    conversion = _CONVERSION.search(text)
    divisions = list(_DIVISION.finditer(text))
    cost = _COST.search(text) or (divisions and _REQUESTED_ACTION.search(text))
    if not (conversion or cost) or re.match(r"\s*рассчитай (?:лиды|количество лидов|сколько лидов)\b", text, re.I):
        return None
    # A standalone absence of market research does not qualify the
    # owner's counts. Preserve every mixed or unscoped missing-data warning.
    basis = _EXTERNAL_GAP.sub(" ", text)
    if _CORRECTION.search(text) or _AMBIGUOUS.search(_DATE_RANGE.sub(" ", text)) or (
        _UNSAFE_BASIS.search(basis) and (_STAGE.search(text) or _RATIO.search(text))
    ):
        raise ObservationsNeeded("cohort_counts")
    places = requested_precision(text)
    rows = []
    if conversion:
        locations = re.findall(r"\b(?:[вВ]|[иИ]з|[Ii]n|[Ff]rom)\s+([А-ЯЁA-Z]\w+)", text)
        # Capitalization alone cannot identify locations in chat input.
        context = _NAMED_MONTH.sub("…", _CONVERSION_TARGET.sub("…", text.casefold()))
        location_words = set(re.findall(r"\b(?:в|in)\s+([^\W\d_]+)", context)) - {
            "день", "рабочий", "календарный", "неделю", "месяц", "сутки", "течение",
            "процентах", "среднем", "таблице", "таблицу", "a", "the",
        }
        if len(set(locations)) > 1 or len(location_words) > 1:
            raise ObservationsNeeded("cohort_counts")
        rows.extend(_conversion_rows(text, places))
    if cost:
        rows.extend(_cost_rows(text, places))
    # Verbal retractions can follow the last count, outside the stage links.
    if _RETRACTED_STAGE.search(basis) or not 1 <= len(rows) <= 12 or len(dict(rows)) != len(rows):
        raise ObservationsNeeded("cohort_counts")
    # An explicit equation must agree with the independently extracted stage counts.
    for division in divisions:
        numerator, denominator = map(_number, division.groups())
        if not denominator:
            raise ObservationsNeeded("positive_denominator")
        if not any(answer.startswith(f"{_fmt(numerator)}/{_fmt(denominator)} ") for _, answer in rows):
            raise ObservationsNeeded("cohort_counts")
    return ObservedMetrics(tuple(rows), bool(re.search(r"\bтаблиц", text, re.I)))
