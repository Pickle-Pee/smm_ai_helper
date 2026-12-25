"""Grounded proposals from the existing intent call, without execution authority."""
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import Field, StringConstraints

from app.marketing_tools.actual_funnel import metric_number
from app.marketing_tools.calendar_plan import resolve_calendar, UnclearCalendar
from app.marketing_tools.requested_funnel import historical_rows
from app.marketing_tools.business_quantity import currency_mentions, parse_resource_quantity
from app.marketing_tools.strategy_resources import StrategyResources, operating_resource_report, strategy_schedule_terms

from .contracts import CopilotContractError, _StrictContract


ResourceField = Literal["budget", "weekly_hours", "booking_capacity", "weekly_visits", "calendar_weeks",
                        "pilot_weeks", "pilot_channels"]
DeliverableField = Literal["budget_allocation", "weekly_schedule", "role_acquisition", "channel_pilot", "success_and_stop"]
ResourceText = Annotated[str, StringConstraints(min_length=1, max_length=400)]
QuantityText = Annotated[str, StringConstraints(min_length=1, max_length=88)]

_FIELDS = ("budget", "weekly_hours", "booking_capacity", "weekly_visits", "calendar_weeks", "pilot_weeks")
_QUESTIONS = {
    "budget": "Укажите один текущий бюджет и его валюту.",
    "weekly_hours": "Укажите, сколько рабочих часов доступно в неделю.",
    "booking_capacity": "Укажите, сколько свободных окон можно заполнить.",
    "weekly_visits": "Укажите максимальное число выездов в неделю.",
    "calendar_weeks": "Укажите длительность календаря от одной до двенадцати недель.",
    "pilot_weeks": "Укажите одну длительность пилота в неделях.",
    "pilot_channels": "Укажите, сколько каналов нужно выбрать для пилота.",
}
_RANGE_BEFORE = re.compile(r"(?:[0-9]\s*[–—−-]\s*|[-−])$")
_BUDGET_PERIOD = re.compile(r"\s+(?:на|for|over)\s+([^;,.!?]{2,36})[.!?]?\s*$", re.IGNORECASE)
_CALENDAR_ANCHOR = re.compile(r"\b(?:план|календарь|roadmap|plan|calendar)\s+(?:на|for|over)\s+", re.I)
_CALENDAR_END = re.compile(r"[ \t]*(?=[.!?;\n]|(?:при|with)\b|$)", re.I)
_PRODUCTION_QUANTITY = (
    r"[0-9]{1,6}\s+(?:(?:заказ(?:а|ов)?|издели[еяй]|единиц(?:а|ы)?|штук[аи]?)\s+(?:в|за)\s+неделю"
    r"|(?:units?|items?|orders?)\s+(?:each|per|a)\s+week)"
)
_PRODUCTION_LIMIT = re.compile(
    r"(?:^|[.!?;\n,])\s*(?:лимит(?: выпуска| производства)?|мощност(?:ь|и)(?: хватает)?"
    r"|можем (?:изготовить|выпустить|выполнить)|(?:production )?capacity|we can (?:make|produce))"
    r"(?:\s*[:=—-]\s*|\s+)(?:(?:не более(?: чем на)?|до|up to|at most)\s+)?"
    rf"(?P<quantity>{_PRODUCTION_QUANTITY})(?=[ \t]*(?:[.!;\n]|$))", re.I,
)
_COMBINED_LIMIT = re.compile(
    r"(?:^|[.!?;\n])\s*(?:ресурс(?:ы)?|лимит времени)\s*[:—-]?\s*"
    r"(?P<hours>[0-9]{1,3}(?:[.,][0-9]{1,2})?\s+(?:ч|час(?:а|ов)?)\s+в\s+неделю)"
    r"\s+и\s+не более\s+(?P<quantity>[0-9]{1,6}\s+[а-яё]{2,30}\s+в\s+неделю)"
    r"(?=[ \t]*(?:[.!;\n]|$))", re.I,
)
_TYPED_UNIT = re.compile(
    r"\b(?:час\w*|минут\w*|дн\w*|день|дня|недел\w*|месяц\w*|руб\w*|доллар\w*|евро|запис\w*|мест\w*|"
    r"сотрудник\w*|работник\w*|специалист\w*|человек\w*|мастер(?:а|ов)?)\b", re.I,
)
_VISIT_MENTION = re.compile(r"\b(?:выезд\w*|визит(?:ов|а|ы|ами)?|поезд(?:к\w*|ок)|посещени\w*|разъезд\w*|visits?|trips?|on-site)\b", re.I)
_BOOKING_UNIT = r"(?:слот(?:а|ов|ы|у|е|ам|ами|ах)?|ок(?:но|он|на|не|нам|нах|нами)|slots?)"
_BOOKING_MENTION = re.compile(rf"\b{_BOOKING_UNIT}\b", re.I)
_SEAT_MENTION = re.compile(r"\bмест(?:о|а)?\b", re.I)
_BOOKING_CONTEXT = re.compile(
    rf"\b(?:{_BOOKING_UNIT}|мест(?:о|а|у|е|ом|ам|ами|ах)?|запис(?:ь|и|ей|ью|ям|ями|ях|аться|ыва\w*ся)|"
    r"брон(?:ь|и|ей|ью|ировать|ировани\w*)|appointments?|bookings?|seats?)\b", re.I,
)
_CURRENT_BOOKING_CAPACITY = re.compile(
    rf"(?:^|[.!?;\n])\s*(?:(?:ограничения|ресурсы|constraints|limits|availability)\s*:\s*)?"
    rf"(?:в\s+(?:календаре|расписании)\s+(?:(?:доступно|есть)\s+)?"
    rf"|(?:доступно|есть|осталось)\s+|(?:there (?:are|is)|the calendar has)\s+)"
    rf"(?P<quantity>[0-9]{{1,3}}\s+(?:(?:свободных|available|free)\s+)?{_BOOKING_UNIT})"
    rf"(?=[ \t]*[.!;\n]|\s*$)", re.I,
)


