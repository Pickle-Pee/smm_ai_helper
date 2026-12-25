"""Deterministic stage costs for a single explicitly reported historical cohort."""
from datetime import date
from decimal import Context, Decimal, ROUND_HALF_UP, localcontext
from enum import Enum
import re

from .observed_metrics import equation

MAX_FUNNEL_METRICS = 8


class FunnelMetric(str, Enum):
    COST_PER_LEAD = "cost_per_lead"
    COST_PER_BOOKING = "cost_per_booking"
    COST_PER_VISIT = "cost_per_visit"
    COST_PER_SALE = "cost_per_sale"
    LEAD_TO_BOOKING = "lead_to_booking"
    BOOKING_TO_VISIT = "booking_to_visit"
    VISIT_TO_SALE = "visit_to_sale"
    LEAD_TO_SALE = "lead_to_sale"
    REGISTRATION_TO_ATTENDANCE = "registration_to_attendance"
    ATTENDANCE_TO_PURCHASE = "attendance_to_purchase"
    REGISTRATION_TO_PURCHASE = "registration_to_purchase"
    INQUIRY_TO_ESTIMATE = "inquiry_to_estimate"
    ESTIMATE_TO_PAID_ORDER = "estimate_to_paid_order"
    INQUIRY_TO_PAID_ORDER = "inquiry_to_paid_order"
    LEAD_TO_QUALIFIED_LEAD = "lead_to_qualified_lead"
    INQUIRY_TO_QUALIFIED_INQUIRY = "inquiry_to_qualified_inquiry"
    QUALIFIED_INQUIRY_TO_ORDER = "qualified_inquiry_to_order"
    QUALIFIED_INQUIRY_TO_MEASUREMENT = "qualified_inquiry_to_measurement"
    MEASUREMENT_TO_CONTRACT = "measurement_to_contract"
    LEAD_TO_VISIT = "lead_to_visit"
    BOOKING_REQUEST_TO_BOOKING = "booking_request_to_booking"
    SESSION_TO_PAID_ORDER = "session_to_paid_order"
    PAID_ORDER_RETURN_RATE = "paid_order_return_rate"
    DEMO_REQUEST_TO_DEMO = "demo_request_to_demo"
    DEMO_TO_QUALIFIED_DEMO = "demo_to_qualified_demo"
    QUALIFIED_DEMO_TO_PAID_TEAM = "qualified_demo_to_paid_team"


