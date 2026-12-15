# Copilot task routing and observed metrics

BF-03 addresses UAT-BUG-002, UAT-BUG-014, UAT-BUG-016 and UAT-BUG-018.

## Routing

Telegram and Workspace still enter through Copilot. Classification proposes meaning. The execution policy delegates bounded publication calendars, self-contained prose edits and short explanations to the existing conversation service. A requested full strategy keeps its graph. COPY_EDITOR has no production execution binding. A request without an editable original asks for the source text.

Standalone MARKET_ANALYSIS uses the registered market executor, existing capability checks, normalizer and quality gates. The caller must still explicitly authorize URL roles. A named, quoted excerpt counts only as an unverified secondary source. Owner data remains first-party. An explicit market request can correct an earlier competitor classification when no competitor has been selected. An explicitly requested sample share is calculated separately from the supplied counts, scoped to the named sample. No new external search or fetch authority is granted.

## Calculations and compatibility

Typed funnel calculations and the whole-message forecast grammar remain authoritative for forecasts. For observed metrics the same calculator also accepts explicit counts, stage ratios and spend with currency. It never aggregates different currencies. Multiple spends require separate named clauses. Missing or ambiguous inputs and zero denominators return targeted clarification keys. Decimal division uses 34 significant digits with half-up rounding, two decimal places by default and up to six explicitly requested places.

The existing DIRECT_RESULT response now also accepts calculation_type `observed_metrics`. The forecast variant and request contracts are unchanged. For observed data, outputs maps user-facing labels to complete equations with units. The row_order array restores display order after JSONB storage. Telegram, saved replay and the Web Telegram archive read this variant. Web clients should regenerate types and verify their calculation presenter, including the new clarification keys.

No SQL migration. Readers on this revision accept earlier forecasts and interpretations. Earlier strict readers cannot decode new observed_metrics receipts or MARKET_ANALYSIS interpretations. Before admitting these writes outside staging, retain a rollback build with the compatible readers and verify replay under that build. Do not delete receipts or regenerate answers on a decode failure.

## Verification

Run the focused tests in `tests/test_copilot_bounded_tasks.py` and `tests/test_copilot_observed_metrics.py`, followed by the Copilot, calculator, executor and archive suites. They verify deterministic behavior and contracts. Live qualification still requires inspecting the actual calendar, rewritten post, market provenance, arithmetic and saved replies on the deployed candidate.