_CADENCE = re.compile(r"\s+(?:(?:в|на|за)\s+(неделю|месяц)|(?:per|a|each)\s+(week|month)"
                      r"|(?:за|на)\s+весь\s+(?:срок|период))\b", re.I)
_ZERO_BUDGET = re.compile(
    r"(?:^|[.!?;\n])\s*(?:платный\s+|paid\s+)?(?:бюджет|budget)(?:\s*[:=—]\s*|\s+)"
    rf"(?P<zero>0)(?:{_CADENCE.pattern})?[ \t]*(?=[.!?;](?!\d)|\n|$)", re.I,
)
_INCLUDED_RESERVE = re.compile(r"(?:включая|в том числе|из них)\s+резерв\s*[—:]?\s*"
                               r"([^;\n!?]{1,88}?)(?=[.!;](?:\s|$)|\n|$)", re.I)
_BUDGET_STATEMENT = re.compile(
    r"(?:^|[.!;\n])\s*(?:бюджет(?: на (?:рекламу|продвижение))?|budget)(?:\s*[:=—]\s*|\s+)"
    r"(?P<amounts>[^;\n!?]{1,400}?)(?=[.!;](?:\s|$)|\n|$)", re.I,
)


def _literal_budgets(message, history_ranges, missing):
    """Cross-check a self-contained budget declaration even if a quote was omitted."""
    for match in _BUDGET_STATEMENT.finditer(message):
        if any(match.start("amounts") < end and start < match.end() for start, end in history_ranges):
            continue
        declaration = match["amounts"]
        mixed = len(currency_mentions(declaration)) > 1
        if mixed:
            # Even a partially parsed list cannot authorize one currency.
            missing.add("budget")
        parts = re.split(r"\s+(?:и|или|либо|плюс|and|or|plus)\s+|\s*[+/]\s*|(?<!\d),\s*|,(?!\d)\s*",
                         declaration, flags=re.I)
        if len(parts) > 8:
            continue
        if mixed:
            parts = [_BUDGET_PERIOD.sub("", part) for part in parts]
        amounts = [parse_resource_quantity("budget", part) if len(part) <= 88 else None for part in parts]
        if mixed or all(amounts):
            yield from (amount for amount in amounts if amount is not None)


