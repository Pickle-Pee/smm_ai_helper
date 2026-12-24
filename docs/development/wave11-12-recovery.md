# Wave 11.12 · Independent spend evidence and recovery drill

**Decision — HOLD LIVE.** This is an offline acceptance procedure for a bounded,
single-host series. It provisions no infrastructure and authorizes no cutover.
The [11.10 journal protocol](wave11-10.md), [11.11 plans](wave11-11.md),
[restore fence](../operations/security-recovery-runbook.md) and
[SQL spending envelope](../operations/provider-spending-envelope.md) still apply.

## Keep the evidence outside the restore boundary

| Owner | Required control | Evidence for the release record |
| --- | --- | --- |
| Operations | One persistent host-local filesystem for SQLite, sidecars and `.head`, shared by every sender. Exclude it from application, VM and volume rollback. Restrict its private directory to the dedicated writer identity. Require reliable locks and fsync. | Inventory of all senders, mount and backup exclusion checks, writer ACL test, stop/drain evidence |
| Recovery operator | Independently controlled encrypted archive with immutable versions. Application and restore identities cannot replace the archive, recovery keys or external records. | Restore rehearsal into a new isolated directory, checksum verification and negative write tests under those identities |
| Finance and release owner | Independently record series, manifest and pricing digests, instance pin, epoch, latest event sequence, witness, UTC cutoff, sender image revisions, approved limits, reconciliation evidence and approvers. | Append-only dated record plus provider evidence through the stop time. No prompts, raw credentials or customer content in the record. |

Take a verified quiescent copy before changes, after each series and before
retiring or advancing an epoch. Stop and fence **all** processes, including
suspended workers and diagnostics, before copying. Keep a complete set and
file hashes together. Never pair a newer database with a different witness.
Keep originals unchanged. The owner must approve retention covering every
restorable snapshot, replay window and audit obligation, then controlled
disposal. This plan adds no customer history retention. No automatic budget
rollover or expiry of replay protection.

## Stop, verify and recover

1. Deny provider egress independently of the binaries before any restore or
   rollback. Close dispatch and ingress, stop worker claims, polling, delivery
   and mail. Record the last confirmed activity and preserve in-flight evidence.
   Verify the external deny on every lane without sending a provider request.
2. On an isolated copy with writers stopped, verify checksums and SQLite
   `PRAGMA integrity_check` (one `ok`). Check `SELECT COUNT(*), MAX(seq) FROM events`
   against the external sequence (empty means zero). Compare the full
   `.head` bytes with the independently recorded witness. Run
   `app.llm.spend_journal.inspect(Authority(copy_path, approved_pin, approved_epoch))`
   against the working copy. It opens an existing writable database and checks
   integrity of the pair, pin and epoch. Check the manifest and pricing against
   the approved plan. A local pass cannot detect a consistent earlier copy of
   both files in one epoch. Even a matching external checkpoint needs independent
   accounting for every subsequent interval through the cutoff.
3. Restore only application data and media to a separate destination. Check
   the schema, use the restore fence with verified external erasure evidence,
   reconcile all revocations and verify a second fence run changes nothing.
   Restored sessions are invalid. The recovery barrier allows only designated
   GETs with read-only database transactions and valid authorization. It cannot
   create a session or materialize missing snapshots. Do not bypass these
   restrictions to inspect results.
4. Match the journal call to the SQL reservation UUID and any
   `workspace_provider_usage.call_id` after UUID normalization. Check
   operation, stage, attempts, wire digest, usage and provider receipts.
   Sum **all** journal ceilings per operation and series, including refused
   and reconciled attempts. Compare both money and POST counts with limits.
   Recompute SQL totals independently with this read-only query.

```sql
SELECT b.blocked, b.limit_microusd, b.held_microusd, b.charged_microusd,
       COALESCE(SUM(r.max_microusd) FILTER (WHERE r.charged_microusd IS NULL), 0) AS recomputed_held,
       COALESCE(SUM(r.charged_microusd), 0) AS recomputed_charged
FROM provider_spend_budgets b
LEFT JOIN provider_spend_reservations r ON TRUE
WHERE b.id = 1
GROUP BY b.id;
```

5. Expect one row, matching totals and held plus charged within limit.
   Investigate every gap, including SQL-only holds after a lost commit ACK,
   journal-only calls after restore, and started usage without settlement.
   An unsent SQL release needs evidence from the original transport. An
   unknown outcome retains its full ceiling. For restricted staging reconcile
   Redis tokens, in-flight state, aggregate and per-operation limits separately.
   Never recreate a missing ledger from default values.
