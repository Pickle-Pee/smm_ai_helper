"""Compute strategy resource limits only from explicit current-request values."""
from decimal import Decimal
import re

from .actual_funnel import historical_cost_per_booking, metric_number

_BUDGET = re.compile(
    r"^бюджет:\s*(?P<amount>(?:[1-9][0-9]{0,8}|[1-9][0-9]{0,2}(?:[ \u00a0\u202f][0-9]{3}){1,2}))"
    r"\s*₽\s*на\s+(?P<period>[0-9]{1,2}\s+недел(?:и|ь)|месяц)\.?$",
    re.IGNORECASE | re.MULTILINE,
)
_BOOKING_CAP = re.compile(r"\b(?:есть|доступно)\s+([1-9][0-9]{0,2})\s+(?:дополнительных\s+|свободных\s+)?окон\b", re.I)
_WEEKLY_TIME = re.compile(r"\b([1-9][0-9]?)\s+час(?:а|ах|ов)?(?:\s+специалиста)?\s+в\s+неделю\b", re.I)
_VISIT_CAP = re.compile(r"\bне более\s+([1-9][0-9]?|одного|двух|тр[её]х|четыр[её]х|пяти)"
                        r"\s+выезд(?:а|ов)\s+в\s+неделю\b", re.I)
_VISIT_COUNTS = {"одного": 1, "двух": 2, "трех": 3, "трёх": 3, "четырех": 4, "четырёх": 4, "пяти": 5}


def _one(values):
    unique = set(values)
    return next(iter(unique)) if len(unique) == 1 else None


def _rubles(amount):
    return f"{metric_number(amount)} ₽"


def strategy_resource_limits(message: str, *, calendar_weeks: int | None = None,
                             actual_funnel: str | None = None) -> tuple[str, ...]:
    """Separate arithmetic on owner limits from historical data and growth forecasts."""
    # The first paragraph is the deliverable. Background limits do not by
    # themselves request a budget, appointment or travel plan.
    request = message.lstrip().partition("\n")[0].casefold()
    budget = _one((Decimal(re.sub(r"[ \u00a0\u202f]", "", item["amount"])), item["period"].casefold())
                  for item in _BUDGET.finditer(message))
    report = []
    weekly_hours = _one(map(int, _WEEKLY_TIME.findall(message)))
    if calendar_weeks and weekly_hours and weekly_hours <= 40 and _WEEKLY_TIME.search(request):
        report.append(f"Лимит работ — {weekly_hours} ч в неделю, всего не более "
                      f"{weekly_hours * calendar_weeks} ч за {calendar_weeks} нед.")
    windows = _one(map(int, _BOOKING_CAP.findall(message)))
    if budget and windows and "бюджет" in request and "останов" in request:
        amount, _ = budget
        historic = historical_cost_per_booking(actual_funnel)
        report.append(f"Общий лимит — {_rubles(amount)}. Свободные окна — {windows}. "
                      "Остановить набор, когда все свободные окна заняты.")
        if historic is not None and historic[1] == "₽":
            cost, _ = historic
            cap = min(amount, cost * windows)
            reserve = f"Оставить {_rubles(amount - cap)} в резерве. " if amount > cap else ""
            report.append(f"Для проверки предложен начальный потолок {_rubles(cap)}. Ориентир — число "
                          f"свободных окон × историческая цена записи {_rubles(cost)}. {reserve}"
                          "Расход ниже потолка допустим. Остановка теста при достижении потолка "
                          "или заполнении окон. Историческая цена не прогнозирует расход следующего периода.")
    visits = _one(int(value) if value.isascii() and value.isdigit() else _VISIT_COUNTS[value.casefold()]
                  for value in _VISIT_CAP.findall(message))
    if budget and visits and "выезд" in request and "воронк" in request:
        period = budget[1].split()
        if len(period) == 2 and period[0].isdigit() and 1 <= (weeks := int(period[0])) <= 12:
            report.append(f"До {visits} выездов в неделю, верхняя граница — {visits * weeks} выездов "
                          f"за {weeks} нед. Перед записью проверьте свободное окно. "
                          "Выезд и оплаченный заказ учитываются отдельно.")
    return tuple(report)