def _complete_budget_span(message, left, right):
    # A literal excerpt may still cut off a thousands group, decimal, sign,
    # or the prefix of a different dollar denomination (e.g. CA$).
    if message[left] == "$" and left and message[left - 1].isalnum():
        return False
    before, after = message[:left], message[right:]
    return not (_RANGE_BEFORE.search(before)
                or re.match(r"\s*(?:[–—−-]|(?:до|to)\b)", after, re.I)
                or (message[left].isdigit() and re.search(r"\d[.,’'\s]$", before))
                or (message[right - 1].isdigit() and re.match(r"[.,’'\s]\d", after)))


def _explicit_zero_budget(message, start, text):
    # Check the whole clause. A cropped quote could hide a fraction, range or unit.
    amount = text.rstrip(".")
    if amount.endswith("0"):
        offset = start + len(amount) - 1
        if any(match.start("zero") == offset for match in _ZERO_BUDGET.finditer(message)):
            return Decimal(0), None
    return None


def _period_quantity(candidate, match):
    # The interpreter may include the cadence in quantity or leave it in source.
    text = candidate.quantity
    period = _CADENCE.search(text)
    if period and not text[period.end():].strip(". "):
        text = text[:period.start()]
    else:
        period = _CADENCE.match(candidate.source[match.end():])
    if not period or not any(period.groups()):
        return text, ""
    return text, "в неделю" if (period[1] or period[2]).lower() in {"неделю", "week"} else "в месяц"


class ResourceQuote(_StrictContract):
    source: ResourceText
    quantity: QuantityText


class StrategyDeliverable(_StrictContract):
    kind: DeliverableField
    source: ResourceText
    count: QuantityText | None = None


@dataclass(frozen=True)
class ResolvedStrategyEvidence:
    resources: StrategyResources
    deliverables: tuple[StrategyDeliverable, ...]
    missing: tuple[str, ...]
    fixed_split: bool
    production_limit: str | None = None
    budget_options: tuple[str, ...] = ()

    @property
    def questions(self):
        questions = dict(_QUESTIONS)
        if self.budget_options:
            options = ", ".join(self.budget_options)
            questions["budget"] = f"Указаны разные суммы — {options}. {_QUESTIONS['budget']}"
        return tuple(questions[field] for field in self.missing)

    def report(self, actual_funnel):
        limits = operating_resource_report(self.resources, actual_funnel)
        if self.production_limit:
            line = f"Ограничение пользователя — не более {self.production_limit}."
            # The graph accepts four lines. Keep every independently verified
            # limit and place the last two space-separated on the final line.
            if len(limits) == 4:
                return (*limits[:3], f"{limits[3]} {line}")
            return (*limits, line)
        return limits

    def schedule(self, actual_funnel, requirements):
        counts = {parse_resource_quantity("pilot_channels", item.count)
                  for item in self.deliverables if item.kind == "channel_pilot" and item.count is not None}
        count = next(iter(counts)) if len(counts) == 1 else None
        return strategy_schedule_terms(self.resources, actual_funnel, requirements,
                                       fixed_split=self.fixed_split, pilot_channels=count)


