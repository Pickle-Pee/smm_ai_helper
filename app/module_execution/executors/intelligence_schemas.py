"""Strict bounded wire contracts for the intelligence executors (payload.v1)."""
from typing import Annotated, Literal
from pydantic import Field
from .schemas import OutputBase, OutputStatement, StrictOutput, Reference, Text

ShortText = Annotated[str, Field(min_length=1, max_length=300)]

class MarketStatement(OutputStatement):
    output_name: Literal[
        'market_definition',
        'category_structure',
        'market_size_if_supported',
        'demand_drivers',
        'demand_barriers',
        'segments',
        'segment_attractiveness',
        'JTBD',
        'CEP',
        'alternatives',
        'audience_findings',
        'market_opportunities',
        'white_spaces',
        'research_gaps.',
    ]


class NumericContext(StrictOutput):
    support_id: Reference = Field(description="Exact source identity also cited by this statement")
    quote: Annotated[str, Field(min_length=1, max_length=1000,
        description="Complete textual source value/leaf, verbatim including qualifiers; never a fragment or derived assertion")]


class StrategyStatementBase(OutputStatement):
    kind: Literal['HYPOTHESIS', 'RECOMMENDATION']
    text: Text = Field(description="Qualitative strategy rationale, no digits; numerical facts belong only in numeric_context")
    items: list[ShortText] = Field(min_length=1, max_length=3,
        description="Qualitative strategic actions, no digits or numerical projections")
    # Optional on persisted v1 payloads; strict provider generation requires it.
    numeric_context: list[NumericContext] = Field(default_factory=list, max_length=3)


class MainGrowthConstraintStatement(StrategyStatementBase):
    output_name: Literal['main_growth_constraint']
    kind: Literal['HYPOTHESIS']
    items: list[ShortText] = Field(min_length=1, max_length=1)


class OtherStrategyStatement(StrategyStatementBase):
    output_name: Literal[
        'strategic_diagnosis',
        'strategic_priorities',
        'trade_offs',
        'resource_priorities',
        'strategic_bets',
        'roadmap',
        'risks',
        'decision_triggers.',
    ]


class ExperimentStatement(OutputStatement):
    output_name: Literal[
        'hypothesis',
        'evidence_basis',
        'mechanism',
        'test_method',
        'control',
        'treatment',
        'population',
        'primary_metric',
        'guardrails',
        'MDE_logic',
        'sample_logic',
        'duration_logic',
        'stop_rule',
        'scale_rule',
        'decision_tree',
        'learning_record.',
    ]


class MarketOutput(OutputBase):
    outputs: list[MarketStatement] = Field(min_length=1, max_length=14)


class StrategyOutput(OutputBase):
    outputs: list[MainGrowthConstraintStatement | OtherStrategyStatement] = Field(min_length=1, max_length=9)


class CalendarRoadmapStatement(StrategyStatementBase):
    output_name: Literal['roadmap']
    items: list[ShortText] = Field(min_length=1, max_length=12)


class CalendarStrategyOutput(StrategyOutput):
    outputs: list[MainGrowthConstraintStatement | OtherStrategyStatement | CalendarRoadmapStatement] = Field(
        min_length=1, max_length=9)


class ExperimentDesign(StrictOutput):
    hypothesis: ShortText
    target_metric: ShortText
    intervention: ShortText
    expected_signal: ShortText
    failure_condition: ShortText
    minimum_required_inputs: list[ShortText] = Field(min_length=1, max_length=5)
    time_resource_constraints: list[ShortText] = Field(max_length=8)
    related_strategic_claim_ids: list[Reference] = Field(min_length=1, max_length=8)


class ExperimentsOutput(OutputBase):
    outputs: list[ExperimentStatement] = Field(min_length=1, max_length=16)
    experiments: list[ExperimentDesign] = Field(min_length=1, max_length=3)


class SuppliedMarketSource(StrictOutput):
    source_reference: Annotated[str, Field(min_length=1, max_length=2048)]
    source_class: Literal["EXTERNAL_PRIMARY", "EXTERNAL_SECONDARY"]
    excerpt: Annotated[str, Field(min_length=1, max_length=8000)]
