"""Compute strategy resource limits only from explicit current-request values."""
from dataclasses import dataclass, replace
from decimal import Decimal, ROUND_DOWN
import re

from .actual_funnel import historical_booking_basis, metric_number

# Persisted schedules are read by older workers. A current budget can be
# reported in its original denomination even when v1 cannot allocate it.
_SCHEDULE_CURRENCIES = frozenset({"₽", "USD", "EUR"})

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


@dataclass(frozen=True)
class StrategyResources:
    budget: tuple[Decimal, str | None] | None = None
    weekly_hours: Decimal | None = None
    booking_capacity: int | None = None
    weekly_visits: int | None = None
    calendar_weeks: int | None = None
    pilot_weeks: int | None = None
    budget_period: str = ""
    included_reserve: Decimal | None = None
    weekly_slots: int | None = None
    monthly_slots: int | None = None
    seats: int | None = None
    weekly_seats: int | None = None
    monthly_seats: int | None = None

    @property
    def unsupported_schedule_currency(self):
        return self.budget is not None and self.budget[1] is not None and self.budget[1] not in _SCHEDULE_CURRENCIES


@dataclass(frozen=True)
class StrategyScheduleTerms:
    spending_limit: str | None = None
    currency: str | None = None
    weekly_hours: str | None = None
    pilot_weeks: int | None = None
    pilot_channels: int | None = None

    def __post_init__(self):
        if (self.spending_limit is None) != (self.currency is None):
            raise ValueError("A spending limit requires its currency")
        for value, maximum in ((self.spending_limit, 999999999), (self.weekly_hours, 168)):
            if value is not None and (type(value) is not str
                    or not re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,2})?", value) or Decimal(value) > maximum):
                raise ValueError("Invalid strategy schedule limit")
        if self.currency is not None and self.currency not in _SCHEDULE_CURRENCIES:
            raise ValueError("Unrecognized strategy currency")
        if self.pilot_weeks is not None and (type(self.pilot_weeks) is not int or not 1 <= self.pilot_weeks <= 52):
            raise ValueError("Invalid strategy pilot duration")
        if self.pilot_channels is not None and (type(self.pilot_channels) is not int or not 1 <= self.pilot_channels <= 99):
            raise ValueError("Invalid strategy pilot channel count")


def _booking_cap(budget, windows, actual_funnel):
    history = historical_booking_basis(actual_funnel)
    if history is None or history[2] != budget[1]:
        return None
    spend, bookings, _ = history
    # Scaling the repeating unit cost first can turn 100 / 3 * 3 into 99.99 after flooring.
    cap = min(budget[0], spend * windows / bookings)
    return cap, spend / bookings


def strategy_schedule_terms(resources, actual_funnel, requirements, *, fixed_split, pilot_channels):
    spend, currency = None, None
    if (resources.budget and resources.budget[0] > 0 and resources.budget[1] in _SCHEDULE_CURRENCIES
            and not resources.budget_period and not fixed_split
            and {"channel_pilot", "budget_allocation"}.intersection(requirements)):
        ceiling, currency = resources.budget
        benchmark = (_booking_cap(resources.budget, resources.booking_capacity, actual_funnel)
                     if resources.booking_capacity is not None else None)
        # A proposed pilot reserves part of the unallocated budget until there is evidence.
        spend = benchmark[0] if benchmark is not None else ceiling / 2
        spend = metric_number(spend.quantize(Decimal("0.01"), rounding=ROUND_DOWN))
    hours = resources.weekly_hours
    return StrategyScheduleTerms(
        spending_limit=spend, currency=currency,
        weekly_hours=metric_number(hours) if hours is not None and "weekly_schedule" in requirements else None,
        pilot_weeks=resources.pilot_weeks if "channel_pilot" in requirements else None,
        pilot_channels=pilot_channels,
    )


def labelled_plan_items(items):
    """Names are chosen by the expert and must identify distinct spend uses."""
    names = []
    for item in items:
        name, separator, detail = item.partition(":")
        name = name.strip()
        if not separator or not 1 <= len(name) <= 64 or len(detail.strip()) < 12:
            return ()
        names.append(name)
    if len({name.casefold() for name in names}) != len(names):
        return ()
    return tuple(names)


def named_spending_uses(items):
    reserve_labels = {"резерв", "нераспределенный резерв", "нераспределённый резерв", "reserve", "contingency reserve"}
    names = tuple(name for name in labelled_plan_items(items) if name.casefold() not in reserve_labels)
    keys = [re.sub(r"[\W_]+", "", name.casefold().replace("ё", "е")) for name in names]
    return names if all(keys) and len(keys) == len(set(keys)) else ()


def proposed_allocations(terms, names):
    if terms.spending_limit is None or not names or terms.pilot_channels not in (None, len(names)):
        return ()
    amount = Decimal(terms.spending_limit)
    unit, remainder = divmod(int(amount * 100), len(names))
    splits = (f"{name} — {metric_number(Decimal(unit + int(index < remainder)) / 100)} {terms.currency}"
              for index, name in enumerate(names))
    return (f"Предложение для первого теста · до {metric_number(amount)} {terms.currency}. "
            + ", ".join(splits) + ". Эти суммы входят в общий лимит, остаток не прибавляется к бюджету.",)


def proposed_weekly_time(terms):
    if terms.weekly_hours is None:
        return None
    total = Decimal(terms.weekly_hours)
    if not total:
        return "Лимит этой недели — 0 ч. Действие отложено до появления времени."
    work = (total * Decimal("0.75")).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
    return (f"Предлагаемое время · до {metric_number(work)} ч на работу и "
            f"{metric_number(total - work)} ч на проверку результата.")