class StrategyEvidence(_StrictContract):
    budget: tuple[ResourceQuote, ...] = Field(default=(), max_length=4)
    weekly_hours: tuple[ResourceQuote, ...] = Field(default=(), max_length=4)
    booking_capacity: tuple[ResourceQuote, ...] = Field(default=(), max_length=4)
    weekly_visits: tuple[ResourceQuote, ...] = Field(default=(), max_length=4)
    calendar_weeks: tuple[ResourceQuote, ...] = Field(default=(), max_length=4)
    pilot_weeks: tuple[ResourceQuote, ...] = Field(default=(), max_length=4)
    ambiguities: tuple[ResourceField, ...] = Field(default=(), max_length=7)
    deliverables: tuple[StrategyDeliverable, ...] = Field(default=(), max_length=8)
    fixed_allocations: tuple[ResourceText, ...] = Field(default=(), max_length=5)
    withhold_proposed_split: bool = Field(default=False, exclude_if=lambda value: not value)

    def grounded(self, message, *, calendar_horizon=None):
        """Mask invalid provider excerpts before persistence, retaining affected input slots."""
        fields = {}
        ambiguities = set(self.ambiguities)
        for field in _FIELDS:
            supplied = getattr(self, field)
            kept = tuple(candidate for candidate in supplied if _grounded_quote(message, candidate))
            if len(kept) != len(supplied):
                if field == "calendar_weeks" and field not in ambiguities and not kept:
                    replacement = _literal_calendar_request(message, calendar_horizon, supplied)
                    if replacement is not None:
                        fields[field] = (replacement,)
                        continue
                ambiguities.add(field)
            fields[field] = kept
        deliverables = []
        for item in self.deliverables:
            if not any(_literal_matches(message, item.source)):
                continue
            if item.count is not None and (item.kind != "channel_pilot"
                    or not any(_literal_matches(item.source, item.count))):
                if item.kind == "channel_pilot":
                    ambiguities.add("pilot_channels")
                item = item.model_copy(update={"count": None})
            deliverables.append(item)
        fixed = tuple(clause for clause in self.fixed_allocations if any(_literal_matches(message, clause)))
        return self.model_copy(update={**fields, "deliverables": tuple(deliverables),
            "ambiguities": tuple(field for field in _QUESTIONS if field in ambiguities), "fixed_allocations": fixed,
            "withhold_proposed_split": self.withhold_proposed_split or len(fixed) != len(self.fixed_allocations)})

    def resolve(self, message, actual_funnel) -> ResolvedStrategyEvidence:
        values = {}
        missing = set(self.ambiguities)
        budget_periods = set()
        budget_options = ()
        reserves = set()
        slot_limits = {}
        requests_pilot = any(item.kind == "channel_pilot" for item in self.deliverables)
        history = {source for source, _, _ in historical_rows(message)[0]}
        if actual_funnel:
            history.add(actual_funnel)
        history_ranges = [m.span() for source in history for m in _literal_matches(message, source)]
        production = _production_capacity(message, history_ranges)
        current = message
        for start, end in history_ranges:
            current = current[:start] + " " * (end - start) + current[end:]
        for field in _FIELDS:
            candidates = getattr(self, field)
            if production and field in {"weekly_visits", "booking_capacity"}:
                # Only discard a proposed quantity when every occurrence lies
                # inside the independently verified production ceiling.
                candidates = tuple(candidate for candidate in candidates
                                   if not _quotes_production(message, candidate, production))
                context = _VISIT_MENTION if field == "weekly_visits" else _BOOKING_CONTEXT
                if not candidates and not context.search(current):
                    missing.discard(field)
                    continue
            resolved = set()
            for candidate in candidates:
                excerpts = list(_literal_matches(message, candidate.source))
                quantities = list(_literal_matches(candidate.source, candidate.quantity))
                if not excerpts or not quantities or candidate.quantity != candidate.quantity.strip():
                    raise CopilotContractError("Strategy resources must be literal request excerpts")
                current_quantities = [quantity for quantity in quantities if any(
                    all(not (excerpt.start() + quantity.start() < end and excerpt.start() + quantity.end() > start)
                        for start, end in history_ranges) for excerpt in excerpts
                )]
                if not current_quantities:
                    continue
                current_quantities = [quantity for quantity in current_quantities
                                      if not _RANGE_BEFORE.search(candidate.source[:quantity.start()])]
                if field == "budget":
                    current_quantities = [q for q in current_quantities if all(
                        _complete_budget_span(message, e.start() + q.start(), e.start() + q.end())
                        for e in excerpts)]
                if not current_quantities:
                    missing.add(field)
                    continue
                if field in {"booking_capacity", "budget"}:
                    for quantity in current_quantities:
                        text, period = _period_quantity(candidate, quantity)
                        if field == "budget" and (reserve := _INCLUDED_RESERVE.search(candidate.source)):
                            reserves.add(reserve[1].strip())
                            if reserve.start(1) <= quantity.start() and quantity.end() <= reserve.end(1):
                                continue
                        value = parse_resource_quantity(field, text)
                        if field == "budget" and value is None and len(excerpts) == 1:
                            value = _explicit_zero_budget(message, excerpts[0].start() + quantity.start(), text)
                        if value is None:
                            missing.add(field)
                        elif field == "booking_capacity":
                            if _SEAT_MENTION.search(text):
                                slot = {"": "seats", "в неделю": "weekly_seats", "в месяц": "monthly_seats"}[period]
                            else:
                                slot = {"": field, "в неделю": "weekly_slots", "в месяц": "monthly_slots"}[period]
                            if slot_limits.setdefault(slot, value) != value:
                                missing.add(field)
                        else:
                            resolved.add((value, period))
                            duration = _BUDGET_PERIOD.fullmatch(candidate.source[quantity.end():])
                            if duration and (weeks := parse_resource_quantity("pilot_weeks", duration[1])) is not None:
                                budget_periods.add(weeks)
                    continue
                parsed = parse_resource_quantity(field, candidate.quantity)
                if parsed is None:
                    missing.add(field)
                else:
                    resolved.add(parsed)
            if field == "weekly_hours" and production and production.re is _COMBINED_LIMIT:
                # The literal work limit was validated along with the unit
                # limit. A different current quote must still block the plan.
                resolved.add(parse_resource_quantity(field, production["hours"]))
            if field == "booking_capacity" and field not in missing:
                values.update(slot_limits)
            if field == "booking_capacity" and field in missing and not candidates:
                literal = _literal_booking_capacity(message, history_ranges)
                if literal is not None:
                    missing.remove(field)
                    resolved.add(literal)
            if field == "budget":
                resolved.update((amount, "") for amount in _literal_budgets(message, history_ranges, missing))
                if len(resolved) <= 4 and len({value[1] for value, _ in resolved if value[1]}) > 1:
                    budget_options = tuple(sorted(
                        f"{metric_number(amount)} {unit} {period}".strip()
                        for (amount, unit), period in resolved if unit
                    ))
            if len(resolved) > 1:
                missing.add(field)
            if len(resolved) == 1 and field not in missing:
                if field == "budget":
                    values[field], values["budget_period"] = resolved.pop()
                else:
                    values[field] = resolved.pop()
        if reserves:
            amount, currency = values.get("budget", (None, None))
            parsed = {parse_resource_quantity("budget", text) or
                      parse_resource_quantity("budget", f"{text} {currency}") for text in reserves}
            included = parsed.pop() if len(parsed) == 1 else None
            if included is None or currency is None or included[1] != currency or included[0] > amount:
                missing.add("budget")
                values.pop("budget", None)
            else:
                values["included_reserve"] = included[0]
        if any(not list(_literal_matches(message, item.source)) for item in self.deliverables):
            raise CopilotContractError("Strategy deliverables must be literal request excerpts")
        if any(item.count is not None and (item.kind != "channel_pilot"
                or not list(_literal_matches(item.source, item.count))) for item in self.deliverables):
            raise CopilotContractError("Requested channel count must be a literal excerpt of the pilot request")
        counts = {parse_resource_quantity("pilot_channels", item.count)
                  for item in self.deliverables if item.count is not None}
        if None in counts or len(counts) > 1:
            missing.add("pilot_channels")
        if any(not list(_literal_matches(message, clause)) for clause in self.fixed_allocations):
            raise CopilotContractError("Fixed allocations must be literal request excerpts")
        deliverables = {(item.kind, item.source): item for item in self.deliverables}
        if requests_pilot and "budget" in values and budget_periods and "pilot_weeks" not in missing:
            if "pilot_weeks" in values:
                budget_periods.add(values["pilot_weeks"])
            if len(budget_periods) == 1:
                values["pilot_weeks"] = budget_periods.pop()
            else:
                values.pop("pilot_weeks", None)
                missing.add("pilot_weeks")
        # A quoted resource is not a request for a roadmap over that resource period.
        try:
            calendar = resolve_calendar(message)
        except UnclearCalendar:
            calendar = None
            missing.add("calendar_weeks")
        values.pop("calendar_weeks", None)
        if calendar and (calendar.weeks is None or 1 <= calendar.weeks <= 12):
            missing.discard("calendar_weeks")
            if calendar.weeks:
                values["calendar_weeks"] = calendar.weeks
        return ResolvedStrategyEvidence(StrategyResources(**values), tuple(deliverables.values()),
                                        tuple(field for field in _QUESTIONS if field in missing),
                                        bool(self.fixed_allocations) or self.withhold_proposed_split
                                        or "included_reserve" in values,
                                        " ".join(production["quantity"].split()) if production else None,
                                        budget_options)


