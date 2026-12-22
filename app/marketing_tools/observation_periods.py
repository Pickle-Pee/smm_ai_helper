"""Bind observed periods to literal operand spans before applying any formula."""
from dataclasses import dataclass
import re
from bisect import bisect_left

from .business_quantity import _number


class ObservationsNeeded(ValueError):
    def __init__(self, field):
        self.field = field


_UNIT = (r"(?P<work>(?:рабоч\w*|business|working)\s+(?:день|дн\w*|days?))"
         r"|(?P<day>(?:(?:календарн\w*|calendar)\s+)?(?:день|дня|дней|дни|сутки|суток|days?))"
         r"|(?P<week>недел\w*|weeks?)|(?P<month>месяц\w*|months?)"
         r"|(?P<year>год(?:а|ов)?|лет|years?)")
_DURATION = re.compile(
    rf"\b(?:за|на протяжении|в течение|over|during|for|in)\s+"
    rf"(?:(?:всех\s+)?(?P<count>\d+|[а-яёa-z]+(?:[ -][а-яёa-z]+)??)\s+)?(?:{_UNIT})\b", re.I)
_RATE = re.compile(
    rf"(?:\b(?:в|кажд\w*|per|a|each|every)\s+|/\s*)(?:{_UNIT})\b"
    r"|\b(?:(?P<daily>ежедневно|ежесуточно|daily)|(?P<weekly>еженедельно|weekly)"
    r"|(?P<monthly>ежемесячно|monthly)|(?P<yearly>ежегодно|yearly|annually))\b", re.I)
_TOTAL = re.compile(r"\b(?:общ(?:ий|ие|ая|его)|всего|итого|суммарн\w*|total|in total|overall)\b", re.I)
_BOUNDARY = re.compile(r"[,;.!?\n]|\b(?:и|and)\b", re.I)
_UNBOUND = re.compile(
    r"\b(?:ежед\w*|еженед\w*|ежемес\w*|ежегод\w*|every|each|дневн\w*|суточн\w*|недельн\w*|месячн\w*|"
    r"в сутки|за период|рабоч\w* д\w*|weekdays?|(?<!cost )per|кажд\w* (?:день|недел\w*|месяц)|"
    r"(?:за|в|на)\s+(?:\w+\s+)?(?:день|дней|дня|недел\w*|месяц\w*|квартал\w*)|"
    r"\d+\s*(?:дней|дня|недел\w*|месяц\w*|days?|weeks?|months?))\b", re.I)


@dataclass(frozen=True)
class Basis:
    frequency: str | None = None
    duration: tuple[str, int] | None = None
    total: bool = False


def _owner(match, spans, text):
    """Suffix until a clause boundary, prefix thereafter. Never detach a trailing fact."""
    i = bisect_left(spans, (match.end(),))
    if i and match.start() < spans[i-1][1]:
        raise ObservationsNeeded("cohort_counts")
    if i and not _BOUNDARY.search(text, spans[i-1][1], match.start()):
        return i - 1
    if i == len(spans):
        raise ObservationsNeeded("cohort_counts")
    return i


def _span(match):
    raw = match["count"]
    count = _number(raw.casefold().replace("ё", "е")) if raw and raw.lower() not in ("a", "an") else 1
    if not count or count > 999999 or count != int(count):
        raise ObservationsNeeded("cohort_counts")
    unit = match.lastgroup
    return ("day", int(count) * 7) if unit == "week" else (unit, int(count))


def _factor(rate, duration):
    if not rate:
        return 1
    unit, count = duration
    if rate == unit:
        return count
    if rate == "week" and unit == "day" and count % 7 == 0:
        return count // 7
    raise ObservationsNeeded("cohort_counts")


def align_periods(text, spans, *, ratio=True):
    """Return exact integer multipliers keyed by span, plus unconsumed scope.

    Only equal frequencies cancel. Mixing rates with totals needs an explicit
    common window and evidence that the other amount is a total in that window.
    """
    text = re.sub(r"\bв среднем за\b", lambda m: "в".ljust(len(m[0])), text, flags=re.I)
    spans = sorted(spans)
    clean = list(text)
    attrs = [dict() for _ in spans]
    for pattern, key in ((_DURATION, "duration"), (_RATE, "frequency"), (_TOTAL, "total")):
        if key == "total" and not any("frequency" in item for item in attrs):
            continue
        for match in pattern.finditer("".join(clean)):
            item = attrs[_owner(match, spans, text)]
            if key != "total" and key in item:
                raise ObservationsNeeded("cohort_counts")
            if key == "duration":
                item[key] = _span(match)
            elif key == "frequency":
                item[key] = {"daily": "day", "weekly": "week", "monthly": "month",
                             "yearly": "year"}.get(match.lastgroup, match.lastgroup)
            else:
                item[key] = True
            clean[match.start():match.end()] = " " * len(match[0])
    # "по 3 заказа" is distributive, never an unqualified total.
    for (start, _), item in zip(spans, attrs):
        if prefix := re.search(r"\bпо\s+$", text[:start], re.I):
            if "frequency" not in item:
                raise ObservationsNeeded("cohort_counts")
            clean[prefix.start():start] = " " * len(prefix[0])
    remainder = "".join(clean)
    if _UNBOUND.search(remainder):
        raise ObservationsNeeded("cohort_counts")
    bases = [Basis(**item) for item in attrs]
    durations = {b.duration for b in bases if b.duration}
    rates = {b.frequency for b in bases}
    if len(durations) > 1 or any(b.total and b.frequency for b in bases):
        raise ObservationsNeeded("cohort_counts")
    factors = dict.fromkeys(spans, 1)
    if len(rates) > 1 or (not ratio and rates - {None}):
        if not durations or any(not (b.frequency or b.duration or b.total) for b in bases):
            raise ObservationsNeeded("cohort_counts")
        duration, = durations
        factors = {span: _factor(b.frequency, duration) for span, b in zip(spans, bases)}
    return factors, remainder