def operating_resource_report(resources: StrategyResources, actual_funnel: str | None) -> tuple[str, ...]:
    """Project validated current limits and an explicitly labelled historical pilot benchmark."""
    report = []
    budget, windows = resources.budget, resources.booking_capacity
    if budget is not None:
        amount, currency = budget
        if not currency:
            cadence = f" ({resources.budget_period})" if resources.budget_period else ""
            line = f"Платный бюджет отсутствует{cadence}."
        elif resources.budget_period:
            line = f"Лимит — {metric_number(amount)} {currency} {resources.budget_period}."
        else:
            line = f"Общий лимит — {metric_number(amount)} {currency}."
        if currency and resources.included_reserve is not None:
            line += f" В том числе резерв — {metric_number(resources.included_reserve)} {currency}."
        if resources.unsupported_schedule_currency:
            line += f" Автоматическое распределение бюджета в {currency} недоступно. Валюта не пересчитывалась."
        elif (amount > 0 and not resources.budget_period and resources.included_reserve is None
                and windows is not None and (pilot := _booking_cap(budget, windows, actual_funnel)) is not None):
            cap, historical_cost = pilot
            cap = cap.quantize(Decimal("0.01"), rounding=ROUND_DOWN)
            line += (f" Предлагаемый стартовый потолок — {metric_number(cap)} {currency}, "
                     f"резерв — {metric_number(amount - cap)} {currency}. "
                     f"Ориентир — {windows} свободных окон × историческая цена записи "
                     f"{metric_number(historical_cost)} {currency}. Остановка при заполнении окон "
                     "или достижении потолка. Историческая цена не прогнозирует расход.")
        report.append(line)
    slots = [f"{value}{suffix}" for value, suffix in (
        (windows, ""), (resources.weekly_slots, " в неделю"), (resources.monthly_slots, " в месяц")
    ) if value is not None]
    seats = [f"{value}{suffix}" for value, suffix in (
        (resources.seats, ""), (resources.weekly_seats, " в неделю"), (resources.monthly_seats, " в месяц")
    ) if value is not None]
    capacity = []
    if slots:
        capacity.append(f"Свободные окна — {', '.join(slots)}. Остановить набор, когда все свободные окна заняты.")
    if seats:
        capacity.append(f"Места — {', '.join(seats)}. Остановить набор при заполнении мест.")
    if capacity:
        report.append(" ".join(capacity))
    if resources.weekly_hours is not None:
        hours = resources.weekly_hours
        horizon = resources.calendar_weeks or resources.pilot_weeks
        line = f"Лимит работ — {metric_number(hours)} ч в неделю."
        if horizon is not None:
            line += f" Всего не более {metric_number(hours * horizon)} ч за {horizon} нед."
        report.append(line)
    if resources.weekly_visits is not None:
        visits = resources.weekly_visits
        horizon = resources.pilot_weeks
        line = f"До {visits} выездов в неделю."
        if horizon is not None:
            line += f" Верхняя граница — {visits * horizon} выездов за {horizon} нед."
        report.append(line + " Выезд и оплаченный заказ учитываются отдельно.")
    return tuple(report)


def _one(values):
    unique = set(values)
    return next(iter(unique)) if len(unique) == 1 else None


def _rubles(amount):
    return f"{metric_number(amount)} ₽"


def pilot_schedule(message, limits, terms):
    """Cap a finite pilot once. Do not layer a second allocation over an existing split."""
    budgets = list(_BUDGET.finditer(message))
    if (len(budgets) != 1 or terms.spending_limit or not limits or "выезд" not in message.casefold()
            or "пилот" not in message.casefold() or not _VISIT_CAP.search(message)
            or re.search(r"резерв|потолок|распределено|из них.{0,50}₽", message, re.I)
            or budgets[0][0].strip() not in limits[-1]):
        return terms, None
    caps = {int(v) if v.isdigit() else _VISIT_COUNTS[v] for v in _VISIT_CAP.findall(message.casefold())}
    if len(caps) > 1 or re.search(r"\b(?:(?:0|ноль|без) выездов|выезды запрещены|нет выездов)\b", message, re.I):
        raise ValueError("Уточните единый предел числа выездов в неделю.")
    remainder = _BUDGET.sub("", message)
    if re.search(r"₽|\b(?:рублей|рубля|руб|распредел[её]н\w*|не трать\w*|бесплатно|только органик\w*)\b",
                 remainder, re.I):
        raise ValueError("Уточните доступную сумму на каналы и отдельно на выезды в пределах общего бюджета.")
    weeks = budgets[0]["period"].split()
    if len(weeks) != 2 or not 1 <= int(weeks[0]) <= 12:
        return terms, None
    total = int("".join(budgets[0]["amount"].split()))
    # Half for the channel test, half held for travel. The reader divides
    # only the first amount, including any remainder, across chosen channels.
    spend = total // 2
    note = (f"Предложение на весь период. Из общей суммы {_rubles(total)} оставить {_rubles(total - spend)} "
            "на выезды. Расходы каналов и выездов учитывать отдельно, каждый платёж только раз. "
            "До подтверждения затрат на поездку не занимать окно.")
    if not spend or len(limits[-1] + " " + note) > 800:
        return terms, None
    return replace(terms, spending_limit=str(spend), currency="₽"), note


def strategy_resource_limits(message: str, *, calendar_weeks: int | None = None,
                             actual_funnel: str | None = None) -> tuple[str, ...]:
    """Reconstruct resource reports for legacy interpretations with the original wording."""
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
        report.append(f"Общий лимит — {_rubles(amount)}. Свободные окна — {windows}. "
                      "Остановить набор, когда все свободные окна заняты.")
        if (pilot := _booking_cap((amount, "₽"), windows, actual_funnel)) is not None:
            cap, cost = pilot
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