6. On Redis wakeup loss use the durable PostgreSQL queue and existing leases.
   A replacement worker must claim after expiry and reject stale completion.
   Resolve existing browser requests by their original author, key and revision.
   Only an unclaimed pending request permits same-key resubmission or cancellation.
   Read completed snapshots. Never regenerate an ambiguous or missing result.
   Preserve delivery identifiers, claims and tombstones across restores.
7. For missing, corrupt, stale or unverifiable evidence, keep egress closed.
   A crash at `reserved` or `dispatching` can look like a busy slot. No timeout,
   process restart or cancellation releases it. Escalate to finance and the
   recovery operator. With independently verified evidence and separate
   approval, the 11.10 offline `reconcile` operation retires a hold at the
   full ceiling and advances the epoch. Archive that transition and distribute
   the verified epoch to all authorized senders. Resolve SQL and staging holds
   separately. Retire the series closed if completeness cannot be proved.
   Keep old or mixed binaries behind the deny. Any reopening requires a new
   owner decision after the checks above, including the independent archive
   rehearsal and billing review.

## Isolated evidence

The targeted run on 2026-12-24 passed 125 tests with Python 3.11 in Docker,
disposable PostgreSQL 15.20 and Redis 7.4.12, local SQLite and controlled
transports. There were 84 deprecation warnings. No external provider requests.
Separate runs and fixture budgets must not be added to the product acceptance counts.

| Fault injected | Observation |
| --- | --- |
| Application restore | A real `pg_dump -Fc` and `pg_restore --exit-on-error` into a fresh database preserved schema `20261222_0044`. The first auth fence revoked one session and blocked one budget. The second changed zero rows. No live sessions remained. The owner-scoped service read a seeded CHAT_REPLY with the original canonical SHA-256. The blocked empty budget matched recomputed zeroes. This nonproduction fixture had no erasure journal. |
| Lost Redis wakeups and worker restart | The Web graph test deletes the actual Redis queue key and drains durable work after rebuilding services. Graph and fixed workflow tests also inject failed wakeups. A child process exits after claiming a job. Another cannot claim during the lease, resumes after forced expiry and advances the workflow. Stale finish and duplicate Telegram delivery regressions remain covered. |
| Confirmed or unknown dispatch followed by SQL rollback | For each case one mock text POST, one independent 20 microUSD ceiling. SQL records 1 charged and 0 held on success, 0 charged and 1 held on timeout. Injecting an empty funded pre-call SQL image cannot make the same delivery send again. The unknown also blocks a different actor. Zero additional POSTs, unchanged journal. SQL and journal ceilings intentionally differ. This is a fault injection, never a recovery procedure. |
| Same-epoch rollback of both journal files | A pre-call pair passed local inspection with zero calls after one confirmed mock POST. Its witness differed from the separately captured latest bytes. The local dispatch switch remained closed and no replay reached transport. This demonstrates why an external deny and proof of recency are mandatory. |
| Lost witness | No replacement file or POST. In read-only recovery, the saved result and digest matched, the other owner received 404 and a write received 503. |
| Other journal faults | Existing tests cover missing database, torn pair, replacement instance, wrong pin or epoch, changed prices, unknown usage, interrupted reserve and settlement, and stale senders after reconciliation. |

To reproduce the automated subset, point `MVP_TEST_DATABASE_URL` at a fresh
disposable `smm_mvp_test_*` database and `REDIS_TEST_URL` at an isolated test
database. Disable external egress. Run pytest with the files below and the
five named worker tests. The SQL restore drill above was run separately.

```text
tests/test_wave1112_recovery.py
tests/test_spend_journal.py
tests/test_dynamic_spend.py
tests/test_provider_spend_postgresql.py
tests/test_provider_wait.py
tests/test_workspace_staging_policy.py
tests/test_recovery_read_postgresql.py
tests/test_auth_restore_fence_postgresql.py
tests/test_telegram_request_identity_postgresql.py
tests/test_web_workspace_requests_postgresql.py
tests/test_graph_postgresql.py::test_real_graph_restart_redis_loss_and_concurrent_advance
tests/test_graph_postgresql.py::test_expired_claim_is_fenced_and_replacement_finishes_once
tests/test_marketing_mvp_postgresql.py::test_commit_publication_crash_redis_loss_and_expired_worker_are_recoverable
tests/test_marketing_mvp_postgresql.py::test_separate_worker_process_crash_and_restart
tests/test_marketing_mvp_postgresql.py::test_uncertain_telegram_send_is_not_replayed_after_restart
```

No external immutable storage, physical power-loss, infrastructure rollback,
production media restore, real billing or SLA was validated. These remain
deployment gates.
