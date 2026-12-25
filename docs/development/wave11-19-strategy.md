# Strategy calendar and answer coverage

Wave 11.19 keeps the provider call graph, HTTP DTO, payment and persistence contracts unchanged.
Current request clauses determine the planning horizon. Budget, goals, history and product durations
do not establish calendar coverage. A conflicting request uses the existing resource clarification
path. Telegram appends the answer under its existing clarification marker.

The compiled CMO packet carries an optional tuple of unit, count and detail. Without a layout
the legacy week count retains its original meaning. Stages use at most three rows with exact
period captions. A month has beginning, middle and end. A quarter has three calendar months.
An explicit span of two to twelve months has one action per month. After validation,
longer plans store separate month lines in up to three rows for the v1 reader. A budget and its
period are copied together from a matching current brief and structured economics field.
Explicit weekly and daily detail use at most twelve consecutive seven-day blocks. A partial
last block has only the requested days. Daily actions use semicolons on the generation wire.
Calendar-month detail requires an explicit day or week count. No start date is inferred.

The server checks row lengths, action counts and normalized repetitions before adding period
labels to validated items. Labels have no authority as owner evidence. Week numbering stays
with the reader for weekly plans. The old reader can open stage captions and day blocks using
the same payload schema. Drain active work before downgrade so a prior worker never generates
against an unfamiliar layout. Do not retry an uncertain provider dispatch. No data backfill.

When the interpreter omits the count for a directly requested two- or three-channel plan
or pilot, the existing channel contract checks distinct named resource priorities.
This does not authorize spending or imply any budget allocation.

Segments and hypotheses use distinct strategic priority entries. When both are requested, pair
them in order with a spaced slash until the smaller set is exhausted. Creator receives a scoped
copy request. Historical observations in visual briefs retain the source and its qualifiers.
Mentor distinguishes decision changes from factual lookups. A returned echo on an advice request
is rejected within the existing terminal path. This adds no recovery attempt.

Run tests/test_strategy_horizon.py, tests/test_strategy_answer_quality.py and
tests/test_strategy_deliverables_postgresql.py. Fixtures establish routing, validated structure
and preservation. Review content against the original request separately, including timing,
feasible workload, channel choice, availability, spend, checkpoints, stop conditions, unsupported
claims and consistency across public copy and strategy. Paraphrases and causal reasoning still
require human judgement.
