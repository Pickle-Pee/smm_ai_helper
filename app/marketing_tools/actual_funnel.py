"""Deterministic stage costs for a single explicitly reported historical cohort."""
from decimal import Decimal
from enum import Enum
import re


class FunnelMetric(str, Enum):
    COST_PER_LEAD = "cost_per_lead"
    COST_PER_BOOKING = "cost_per_booking"
    COST_PER_VISIT = "cost_per_visit"
    COST_PER_SALE = "cost_per_sale"
    LEAD_TO_BOOKING = "lead_to_booking"
    BOOKING_TO_VISIT = "booking_to_visit"
    VISIT_TO_SALE = "visit_to_sale"
    LEAD_TO_SALE = "lead_to_sale"


_FIELDS = {
    "spend": "расход",
    "leads": "заявки",
    "bookings": "записи",
    "visits": "фактические визиты",
    "sales": "продажи",
}
_FORMULAS = {
    FunnelMetric.COST_PER_LEAD: ("Стоимость заявки", "spend", "leads"),
    FunnelMetric.COST_PER_BOOKING: ("Стоимость записи", "spend", "bookings"),
    FunnelMetric.COST_PER_VISIT: ("Стоимость состоявшегося визита", "spend", "visits"),
    FunnelMetric.COST_PER_SALE: ("Стоимость продажи", "spend", "sales"),
    FunnelMetric.LEAD_TO_BOOKING: ("Конверсия заявки в запись", "bookings", "leads"),
    FunnelMetric.BOOKING_TO_VISIT: ("Конверсия записи в визит", "visits", "bookings"),
    FunnelMetric.VISIT_TO_SALE: ("Конверсия визита в продажу", "sales", "visits"),
    FunnelMetric.LEAD_TO_SALE: ("Конверсия заявки в продажу", "sales", "leads"),
}
_AMOUNT = r"(?:[0-9]{1,12}|[0-9]{1,3}(?:[ \u00a0\u202f][0-9]{3}){1,3})(?:[,.][0-9]{1,2})?"
_CURRENCIES = {"₽": "₽", "руб": "₽", "RUB": "₽", "$": "USD", "USD": "USD", "€": "EUR", "EUR": "EUR"}
_STAGE_LABELS = {
    "spend": r"расход(?:ы|ов|а)?",
    "leads": r"(?:заявк(?:а|и|ок)|лид(?:а|ы|ов)?)",
    "bookings": r"запис(?:ь|и|ей)",
    "visits": r"(?:(?:состоявш(?:ихся|иеся)|фактическ(?:их|ие))\s+)?визит(?:а|ы|ов)?",
    "sales": r"продаж(?:а|и)?",
}
_ACTUAL_PERIOD = re.compile(
    r"(?:прошл(?:ый|ую|ые|ом)\s+(?:[0-9]{1,2}\s+)?(?:месяц(?:е|а|ев)?|недел(?:ю|и|ь))|"
    r"период\s+факта\s+.+|за\s+[0-9]{1,2}\s+(?:прошлых\s+)?недел(?:и|ь))"
    r"(?:\s+по\s+одному\s+платному\s+каналу)?", re.I,
)
_NON_ACTUAL = re.compile(r"\b(?:план\w*|прогноз\w*|ожида\w*|будущ\w*|следующ\w*)\b", re.I)


def metric_number(value):
    fixed = format(Decimal(value).quantize(Decimal("0.01")), "f")
    return fixed.rstrip("0").rstrip(".")


def _values(text):
    period, colon, body = (text or "").strip().rstrip(".").partition(":")
    if not colon:
        return None, {}, None
    if not _ACTUAL_PERIOD.fullmatch(period) or _NON_ACTUAL.search(period):
        # A labelled factual period may also be supplied as "Факт, период: …; …".
        match = re.fullmatch(r"факт,?\s+период", period, re.I)
        if match is None:
            return None, {}, None
        period, separator, body = body.partition(";")
        if not separator or not period.strip() or ":" in period or _NON_ACTUAL.search(period):
            return None, {}, None
    values = {}
    currency = None
    for part in re.split(r"\s*;\s*|\s*,\s+из\s+них\s+|\s+и\s+", body.strip(), flags=re.I):
        parsed = False
        for field, label in _STAGE_LABELS.items():
            value_pattern = rf"({_AMOUNT})\s*(₽|RUB|руб\.?|USD|\$|EUR|€)" if field == "spend" else r"([0-9]{1,9})"
            match = re.fullmatch(rf"{value_pattern}\s+{label}", part.strip(), re.I)
            if match is None:
                match = re.fullmatch(rf"{label}\s*:\s*{value_pattern}", part.strip(), re.I)
            if match is None:
                continue
            if field in values:
                return None, {}, None
            values[field] = Decimal(re.sub(r"[ \u00a0\u202f]", "", match[1]).replace(",", "."))
            if field == "spend":
                currency = _CURRENCIES[match[2].upper().rstrip(".") if match[2].upper().rstrip(".") != "РУБ" else "руб"]
            parsed = True
            break
        if not parsed:
            return None, {}, None
    return period.strip(), values, currency


def analyze_actual_funnel(text, requested):
    period, values, currency = _values(text)
    stages = [values[key] for key in ("leads", "bookings", "visits", "sales") if key in values]
    inconsistent = any(previous < following for previous, following in zip(stages, stages[1:]))
    known = "; ".join(f"{_FIELDS[field]} — {metric_number(value)}" + (f" {currency}" if field == "spend" else "")
                      for field, value in values.items())
    report = [f"Фактические данные · {period}: {known}."] if known else []
    for metric in requested:
        label, numerator, denominator = _FORMULAS[FunnelMetric(metric)]
        missing = [field for field in (numerator, denominator) if field not in values]
        if inconsistent:
            report.append(f"{label} — уточните состав одной воронки: на более позднем этапе указан больший объём.")
        elif not period or missing:
            required = missing or (numerator, denominator)
            names = ", ".join(_FIELDS[field] for field in required)
            report.append(f"{label} — нужны фактические данные за один период: {names}.")
        elif not values[denominator]:
            report.append(f"{label} — значение не определено: {_FIELDS[denominator]} — 0.")
        else:
            amount = values[numerator] / values[denominator]
            result = metric_number(amount) + f" {currency}" if numerator == "spend" else metric_number(amount * 100) + "%"
            units = f" {currency}" if numerator == "spend" else ""
            multiplier = "" if numerator == "spend" else " × 100%"
            report.append(f"{label} — {result} ({metric_number(values[numerator])}{units} ÷ "
                          f"{metric_number(values[denominator])}{multiplier}).")
    if period and not inconsistent:
        report.append("Расчёт описывает прошлый период и не прогнозирует результат следующего.")
    return report
