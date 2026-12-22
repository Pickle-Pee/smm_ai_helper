# Graph generation recovery

Revision 20261221_0043 is additive. Default off. Only newly admitted runs with Responses governance and GRAPH_CHECKPOINT_ENABLED are marked. Positioning with durable verification keeps its own draft and reviewer protocol. No staging budget support. No change to synchronous receipts or image retention. Deployments and activation require a separate decision.

## Isolated rehearsal

Use an empty PostgreSQL database, an internal network and mock HTTP. Run tests/test_graph_response_checkpoints.py on Linux with MVP_TEST_DATABASE_URL set to that database. The suite supplies ephemeral keys. Never use a shared database. Tests inject process death, change test budgets and delete synthetic fixtures.

The worker needs GRAPH_CHECKPOINT_KEYS as a secret JSON object mapping version names to independent, random 32-byte AES keys encoded in base64. GRAPH_CHECKPOINT_ACTIVE_KEY names the writer. Use a separate key source from markers, outbox, sessions and privacy journal. Give only the worker service access. Stage the new version on every reader before selecting it on writers. Drain old writers and retain old decryption keys until no live or recoverable backups require them. Never recycle a name. Revoked keys fence their rows.

GRAPH_CHECKPOINT_TTL_SECONDS accepts 1 through 86400, with an isolated default of 3600. Schedule python -m app.orchestration_runtime.checkpoints periodically with the worker role. Each invocation deletes up to 500 due rows. Monitor oldest expiry and repeat until backlog is empty, including after stopping admission. Expiration uses the database clock. Accepted artifacts consume their row in the same transaction. Rejections and unsettled cases remain private until TTL or cascade deletion. Neither purge nor disabling the reader removes the parent retry fence.

## Failure and rollback

HTTP completion precedes PostgreSQL durability. A crash in this interval can lose a paid answer. Reserved, unknown and successful calls are fenced independently of ciphertext. A checkpoint is a private input to the original executor. A replacement needs current scope, lease, identical request, compatible plan, usage and confirmed spending evidence wherever required. Validation, gates, publication and notifications follow the ordinary path. Missing or conflicting accounting requires investigation and never authorizes a second POST.

Revision 20261222_0044 checks the transaction-local job ID on acquisition of a protected graph lease. A legacy claimant receives a database error before dispatch. Current workers with the flag off skip protected runs during polling and continue to process other work. Re-enable a compatible reader before TTL expires to recover a saved answer. The check cannot stop an already running process, renew an expired checkpoint or resolve uncertain accounting. Downgrade also checks for marked queued or running graphs even without a checkpoint.

Before any future change stop admission and drain all API and worker versions. Older workers cannot interpret the opt-in flag. Keep the compatible reader isolated during rollback. After restoring PostgreSQL, apply the erasure journal and reconcile WAL coverage, outstanding receipts, key revocations, usage and ledger before dispatch. A stale backup alone is not proof of no spend. Downgrade refuses nonempty storage. Never delete unresolved financial evidence to enable rollback.