_FIELDS = {
    "spend": "расход",
    "sessions": "сессии",
    "returns": "возвраты",
    "leads": "заявки",
    "qualified_leads": "квалифицированные заявки",
    "booking_requests": "запросы на запись",
    "bookings": "записи",
    "visits": "фактические визиты",
    "registrations": "регистрации",
    "attendees": "участники",
    "purchases": "покупки",
    "sales": "продажи",
    "inquiries": "запросы",
    "qualified_inquiries": "квалифицированные запросы",
    "orders": "заказы",
    "measurements": "замеры",
    "contracts": "заключённые договоры",
    "estimates": "оценки стоимости",
    "paid_orders": "оплаченные заказы",
    "demo_requests": "заявки на демо",
    "demos": "состоявшиеся демо",
    "qualified_demos": "квалифицированные демо",
    "paid_teams": "платные команды",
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
    FunnelMetric.REGISTRATION_TO_ATTENDANCE: ("Явка зарегистрированных", "attendees", "registrations"),
    FunnelMetric.ATTENDANCE_TO_PURCHASE: ("Конверсия участника в покупку", "purchases", "attendees"),
    FunnelMetric.REGISTRATION_TO_PURCHASE: ("Конверсия регистрации в покупку", "purchases", "registrations"),
    FunnelMetric.INQUIRY_TO_ESTIMATE: ("Конверсия запроса в оценку стоимости", "estimates", "inquiries"),
    FunnelMetric.ESTIMATE_TO_PAID_ORDER: ("Конверсия оценки стоимости в оплаченный заказ", "paid_orders", "estimates"),
    FunnelMetric.INQUIRY_TO_PAID_ORDER: ("Конверсия запроса в оплаченный заказ", "paid_orders", "inquiries"),
    FunnelMetric.LEAD_TO_QUALIFIED_LEAD: ("Доля квалифицированных заявок", "qualified_leads", "leads"),
    FunnelMetric.INQUIRY_TO_QUALIFIED_INQUIRY: ("Доля квалифицированных запросов", "qualified_inquiries", "inquiries"),
    FunnelMetric.QUALIFIED_INQUIRY_TO_ORDER: ("Доля заказов среди квалифицированных запросов", "orders", "qualified_inquiries"),
    FunnelMetric.QUALIFIED_INQUIRY_TO_MEASUREMENT: ("Доля замеров среди квалифицированных обращений", "measurements", "qualified_inquiries"),
    FunnelMetric.MEASUREMENT_TO_CONTRACT: ("Конверсия замера в договор", "contracts", "measurements"),
    FunnelMetric.LEAD_TO_VISIT: ("Конверсия заявки в состоявшийся визит", "visits", "leads"),
    FunnelMetric.BOOKING_REQUEST_TO_BOOKING: ("Доля запросов, перешедших в запись", "bookings", "booking_requests"),
    FunnelMetric.SESSION_TO_PAID_ORDER: ("Конверсия сессии в оплаченный заказ", "paid_orders", "sessions"),
    FunnelMetric.PAID_ORDER_RETURN_RATE: ("Доля возвратов", "returns", "paid_orders"),
    FunnelMetric.DEMO_REQUEST_TO_DEMO: ("Доля состоявшихся демо", "demos", "demo_requests"),
    FunnelMetric.DEMO_TO_QUALIFIED_DEMO: ("Доля квалифицированных демо", "qualified_demos", "demos"),
    FunnelMetric.QUALIFIED_DEMO_TO_PAID_TEAM: ("Доля платных команд среди квалифицированных демо", "paid_teams", "qualified_demos"),
}
_QUALIFICATION_METRICS = (
    FunnelMetric.LEAD_TO_QUALIFIED_LEAD,
    FunnelMetric.INQUIRY_TO_QUALIFIED_INQUIRY,
    FunnelMetric.QUALIFIED_INQUIRY_TO_ORDER,
)
_VISIT_STAGES = ("leads", "bookings", "visits", "sales")
_WEBINAR_STAGES = ("registrations", "attendees", "purchases")
_ESTIMATE_STAGES = ("inquiries", "estimates", "paid_orders")
_MEASUREMENT_STAGES = ("inquiries", "qualified_inquiries", "measurements", "contracts")
_ECOMMERCE_STAGES = ("sessions", "paid_orders", "returns")
_DEMO_STAGES = ("demo_requests", "demos", "qualified_demos", "paid_teams")
_CONSISTENCY_PATHS = (
    _VISIT_STAGES, _WEBINAR_STAGES, _ESTIMATE_STAGES, _MEASUREMENT_STAGES, _DEMO_STAGES,
    _ECOMMERCE_STAGES, ("leads", "qualified_leads"), ("booking_requests", "bookings"),
    ("inquiries", "qualified_inquiries", "orders"),
)
_PRESERVED_METRICS = (
    *_QUALIFICATION_METRICS, FunnelMetric.LEAD_TO_VISIT, FunnelMetric.BOOKING_REQUEST_TO_BOOKING,
    FunnelMetric.QUALIFIED_INQUIRY_TO_MEASUREMENT, FunnelMetric.MEASUREMENT_TO_CONTRACT,
    FunnelMetric.DEMO_REQUEST_TO_DEMO, FunnelMetric.DEMO_TO_QUALIFIED_DEMO, FunnelMetric.QUALIFIED_DEMO_TO_PAID_TEAM,
    FunnelMetric.SESSION_TO_PAID_ORDER, FunnelMetric.PAID_ORDER_RETURN_RATE,
)
_AMOUNT = r"(?:[0-9]{1,12}|[0-9]{1,3}(?:[ \u00a0\u202f][0-9]{3}){1,3})(?:[,.][0-9]{1,2})?"
_CURRENCIES = {"₽": "₽", "руб": "₽", "RUB": "₽", "$": "USD", "USD": "USD", "€": "EUR", "EUR": "EUR"}
_STAGE_LABELS = {
    "spend": r"расход(?:ы|ов|а)?",
    "sessions": r"сесси(?:я|и|й)",
    "returns": r"возврат(?:а|ы|ов)?\s+из\s+этих\s+(?:оплаченных\s+)?заказов",
    "leads": r"(?:входящ(?:ая|ие|их)\s+)?(?:заяв(?:ка|ки|ок)|лид(?:а|ы|ов)?)",
    "qualified_leads": r"квалифицированн(?:ая|ые|ых)\s+(?:заяв(?:ка|ки|ок)|лид(?:а|ы|ов)?)",
    "booking_requests": r"запрос(?:а|ы|ов)?\s+на\s+запись",
    "bookings": r"(?:нов(?:ая|ые|ых)\s+)?запис(?:ь|и|ей)(?:\s+на\s+пробное\s+занятие)?",
    "visits": r"(?:(?:состоявш(?:ихся|иеся)|фактическ(?:их|ие)|пробн(?:ых|ые))\s+)?визит(?:а|ы|ов)?",
    "registrations": r"регистрац(?:ия|ии|ий)(?:\s+на\s+(?:вводный\s+)?вебинар)?",
    "attendees": r"участник(?:а|и|ов)",
    "purchases": r"покуп(?:ка|ки|ок)",
    "sales": r"продаж(?:а|и)?",
    "inquiries": r"(?:входящ(?:ий|ие|их)\s+)?(?:запрос(?:а|ы|ов)?|обращени(?:е|я|й))",
    "qualified_inquiries": r"квалифицированн(?:ый|ые|ых)\s+(?:запрос(?:а|ы|ов)?|обращени(?:е|я|й))",
    "orders": r"заказ(?:а|ы|ов)?",
    "measurements": r"замер(?:а|ы|ов)?",
    "contracts": r"(?:заключ[её]нн(?:ый|ые|ых)\s+)?договор(?:а|ы|ов)?\s+из\s+этих\s+замеров",
    "estimates": r"оцен(?:ка|ки|ок)\s+стоимости",
    "paid_orders": r"оплаченн(?:ый|ых|ые)\s+заказ(?:а|ы|ов)?",
    "demo_requests": r"заяв(?:ка|ки|ок)\s+на\s+демо",
    "demos": r"состоявш(?:ееся|иеся|ихся)\s+демо",
    "qualified_demos": r"квалифицированн(?:ое|ые|ых)\s+демо",
    "paid_teams": r"платн(?:ая|ые|ых)\s+команд(?:а|ы)?",
}
_PERIOD_COUNT = r"(?:0?[1-9]|[1-9][0-9])"
_RELATIVE_PERIOD = (
    rf"(?:(?:за\s+)?прошл(?:ый|ую|ые|ом)\s+(?:{_PERIOD_COUNT}\s+)?(?:месяц(?:е|а|ев)?|недел(?:ю|и|ь))|"
    rf"за\s+{_PERIOD_COUNT}\s+(?:прошлых\s+)?недел(?:и|ь)|последние\s+{_PERIOD_COUNT}\s+недел(?:и|ь)|"
    rf"предыдущие\s+{_PERIOD_COUNT}\s+недел(?:и|ь)(?:\s+в\s+(?:этих|указанных)\s+городах)?|"
    rf"прошлый\s+квартал|прошлом\s+квартале|"
    rf"(?:предыдущий|прошлый)\s+поток|пилот\s+за\s+{_PERIOD_COUNT}\s+недел(?:и|ь))"
)
_SINGLE_CHANNEL = (r"(?:\s+по\s+одному\s+платному\s+каналу|"
                   r",\s*(?:канал|когорта)\s+[\w-]{1,32})?")
