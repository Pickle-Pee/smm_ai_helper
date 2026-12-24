# Wave 11.13 · Independent journal placement and rollback

**HOLD for paid dispatch.** The current repository supports a single Linux
Compose host and a bounded spending series. The base Compose file mounts
PostgreSQL and media. The provider-state overlay adds an operator switch.
Neither file places the independent spending authority. No running environment
was inspected or changed. The following is a placement proposal and an offline
rehearsal.

## Mounts on the existing host

Use a persistent local filesystem that the host operator can exclude from
application, database, Docker data-root **and VM** rollback. Require working
SQLite locking, durable sync and one shared instance for every sender. Prefer
an existing separately managed local block volume. Record its filesystem UUID,
mount identity, snapshot policy and rollback exclusions outside the host. A
directory on a disk that rolls back with the VM fails this check.

Mount it at `/srv/brenvio-finance`. Keep the mountpoint on the root filesystem
empty. Only the mounted filesystem contains `series-01`, owned by 10001:10001
with mode 0700. Use a private umask for provisioning. The witness
`dispatch.sqlite.head` can inherit a wider file mode, so verify directory
traversal as well as file modes. Mount the directory for SQLite sidecars.
Require a host preflight that checks the expected filesystem UUID and the
resolved device and inode of the directory in each container. Refuse startup
on fallback storage, missing files or different instances.

Proposed additional Compose input for the standard backend and worker, after
`docker-compose.yaml` and `docker-compose.provider-state.yaml` follows.
The Telegram bot delegates to the API. Keep the bot on the operator switch and
give it no journal write access. Inventory any other direct provider client and
exclude it from dispatch until it shares the same controls.

```yaml
x-journal: &journal
  type: bind
  source: /srv/brenvio-finance/series-01
  target: /var/lib/brenvio-finance
  bind:
    create_host_path: false
x-path: &path
  PROVIDER_JOURNAL_PATH: /var/lib/brenvio-finance/dispatch.sqlite
services:
  backend:
    environment: *path
    volumes: [*journal]
  worker:
    environment: *path
    volumes: [*journal]
```

This example supplies no spending authority. Confirm the same approved
`PROVIDER_JOURNAL_PIN`, `PROVIDER_RECOVERY_EPOCH`, manifest and pricing digest
against protected release records on all senders. Preserve the PostgreSQL
envelope and any staging controls. Keep the independent authority separate
from the privacy erasure journal. Do not copy it into an image, ordinary
backup or rollback script. A writer can modify both local files. The archive
and latest checkpoint must remain outside that trust boundary.

## Stop, checkpoint and restore

1. **Network operator.** Before rollback, deny outbound traffic independently
   of application code across all sender namespaces, including forwarded Docker
   traffic, IPv4, IPv6, existing connections, proxies and old revisions. Prefer
   isolation with only the recovery database reachable. Verify the deny with
   route and policy checks and a controlled sink, without provider calls. Keep
   this restriction through all further steps. Close ingress, queue claims,
   workers, bot polling, delivery, SMTP and diagnostic senders. Fence suspended
   processes and preserve in-flight evidence.
2. **Host operator.** Verify the root-controlled switch is closed with
   `python -m scripts.provider_dispatch_state verify closed <device:inode>`
   under UID/GID 10001 in every sender. Use the existing read-only directory
   bind, with the source identity obtained on the host. The application switch
   cannot stop a suspended or incompatible binary by itself.
3. **Finance and backup operators.** With all writers stopped, capture the
   SQLite file, its witness and any sidecars as one quiescent set. Retain the
   original unchanged. Hash each file and record the full witness bytes,
   event count, latest sequence, pin, epoch, series, manifest and price digests,
   sender revisions, UTC cutoff and approvers in a separately controlled
   append-only record. Archive encrypted versions outside the rollback boundary,
   with separate key custody. Deny replacement or deletion by application
   and application-restore identities. Capture before and after each bounded
   series, before rollback and on both sides of any epoch change.
4. **Recovery operator.** Restore into a new private working directory.
   Compare the file inventory and hashes against the external record before
   opening. Verify `PRAGMA integrity_check` returns exactly one `ok` and
   `SELECT COUNT(*), COALESCE(MAX(seq), 0) FROM events` matches the checkpoint.
   Compare witness bytes and run
   `app.llm.spend_journal.inspect(Authority(path, approved_pin, approved_epoch))`
   on the working copy only. Inspection opens SQLite read-write. A consistent
   earlier pair in the same epoch passes local checks. Require independent
   accounting through the actual shutdown cutoff, including any interval after
   the last checkpoint. A missing interval keeps dispatch closed.
