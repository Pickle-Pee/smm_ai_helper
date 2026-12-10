# Brenvio restore and credential recovery

## Isolate and restore

1. Record the backup identifier, capture timestamp, environment, manifest hashes and the exact database schema and image versions. Verify authorized access, encryption and the key recovery path before reading a protected backup. Preserve the secure original according to its retention policy.
2. Provision an isolated restore environment and a separate empty PostgreSQL database and image volume. Keep browser ingress, Telegram polling, SMTP and provider egress closed. Use restored-service accounts with scoped access to the recovery environment.
3. Validate PostgreSQL and image archive integrity and restore them into the isolated destination. Reconcile database and file snapshot timestamps and spot-check authorized artifact reads using synthetic or approved restricted fixtures. Record any missing records and files.
4. Verify the migration head and schema at the chosen revision. With application admission and workers paused, verify the destination of `DATABASE_URL` and run `python -m app.auth_restore_fence --apply` there. Confirm counts from the committed operation. A second run should report zero changes.
5. The fence revokes restored browser sessions and consumes restored login, account-link and email proofs. It clears unfinished encrypted email payloads, marks their state unknown and blocks the production provider envelope. Preserve the durable records for incident review and reconcile spending before re-enabling provider dispatch. [Spending envelope](provider-spending-envelope.md).
6. Supply the verified external erasure journal and key to the restore fence. Confirm that erased accounts and owned media from the snapshot were removed. Reconcile other membership and identity revocations from a trusted record outside the snapshot. Keep admission closed if any evidence is unavailable. Rotate affected credentials and email or provider keys before readiness verification. Keep Redis state isolated, verify authoritative queue state in PostgreSQL, and confirm any ambiguous external delivery disposition before resuming workers. [Personal data lifecycle](account-data-lifecycle.md).
7. Record measured recovery elapsed time and latest accepted recoverable point. Check them against approved RTO/RPO for the actual data volume. Require release-gate evidence and an authorized operator decision before re-enabling traffic.

## Synthetic drill

On 2026-12-10 a PostgreSQL 15 dump containing synthetic authentication and outbox state was restored into a separate disposable database with no external provider access. The first run fenced one stored record in each of the five auth/outbox groups and the second changed zero records. The account row remained and Alembic reported no pending schema operations. Dump, restore, both fence runs and schema verification took 6.4 seconds in that small environment. The credential rejection regression and adjacent lifecycle suite passed nine tests.

This drill measures the synthetic database path. Production data volume, backup encryption, offsite recovery and real file archive restoration, credential rotation and deletion reconciliation require operator evidence.