_MONTH_NAME = r"(?:январь|февраль|март|апрель|май|июнь|июль|август|сентябрь|октябрь|ноябрь|декабрь)"
_YEAR = r"[1-9][0-9]{3}"
_ISO_MONTH = rf"{_YEAR}-(?:0[1-9]|1[0-2])"
_ISO_DATE = rf"{_ISO_MONTH}-[0-9]{{2}}"
# A labelled period still has to identify one cohort. Free text can attach
# different periods to different metrics even inside a single period label.
_SINGLE_PERIOD = (
    rf"(?:{_RELATIVE_PERIOD}|{_MONTH_NAME}(?:\s+{_YEAR})?|{_ISO_MONTH}|(?P<day>{_ISO_DATE})|"
    rf"с\s+(?P<start>{_ISO_DATE})\s+по\s+(?P<end>{_ISO_DATE})){_SINGLE_CHANNEL}"
)
_LABELLED_PERIOD = re.compile(_SINGLE_PERIOD, re.I)
_ACTUAL_PERIOD = re.compile(
    rf"(?:{_RELATIVE_PERIOD}{_SINGLE_CHANNEL}|период\s+факта\s+{_SINGLE_PERIOD})", re.I,
)


def _dates_valid(period_match):
    try:
        if period_match["start"] is not None:
            return date.fromisoformat(period_match["start"]) <= date.fromisoformat(period_match["end"])
        if period_match["day"] is not None:
            date.fromisoformat(period_match["day"])
    except ValueError:
        return False
    return True