5. **Application recovery.** Restore PostgreSQL and media separately, without
   mounting the journal. Verify schema compatibility, apply the
   [credential and erasure fence](security-recovery-runbook.md) to the isolated
   destination, reconcile revocations, repeat the fence and require zero
   changes. Keep workers stopped. Match restored requests and stages to the
   independent calls, SQL reservations, Usage and provider evidence using
   the [reconciliation procedure](../development/wave11-12-recovery.md).
   A missing SQL row cannot release a hold. A restored queued row cannot
   authorize replay of a previously sent stage. Preserve all uncertain
   ceilings, including stranded reserved and dispatching records. Do not
   resume when identity, cancellation, stage or epoch evidence is incomplete.
   A pre-cancellation SQL backup can contain an apparently eligible job with
   no spend history. **Require a fresh independently approved recovery epoch
   before any worker restart after SQL rollback**, even with zero calls.
   Quarantine old admissions and reconcile cancellations. A same-epoch writable
   restore is unsafe. Never rewrite a queued digest to make an old job eligible.
6. **Read-only rollback.** Run only a compatible API with the recovery barrier,
   a dedicated SELECT-only database identity using read-only transactions,
   read-only media and no journal writer mount. Confirm the designated GET
   allowlist, current permissions, no session renewal, no materialization and
   rejected mutations. Restored sessions are revoked. Recovery cannot create
   a login, so public reads may remain unavailable. Keep maintenance mode
   when a compatible read path or valid authorization is missing. Reopening
   requires separate owner approval after every gap has been resolved.

## Evidence from the disposable rehearsal

On 2026-12-24 the proposed overlay resolved with `docker compose config
--no-env-resolution` using an example operator path. Both sender mounts
preserved the images volume and read-only switch. The bot received only the
switch. Migration and database services received no journal. This was a
configuration check. The separate Linux rehearsal used disposable Docker
volumes on one machine, Python 3.11.18, SQLite 3.54.1 and PostgreSQL 15.20.
It simulated the separation of duties and mount boundaries.

| Probe | Observed |
| --- | --- |
| External stop | The isolated PostgreSQL namespace had only loopback. Sender and recovery probes to documentation address 192.0.2.1 port 443 returned ENETUNREACH. The mounted closed switch passed the service-user verifier. Application admission refused dispatch. |
| Database rollback | A pre-call `pg_dump -Fc` was restored with `pg_restore --exit-on-error` into a fresh database at revision 20261222_0044. Two mock POSTs in the source had left 2 SQL reservations, 1 microUSD charged and 1 held. The restored image had zero of each. The first restore fence blocked one budget and the second changed nothing. This fixture had no external erasure entries. |
| Independent evidence | Six journal events remained across the database rollback. The two calls were confirmed and unknown, with two 20 microUSD ceilings. The source and restored working copy matched the separately captured sequence, SHA-256 and full witness. The earlier valid pair in the regression passed local inspection and failed the independent comparison. No additional mock POST reached transport on replay or another actor's attempt under the unknown hold. |
| Backup and recovery | An offline process encrypted the quiescent pair with a disposable Fernet key on a separate volume. A fresh process rejected a truncated archive and recovered the intact one into an empty working volume. Under UID 10001, read-write opens of the archive, test key and switch returned EACCES, and the original journal returned EROFS. The isolated inspection process had read-only mounts for these negative tests. Leave archive and key unmounted in service containers. |
| Read-only rollback | On the restored database a read-only transaction read the blocked budget and rejected a no-op UPDATE with SQLSTATE 25006. Separate ASGI regressions with valid fixture sessions returned the saved owner result, 404 to another owner and 503 on writes. |

The automated subset passed 61 tests with 13 warnings. Run against an empty
disposable `smm_mvp_test_*` PostgreSQL database with `MVP_TEST_DATABASE_URL`
and `DATABASE_URL` pointing there, test credentials, external egress blocked
and provider URL on loopback. The mount, network, encrypted backup and
pg_dump probes above were separate from pytest.

```sh
python -m pytest -q tests/test_wave1113_journal.py tests/test_wave1112_recovery.py \
  tests/test_recovery_read_postgresql.py tests/test_auth_restore_fence_postgresql.py \
  tests/test_spend_journal.py tests/test_dynamic_spend.py tests/test_provider_spend_postgresql.py
```

## Owner decision before paid staging

Confirm an existing rollback-excluded disk, independently retained immutable
backup versions, separate recovery key custody, an audited finance checkpoint
store and network deny authority. Require a rehearsal on the target topology,
including a VM rollback exclusion test, ACLs for actual restore operators,
durability under failure, erasure and media recovery, approved recovery time
and recovery point, retention and provider accounting. The local volumes share
one host and do not establish these properties. Host, network, storage and
finance permissions require named owners. If existing services cannot provide
these controls, separate storage, archive retention or network controls may
incur costs. Obtain a specific decision and estimate before provisioning.
No infrastructure, funding, credential, release or deployment action is
authorized by this plan.
