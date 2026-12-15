# Production provider spending envelope

The shared PostgreSQL envelope covers each transport POST, including Text, Images, Workspace, Telegram and graph execution. The budget tracks reserved and charged microdollars. These local amounts use reviewed ceilings for planning and comparison with provider statements.

The migration creates a zero-limit envelope. Production requires it. Nonproduction can enable the same path for qualification. Dedicated LIVE staging continues to use its existing Redis budget, operator approvals and in-flight fence.

Set `PROVIDER_TEXT_RATES_MICROUSD_PER_MILLION` to a JSON object with each approved model mapped to a pair of integer ceilings for input and output tokens. Review rates for the actual provider account, tier, cache mode and regional terms. Set `PROVIDER_IMAGE_MAX_POST_MICROUSD` to a JSON object of reviewed per-image request ceilings. An unpriced model is denied. Use the same reviewed configuration for every process capable of provider dispatch.

An authorized operator funds the envelope by setting `provider_spend_budgets.limit_microusd` for row `id = 1` under the database row lock. Record the approved total and effective revision in the private operations record. The limit is cumulative. Increases require approval and preserve existing reservations and charges.

Every new POST reserves its ceiling in a committed database transaction. A definitive pre-send failure releases the reserve. Text usage counters can reduce the charged local estimate for a matching, successful response. A successful image settles at its reviewed ceiling. Transport uncertainty, timeouts, missing usage and lost settlement retain the reserve. Local transport retries are suppressed for ambiguous server errors while the envelope is enforced. Upstream durable receipts control recovery of workflow attempts.

For unresolved reservations, reconcile with authorized provider usage or invoice records before changing local counters. Pause provider dispatch and take the budget row lock before applying accounting adjustments. Update both the reservation and aggregate totals within one reviewed transaction. Provide the incident or billing evidence in the protected operations record. A measured charge above its reserve halts further spending.

After a database restore the offline recovery command blocks the production envelope. Reconcile all post-snapshot provider activity and the former spending balance against the protected external records before reopening. Preserve the existing Redis staging ledger and its disposition separately.

## Image receipts and recovery (UAT-BUG-006)

A successful single-image envelope may return the requested alias, its exact
ISO calendar date snapshot or no model field. The local estimate uses the
reserved ceiling. Other model IDs, malformed envelopes and ambiguous failures
keep their holds. This is separate from verifying the downloaded bytes.

The transport records the call ID, sanitized provider ID and model, HTTP status,
item count, available token counts and settlement state without prompts or image
bytes. On local timeout or SQL failure it retries the transaction once with the
same call ID. The budget lock and charged field fence concurrent settlement,
including when a commit acknowledgement was lost. This does not repeat the POST.
For missing or unconfirmed writes, reconcile using the protected receipt and
ledger procedure above. Successful delivery alone cannot resolve an old hold.