def metric_number(value):
    fixed = format(Decimal(value).quantize(Decimal("0.01")), "f")
    return fixed.rstrip("0").rstrip(".")


def _values(text, *, named=False):
    text = re.sub(r"^исходные\s+метрики\s*:\s*", "", (text or "").strip(), count=1, flags=re.I)
    period, colon, body = text.rstrip(".").partition(":")
    if not colon:
        return None, {}, None
    period_match = _ACTUAL_PERIOD.fullmatch(period)
    if named and not period_match:
        period_match = _LABELLED_PERIOD.fullmatch(period)
    if period_match is None:
        # A labelled factual period may also be supplied as "Факт, период: …; …".
        if not re.fullmatch(r"факт,?\s+период", period, re.I):
            return None, {}, None
        period, separator, body = body.partition(";")
        if not separator:
            return None, {}, None
        period_match = _LABELLED_PERIOD.fullmatch(period.strip())
    if period_match is None or not _dates_valid(period_match):
        return None, {}, None
    values = {}
    currency = None
    for part in re.split(r"\s*;\s*|\s*,\s+(?:из\s+них\s+)?|\s+и\s+", body.strip(), flags=re.I):
        parsed = False
        for field, label in _STAGE_LABELS.items():
            if field == "qualified_leads" and "leads" in values:
                label += r"|соответствовал(?:а|и)?\s+критериям"
            if field == "qualified_inquiries" and "inquiries" in values:
                label += r"|квалифицированн(?:ый|ые|ых)|соответствовал(?:о|а|и)?\s+требованиям"
            if field == "measurements" and "qualified_inquiries" not in values:
                continue
            if field == "contracts" and "measurements" not in values:
                continue
            if field == "qualified_demos" and "demos" in values:
                label += r"|квалифицированн(?:ое|ые|ых)"
            if field == "paid_teams":
                if "qualified_demos" not in values:
                    continue
                demo_count = metric_number(values["qualified_demos"])
                label += rf"\s+среди\s+этих\s+{demo_count}"
            if field == "visits":
                if "bookings" in values:
                    label += r"|посещени(?:е|я|й)"
                if "leads" in values:
                    label = rf"(?:{label})(?:\s+по\s+тем\s+же\s+заявкам)?"
            if field == "sales" and "visits" in values:
                label += r"(?:\s+среди\s+этих\s+посетителей)?"
            if field == "orders":
                if "qualified_inquiries" not in values:
                    continue
                qualified_count = metric_number(values["qualified_inquiries"])
                label += rf"\s+(?:из|среди)\s+этих\s+{qualified_count}"
            if field == "purchases" and "attendees" in values:
                label += r"(?:\s+от\s+этих\s+участников)?"
            if field == "returns" and "paid_orders" not in values:
                continue
            if field == "paid_orders" and "estimates" in values:
                estimate_count = metric_number(values["estimates"])
                label += rf"(?:\s+среди\s+этих\s+{estimate_count}\s+оцен(?:ок|ки)(?:\s+стоимости)?)?"
            value_pattern = rf"({_AMOUNT})\s*(₽|RUB|руб\.?|USD|\$|EUR|€)" if field == "spend" else r"([0-9]{1,9}|[0-9]{1,3}(?:[ \u00a0\u202f][0-9]{3}){1,2})"
            match = re.fullmatch(rf"{value_pattern}\s+(?:{label})", part.strip(), re.I)
            if match is None:
                match = re.fullmatch(rf"(?:{label})\s*:\s*{value_pattern}", part.strip(), re.I)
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
    if sum(not values.keys().isdisjoint(cohort) for cohort in (
        (*_VISIT_STAGES, "qualified_leads", "booking_requests"), _WEBINAR_STAGES, _DEMO_STAGES,
        (*_ESTIMATE_STAGES, *_MEASUREMENT_STAGES, "orders"),
    )) > 1:
        return None, {}, None
    if not values.keys().isdisjoint(("sessions", "returns")) and not values.keys() <= set(_ECOMMERCE_STAGES):
        return None, {}, None
    if "measurements" in values and not values.keys().isdisjoint(("estimates", "paid_orders", "orders")):
        return None, {}, None
    return period.strip(), values, currency


