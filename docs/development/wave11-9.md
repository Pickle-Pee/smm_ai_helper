# Wave 11.9 · Owner decisions and synthetic staging

The strategy adapter, ordinary chat and Mentor use the same local owner directives in
`app/channel_preferences.py`. Parse a complete turn before granting permission.
Exclusivity replaces the prior set, an addition retains it, and exclusions narrow it.
Conflicting or incomplete owner lists and removal of the final destination require
clarification. No new model step. The previous test for a new unknown network
intentionally changes from keeping the stale channel to requiring clarification.

Mentor retains the existing text scope and artifact formats. Rebuild permission from
committed requests, including unanswered executions. Only completed answers enter
the visible dialogue. A bounded recent read selects the fast path only if complete.
Long or interrupted histories and synthetic corpora use the ordered request stream.
The shared prose detector lives in `app/publication_targets.py`. Structured action
matching stays in Mentor. Ordinary chat also checks the final reply after QC.

Chat stores withdrawals in the conversation, never the brand. Optional
`withdrawn_fields` masks audience, price or offer in a later profile overlay.
An explicit product change drops price and offer unless restated. Existing
conversations need no rewrite. Historical summaries are not edited. Mentor treats
ad and total budgets separately and scopes numeric revisions by period.

Dynamic staging requires an approved digest, operation allowances and aggregate
allowances at the existing reservation boundary. An immutable wire fixture without
dynamic admission can still use the legacy mode. No ledger initialization,
backfill, deployment setting, pricing or financial storage change is included.

## Recovery limits

A valid but stale Redis snapshot cannot prove remaining spend. Reverting the job
database too can make a dispatched job look new. Keep provider dispatch closed
through restoration, including worker restarts. Require independent confirmation
of physical sends, outstanding reservations and charges before opening it.
An automatic guarantee requires an independent durable authority and is outside
this patch. Do not mix worker versions or continue generation on the prior parser.
Historical answers remain readable.
