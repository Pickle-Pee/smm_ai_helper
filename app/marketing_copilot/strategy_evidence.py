"""Grounded proposals from the existing intent call, without execution authority."""
import re
from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import Field, StringConstraints

from app.marketing_tools.business_quantity import parse_resource_quantity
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

    @property
    def questions(self):
        return tuple(_QUESTIONS[field] for field in self.missing)

    def report(self, actual_funnel):
        return operating_resource_report(self.resources, actual_funnel)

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

    def resolve(self, message, actual_funnel) -> ResolvedStrategyEvidence:
        values = {}
        missing = set(self.ambiguities)
        history_ranges = [(m.start(), m.end()) for m in _literal_matches(message, actual_funnel)] if actual_funnel else []
        for field in _FIELDS:
            candidates = getattr(self, field)
            resolved = set()
            for candidate in candidates:
                excerpts = list(_literal_matches(message, candidate.source))
                quantities = list(_literal_matches(candidate.source, candidate.quantity))
                if not excerpts or not quantities or candidate.quantity != candidate.quantity.strip():
                    raise CopilotContractError("Strategy resources must be literal request excerpts")
                if not any(
                    not _RANGE_BEFORE.search(candidate.source[:quantity.start()])
                    and all(not (excerpt.start() + quantity.start() < end and excerpt.start() + quantity.end() > start)
                            for start, end in history_ranges)
                    for excerpt in excerpts for quantity in quantities
                ):
                    missing.add(field)
                    continue
                parsed = parse_resource_quantity(field, candidate.quantity)
                if parsed is None:
                    missing.add(field)
                else:
                    resolved.add(parsed)
            if len(resolved) > 1:
                missing.add(field)
            if len(resolved) == 1 and field not in missing:
                values[field] = resolved.pop()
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
        return ResolvedStrategyEvidence(StrategyResources(**values), tuple(deliverables.values()),
                                        tuple(field for field in _QUESTIONS if field in missing), bool(self.fixed_allocations))


def _literal_matches(text, excerpt):
    if not excerpt.strip():
        return ()
    start = r"(?<!\w)" if excerpt[0].isalnum() else ""
    end = r"(?!\w)" if excerpt[-1].isalnum() else ""
    return re.finditer(start + re.escape(excerpt) + end, text)