def _inconsistent_stages(values):
    for path in _CONSISTENCY_PATHS:
        stages = [values[key] for key in path if key in values]
        if any(previous < following for previous, following in zip(stages, stages[1:])):
            return True
    return False


def preserve_historical_funnel(message, actual_funnel, metrics):
    """Keep supported historical transitions when the strategy intent omits them."""
    if _values(actual_funnel)[0]:
        candidate = actual_funnel
    else:
        cohorts = []
        # An interpreter excerpt may include a nonnumeric source note after the
        # cohort. Prefer its scope over scanning other parts of the request.
        for line in (actual_funnel or message).splitlines():
            line = line.strip()
            period, _, _ = _values(line)
            if period:
                cohorts.append(line)
                continue
            for sentence in re.split(r"(?<=\.)\s+", line):
                if _values(sentence)[0]:
                    cohorts.append(sentence)
        if len(cohorts) != 1:
            return actual_funnel, metrics
        candidate, = cohorts
    _, values, _ = _values(candidate)
    if _inconsistent_stages(values):
        return actual_funnel, metrics
    observed = tuple(metric for metric in _PRESERVED_METRICS
                     if all(field in values for field in _FORMULAS[metric][1:]))
    if {"bookings", "visits", "sales"} <= values.keys():
        observed += (FunnelMetric.BOOKING_TO_VISIT, FunnelMetric.VISIT_TO_SALE)
    if not observed:
        return actual_funnel, metrics
    if "demo_requests" in values:
        # A demo application, completed demo and paid team are their own stages.
        metrics = tuple(metric for metric in metrics
                        if all(field in _DEMO_STAGES for field in _FORMULAS[metric][1:]))
    if "measurements" in values:
        metrics = tuple(metric for metric in metrics
                        if all(field in _MEASUREMENT_STAGES for field in _FORMULAS[metric][1:]))
    compatible = tuple(metric for metric in metrics if metric not in _PRESERVED_METRICS or metric in observed)
    return candidate, tuple(dict.fromkeys((*compatible, *observed)))[:MAX_FUNNEL_METRICS]


def historical_booking_basis(text: str | None) -> tuple[Decimal, Decimal, str] | None:
    """Preserve the spend, count and currency only for an internally consistent historical cohort."""
    period, values, currency = _values(text)
    if not period or not currency or not values.get("bookings") or not values.get("spend"):
        return None
    if _inconsistent_stages(values):
        return None
    return values["spend"], values["bookings"], currency


