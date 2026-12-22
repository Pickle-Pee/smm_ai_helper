# Native operation replay protection

Revision 20261221_0042 adds two empty tables and an index for receipt expiry.
Budget a maintenance window for index creation on marketing_runs. The development profile
`NATIVE_OPERATION_MARKERS_ENABLED` defaults to false. Disabled processes use
the original 30-day receipt path and need no new key. This migration and
365-day policy have only been exercised on disposable databases.

## Contract

The owner lock in ExecutionStore.claim serializes native Copilot, keyed
chat, project discussion and image admissions. One transaction inserts the
running receipt and its independent fence before dispatch. Ordinary chat
can still follow a live CONVERSATION response. A marker alone blocks a fresh
claim across those lanes with the existing conflict contract. Saved execution
GET returns 404 after 30 days. At exactly 30 days the original receipt is
still live. At exactly 365 days the fence still applies. Use fresh keys
even after expiration.

PostgreSQL UTC time after locking determines eligibility. Successful
execution, rejected result, failure and unknown outcome keep the same fence.
A new NEEDS_INPUT revision renews protection. A provable local validation
abandonment under the same token releases a fresh claim, or restores the
prior paid clarification without releasing its fence.

Cleanup transfers expiring legacy receipts to markers in the same transaction
that deletes the originals. It checks the requested identity plus up to
128 expired receipts, skips other locked owners, and purges up to 128 expired
markers per admission. Logical expiry works independently of batch progress.
Physical cleanup is opportunistic and may lag with no traffic. Records
already missing when enabled cannot be reconstructed.

## Privacy and switching

Use a dedicated random 32-byte HMAC key encoded as 64 hex characters in
`NATIVE_OPERATION_MARKER_KEY`. A database verifier pins the first effective
key. Missing or substituted keys fail closed. Keep the key separately from
backups through the entire replay and restore horizon. Online rotation
requires a future multi-key migration. Never reset the pin to bypass a
verification error.

The marker stores a keyed tag derived from the existing owner-bound native
receipt ID, internal user FK, key slot and UTC expiry. It remains linkable
personal data. Account erasure cascades, including after privacy journal
reconciliation. The existing manual review rule for Telegram-linked users
stays in place. A new registration does not inherit protection. Delayed
pre-deletion events can be admitted again, so quarantine old ingress before
reopening access. No cross-registration linkage is retained.

Keep dispatch closed while restoring. Check WAL coverage through the last
admission, reconcile the external privacy journal and financial evidence,
verify the pinned key, then check replay before opening. Drain all old
writers and readers before activation. Revision 20261222_0044 requires
a marker-aware transaction for new native admissions when that internal
owner has any live marker. This covers Copilot claims and clarification
revisions, keyed chat, project turns and Telegram image starts. The check
uses a transaction-local owner setting after key verification. An older
binary can still start but PostgreSQL rejects an incompatible write before
dispatch. The current API with markers off refuses new claims for those
owners even for unrelated keys. Other owners keep their original path.
Read-only access and finishing prior claims retain their existing contracts.

Apply the schema before the new readers. Both API and worker roles need
the SELECT privileges used by the trigger functions. No keys are stored in
session settings. These protocol checks protect against accidental version
skew. They cannot cover unkeyed clients, in-flight work, an application
that forges the setting, or a stale database missing its markers.
Downgrade refuses to discard existing markers. Production activation,
physical cleanup policy, key custody and residual replay risk require
separate approval.
