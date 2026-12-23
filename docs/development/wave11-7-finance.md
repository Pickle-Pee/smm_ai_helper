# Wave 11.7 observed calculation corrections

Both Copilot DIRECT_TOOL and local chat still call LeadFunnelCalculator.
observation_revisions resolves explicit user corrections in memory before the
existing Decimal, currency, scope and period checks. A complete replacement
supplies its own operands. A partial replacement requires two unqualified
totals and exactly one matching, unambiguous role. A changed scope, new
currency, missing base or time-normalized total needs a fresh complete input.
A standalone introductory “Уточняю.” does not contribute a fact.

Only the latest four adjacent user turns in the already authorized dialogue
are considered. No assistant content, profile facts or persisted accumulator
participates. A potentially truncated Workspace excerpt, unrelated turn or
invalid correction breaks the chain. An observed_metrics_incomplete snapshot
ends collection of older Workspace dialogue, including any linked prefix.
This matters because skipping that snapshot would restore pre-correction
numbers. Only completed answers are exposed as dialogue. A new complete
calculation can start immediately. Existing frozen request snapshots are
unchanged. No migration, new DTO, provider call or pricing change is required.

See tests/test_w117_finance.py. The checks use offline model doubles.
Unsupported natural-language corrections may still require restating both
totals and their shared period or cohort.
