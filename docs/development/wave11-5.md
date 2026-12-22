# Wave 11.5 offline candidate

## Direct image requests

The legacy bot endpoint POST /images/generate now requires request_key in the
JSON body (1–128 characters, no whitespace). Reject unkeyed calls with 422
before any generation. This intentionally breaks unkeyed callers. Upgrade
every client first, block the route and drain older API processes during
rollout and rollback. Old binaries ignore the key and can still spend.
Never forward queued requests to them. No backfill for old UUIDs.

Use one fresh unpredictable key per authorized operation. Reuse that key
and identical input on transport loss. A new key or registration can spend
again. No automatic re-keying. A conflict or unresolved outcome returns
409. Stop and reconcile billing and storage if a read cannot recover the
original. The successful response and actor-scoped PNG GET are unchanged.

The direct_image step occupies the existing telegram_image.v1 identity
under the user lock. No queue or delivery. Other Telegram lanes conflict.
A digest binds request and effective brand, including any selection.
The running receipt commits before the brief. Normal cancellation or failure
leaves an ambiguous receipt. Process death can leave running indefinitely.
Neither permits takeover. Before writing the last file the service commits
random IDs, mode, preset and SHA-256 digests. Replay requires the complete
set in the original owner's existing volume. Missing, partial or changed
bytes block delivery. Repeated reads do not invoke the brief or generator.
No raw provider output, new storage tier, flag or schema change.

Keep the receipt for the same lifetime as the existing image operation.
It is personal data. Do not clear stalled rows to unstick requests.
Before erasure, reconcile interrupted work and quarantine delayed ingress.
A stale database without the receipt or a lost image volume is outside the
guarantee. Restore database and volume together and reconcile the spend log.
The SQL trigger in 0044 cannot fence an older direct API that writes no row.
Other routes retain their own recovery boundaries.

## Bounded language changes

A how-to title can contain an advertising platform while the publication
has a separate explicit destination. Announcements and mailing to followers
use the same action and role validation. Explicitly attributed payments
share observed period alignment. Distributive counts require a frequency
on that operand. Unsupported or incomplete observations require clarification.
No new model, tool, metric or prompt expansion.