def _literal_matches(text, excerpt):
    if not excerpt.strip():
        return ()
    start = r"(?<!\w)" if excerpt[0].isalnum() else ""
    end = r"(?!\w)" if excerpt[-1].isalnum() else ""
    return re.finditer(start + re.escape(excerpt) + end, text)


def _grounded_quote(message, candidate):
    return (candidate.quantity == candidate.quantity.strip()
            and any(_literal_matches(message, candidate.source))
            and any(_literal_matches(candidate.source, candidate.quantity)))


def _quotes_production(message, candidate, production):
    if not _grounded_quote(message, candidate):
        return False
    left, right = production.span("quantity")
    return all(left <= excerpt.start() + quantity.start()
               and excerpt.start() + quantity.end() <= right
               for excerpt in _literal_matches(message, candidate.source)
               for quantity in _literal_matches(candidate.source, candidate.quantity))


def _production_capacity(message, history_ranges):
    # Only an explicit operating ceiling, never a target or a past observation.
    matches = [*_PRODUCTION_LIMIT.finditer(message), *_COMBINED_LIMIT.finditer(message)]
    if len(matches) != 1:
        return None
    match, = matches
    if match.re is _COMBINED_LIMIT:
        if (_VISIT_MENTION.search(match["quantity"]) or _BOOKING_MENTION.search(match["quantity"])
                or _TYPED_UNIT.search(match["quantity"].split()[1])
                or parse_resource_quantity("weekly_hours", match["hours"]) is None):
            return None
    start, end = match.span("quantity")
    if any(match.start() < right and end > left for left, right in history_ranges):
        return None
    clause = re.split(r"[.!?;\n]", message[:start])[-1]
    if message[match.start():].startswith(","):
        # A comma may continue a literal list of operating resources, but
        # must not turn examples or a third party's plan into the owner's cap.
        if not re.match(r"\s*(?:бюджет|потолок бюджета|ресурсы|budget|resources)\b", clause, re.I):
            return None
    if re.search(r"\b(?:если|раньше|было|прошл\w*|предполож\w*|цель|гипотез\w*|конкурент\w*|например|партн[её]р\w*|допустим"
                 r"|if|previous\w*|last|goal|assum\w*|competitor\w*)\b", clause, re.I):
        return None
    return match


def _literal_booking_capacity(message, history_ranges):
    mentions = [match for match in _BOOKING_MENTION.finditer(message)
                if all(match.end() <= left or right <= match.start() for left, right in history_ranges)]
    if len(mentions) != 1:
        return None
    mention, = mentions
    for candidate in _CURRENT_BOOKING_CAPACITY.finditer(message):
        left, right = candidate.span("quantity")
        if left <= mention.start() < mention.end() <= right:
            return parse_resource_quantity("booking_capacity", candidate["quantity"])
    return None


def _literal_calendar_request(message, horizon, candidates):
    # A model-added punctuation mark in the source is harmless only when the
    # same quantity is present in one unambiguous instruction for the plan.
    if not horizon or parse_resource_quantity("calendar_weeks", horizon) is None:
        return None
    if any(candidate.quantity.strip() != horizon for candidate in candidates):
        return None
    anchors = list(_CALENDAR_ANCHOR.finditer(message))
    if len(anchors) != 1:
        return None
    anchor, = anchors
    end = anchor.end() + len(horizon)
    if message[anchor.end():end] != horizon or not _CALENDAR_END.match(message, end):
        return None
    return ResourceQuote(source=message[anchor.start():end], quantity=horizon)