_DIALOGUE_COHORT = re.compile(
    rf"^(?:Исходные метрики:\s*)?(?P<period>{_RELATIVE_PERIOD}):\s*"
    r"(?P<base>[1-9][0-9]{0,8})\s+(?:первичн(?:ый|ых|ые)\s+)?диалог(?:а|ов)?[,;]\s*"
    r"(?P<link>из них\s+)?(?P<paid>[0-9]{1,9})\s+"
    r"(?:оплат(?:а|ы)?|оплаченн(?:ая|ые|ых)\s+консультаци(?:я|и|й))"
    r"(?(link)|\s+из этих диалогов)\.?[ \t]*$", re.I | re.M,
)


def dialogue_payment_report(message: str) -> tuple[str, ...]:
    """Preserve a single explicit past cohort without inferring sales from bookings."""
    matches = list(_DIALOGUE_COHORT.finditer(message))
    if len(matches) != 1:
        return ()
    cohort, = matches
    paid, base = Decimal(cohort["paid"]), Decimal(cohort["base"])
    if paid > base:
        return ()
    value = equation(paid, base, "%")
    return (f'{cohort["period"]}. Конверсия диалогов в оплату — {value}. Это не прогноз.',)


_CLOCK = r"(?:[01][0-9]|2[0-3]):[0-5][0-9]"
_CHECKS_WINDOW = rf"с\s+(?P<start>{_CLOCK})\s+до\s+(?P<end>{_CLOCK})"
_CHECKS_HISTORY = re.compile(
    rf"^Исходные метрики:\s*За\s+(?P<days>[1-9][0-9]{{0,3}})\s+сопоставимых\s+будних\s+дней\s+"
    rf"{_CHECKS_WINDOW}\s+было\s+(?P<checks>0|[1-9][0-9]{{0,8}})\s+чеков(?:\.|$)", re.I | re.M,
)
_CHECKS_GOAL = re.compile(
    rf"^Цель:\s*Увеличить\s+среднее\s+число\s+чеков\s+по\s+будням\s+"
    rf"{_CHECKS_WINDOW}\s+до\s+(?P<target>[1-9][0-9]{{0,4}})(?=\s|[.,]|$)", re.I | re.M,
)


def comparable_weekday_checks(message: str) -> tuple[str, ...]:
    """Report a weekday baseline only when the owner supplied the same target window."""
    history = list(_CHECKS_HISTORY.finditer(message))
    goals = list(_CHECKS_GOAL.finditer(message))
    if len(history) != 1 or len(goals) != 1:
        return ()
    actual, goal = history[0], goals[0]
    start, end = actual["start"], actual["end"]
    if start >= end or (start, end) != (goal["start"], goal["end"]):
        return ()
    checks, days, target = (int(actual["checks"]), int(actual["days"]), int(goal["target"]))
    average = Decimal(checks) / days
    baseline = f"Среднее число чеков в будни с {start} до {end} — {metric_number(average)} ({checks} / {days})."
    gap = max(0, target - average)
    return baseline, f"Разница до цели {target} за то же окно — {metric_number(gap)} в среднем за день."


def analyze_actual_funnel(text, requested, *, named=False, places=None):
    # Observed costs and percentages round only once, at display precision.
    with localcontext(Context(prec=50, rounding=ROUND_HALF_UP)):
        return _analyze_actual_funnel(text, requested, named=named, places=places)


def _analyze_actual_funnel(text, requested, *, named, places):
    period, values, currency = _values(text, named=named)
    inconsistent = _inconsistent_stages(values)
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
            value = amount if numerator == "spend" else amount * 100
            result = metric_number(value) if places is None else format(value, f".{places}f")
            result += f" {currency}" if numerator == "spend" else "%"
            units = f" {currency}" if numerator == "spend" else ""
            multiplier = "" if numerator == "spend" else " × 100%"
            report.append(f"{label} — {result} ({metric_number(values[numerator])}{units} ÷ "
                          f"{metric_number(values[denominator])}{multiplier}).")
    if period and not inconsistent:
        report.append("Расчёт описывает прошлый период и не прогнозирует результат следующего.")
    return report
