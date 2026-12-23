"""Resolve a short, contiguous sequence of user corrections before arithmetic."""
import re

from .business_quantity import currency_mentions
from .financial_metrics import (
    _METRICS, _NON_CALCULATION, _OPERAND, asks_for_observations, standalone_question,
)
from .observation_periods import _DURATION
from .observed_metrics import (
    ObservationsNeeded, _CORRECTION, _DATE_RANGE, _DIVISION, _EXTERNAL_GAP, _MONEY, _NAMED_MONTH,
    _PAYMENT, _PRECISION, _RATIO, _RETRACTED_STAGE, _STAGE, _YEAR, _stage_key,
)


# Reuse the calculator's complete operand patterns. Revisions must be simpler
# than new calculations: two unqualified totals, each with a unique role.
_FIELD = re.compile(rf"{_OPERAND.pattern}|(?P<stage>{_STAGE.pattern})|(?P<money>{_MONEY.pattern})", re.I)
_MEASURE = re.compile(
    rf"\b(?:cpl|cpc|конверси\w*|conversion|{'|'.join(_METRICS.values())})\b", re.I)
_LINK = re.compile(r"\b(?:посчитай(?:те)?|рассчитай(?:те)?|како[йв]|какая|какова|calculate|при|и|из них|из|and|out of)\b", re.I)
_REPEAT = re.compile(rf"(?:а )?(?:посчитай |рассчитай )?({_MEASURE.pattern})\s*\?", re.I)
_RETRACTION = re.compile(r"\b(?:нет|не|отмен[её]н\w*|ошибочн\w*|no|not|cancelled)\b", re.I)


def _role(field):
    if field.lastgroup == "stage":
        stage = _STAGE.fullmatch(field[0])
        return _stage_key(stage[2] or stage[3])
    return "spend" if field.lastgroup == "money" else field.lastgroup


def _measure(text):
    rest = _FIELD.sub(lambda m: " " * len(m[0]), text)
    measures = list(_MEASURE.finditer(rest))
    if len(measures) > 1 or _LINK.sub("", _MEASURE.sub(" ", rest)).strip(" \t\r\n.,:?!"):
        raise ObservationsNeeded("financial_scope")
    return measures[0] if measures else None


def is_calculation_edit(message, previous):
    if _NON_CALCULATION.search(message):
        return False
    marker = _CORRECTION.match(message.lstrip())
    if not marker:
        return bool(previous and _RETRACTED_STAGE.search(message) and asks_for_observations(previous))
    if previous and asks_for_observations(previous):
        return True
    # A rejected correction can leave no usable history. A single labeled
    # observation still needs a local clarification, never model arithmetic.
    field = _FIELD.fullmatch(message.lstrip()[marker.end():].strip(" \t\r\n.?!"))
    return bool(field and field.lastgroup not in {"money", "price"})


def revised_question(message, previous):
    """A complete restatement starts fresh. A partial edit must replace one known total."""
    if previous and len(previous.encode("utf-8")) >= 597:
        previous = None  # The accepted Workspace excerpt may have been truncated.
    if previous:
        previous = standalone_question(previous) or previous
    if previous and (match := _REPEAT.fullmatch(message.strip())):
        try:
            metric = _measure(previous)
        except ObservationsNeeded:
            # The financial follow-up path also handles fully scoped periods.
            return message
        if metric and metric[0].casefold() == match[1].casefold():
            return previous
    marker = _CORRECTION.match(message.lstrip())
    if not marker:
        return message
    current = message.lstrip()[marker.end():].strip()
    if standalone := standalone_question(current):
        return standalone
    if _STAGE.search(current) or _RATIO.search(current) or _PAYMENT.search(current):
        # A later unbound number may retract a previous count. Ordinary
        # stage-link validation alone cannot see text after the final stage.
        remainder = current
        for pattern in (_RATIO, _FIELD, _PAYMENT, _DATE_RANGE, _NAMED_MONTH, _YEAR, _DURATION, _PRECISION, _DIVISION):
            remainder = pattern.sub(" ", remainder)
        if re.search(r"\d", remainder) or _RETRACTION.search(_EXTERNAL_GAP.sub(" ", current)):
            raise ObservationsNeeded("financial_scope")
    if not previous or not asks_for_observations(previous):
        return current
    edits = list(_FIELD.finditer(current))
    if len(edits) > 1 or _RATIO.search(current) or _PAYMENT.search(current):
        # A restatement can retain the question, never the old values.
        if not asks_for_observations(current) and (metric := _measure(previous)):
            return f"{metric[0]}: {current}"
        return current
    if len(edits) != 1:
        raise ObservationsNeeded("financial_scope")
    target = _measure(current)
    original = _measure(previous)
    fields = list(_FIELD.finditer(previous))
    if (len(fields) != 2 or not original or _role(fields[0]) == _role(fields[1])
            or len(currency_mentions(previous + " " + current)) > 1):
        raise ObservationsNeeded("financial_scope")
    edit, = edits
    replaced = next((field for field in fields if _role(field) == _role(edit)), None)
    if not replaced:
        raise ObservationsNeeded("financial_scope")
    # Keep operand order, including “sales out of leads”. Revalidate the
    # resulting literal with the normal scope, units and denominator checks.
    replacements = [(replaced.span(), edit[0])]
    if target:
        replacements.append((original.span(), target[0]))
    updated = previous
    for (start, end), value in sorted(replacements, reverse=True):
        updated = updated[:start] + value + updated[end:]
    return updated


def calculation_history(user_turns):
    """Fold only adjacent explicit edits. An invalid edit is a hard boundary."""
    previous = None
    for message in user_turns[-4:]:
        if not message or len(message.encode("utf-8")) >= 597:
            previous = None
            continue
        try:
            previous = revised_question(message, previous)
        except ObservationsNeeded:
            previous = None
    return previous if previous and previous.strip() and len(previous.encode("utf-8")) < 597 else None
