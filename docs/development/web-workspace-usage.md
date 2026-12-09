# Workspace activity and beta entitlements

`WEB_USAGE_ENABLED` defaults to false. With this feature enabled, owners can read `GET /v2/orgs/{org_id}/usage`. Responses include organization totals for the preceding 24 hours and the limits that the server applies. The user's membership is checked on every read.

The existing per-member daily request limit stays in effect. An organization entitlement can suspend Workspace admission, cap organization requests, and cap requests for images. These limits are applied before admitting new requests. A receipt replay uses the original request record. Suspended organizations cannot reserve another observed provider dispatch.

Workspace text and image transports reserve one usage row before dispatch. Text accounting reuses the call ID from Responses telemetry. Completion records observed counters, a provider-reported model when present, and unresolved outcomes. Known pre-dispatch faults and retries of a recorded response do not count as additional calls. Existing graph receipts still own provider retry governance. The usage store does not retry the model. A failed accounting settlement keeps the reserved row unresolved. Body text, provider response text and credentials are excluded from the ledger.

Project creations, document creations and saved replies are counted from their existing durable rows. Provider counters reflect recorded Workspace calls while tracking is enabled. Missing values are nullable. Existing stored data cannot reconstruct previously unobserved model or token usage. Telegram and other non-Workspace generation remain outside this initial ledger. The beta entitlement provides an internal entitlement record without a payment provider or prices.

Revision `20261209_0035` is additive. A normal application rollback may leave the tables in place and disable the feature. Downgrade refuses to discard existing usage or entitlements.
