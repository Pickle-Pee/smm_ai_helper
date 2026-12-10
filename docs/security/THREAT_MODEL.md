# Brenvio release threat model

Baseline captured 2026-12-10. This is a repository and synthetic integration assessment. Release verdict **NO-GO**. See [findings](SECURITY_FINDINGS.md), [access matrix](API_ACCESS_MATRIX.md), [data flow](DATA_FLOW.md), [security backlog](SECURITY_BACKLOG.md) and [ASVS coverage](ASVS_COVERAGE.md).

| Repository surface | Candidate and verified evidence |
| --- | --- |
| Backend integration | `master` at `e0c53772a1aa9e68c234896571c968c7b79ef671`, ancestor of the audited branch. The candidate sits on the open release stack, including the durable outbox. [Default branch CI](https://github.com/Pickle-Pee/smm_ai_helper/actions/runs/46428645891), [outbox PR](https://github.com/Pickle-Pee/smm_ai_helper/pull/301). |
| Backend release tip | `b07107129c68287277b87b5e3cc42ca21c3677f1`, Python and container-smoke passed on this SHA. [PR #302](https://github.com/Pickle-Pee/smm_ai_helper/pull/302), [CI](https://github.com/Pickle-Pee/smm_ai_helper/actions/runs/48432090576). |
| Frontend integration | `main` at `248f6e3d39f160cd958355da94fd45b452cb8363`. Both repositories' default branch metadata reported `protected: false`; release-stack branch protections require independent verification. |
| Frontend release tip | `150df9371dc2d03ddd73aa40cb6e64ee650194e3`, stacked on Web qualification PR #59. Build, contract and five Docker smoke modes passed. [PR #59](https://github.com/Pickle-Pee/smm_ai_helper_web/pull/59), [PR #60](https://github.com/Pickle-Pee/smm_ai_helper_web/pull/60), [CI](https://github.com/Pickle-Pee/smm_ai_helper_web/actions/runs/48421142918). |
| Joint API contract | Web OpenAPI projects backend `9623f01b57a314a3b28313bf4dbef34ae207f6a5`; the difference to the backend tip touches model transport and execution code and leaves routers, Web DTOs and migrations unchanged. The passing frontend contract check covers its pinned projection. Pair-level browser/runtime evidence remains open. [Web OpenAPI](https://github.com/Pickle-Pee/smm_ai_helper_web/blob/150df9371dc2d03ddd73aa40cb6e64ee650194e3/docs/api/web-api-v2.openapi.yaml). |
| Database | One Alembic head, `20261209_0040` for durable mail. Offline-provider test environment applied all migrations on PostgreSQL 15, with `alembic check` reporting no new operations. Existing production data and restore compatibility need operator evidence. |

The audit is stacked on backend #302. The parallel release PRs retain ownership of their commits. Compare the candidate and re-run qualification when the stack advances.

## Principals and protected assets

The browser carries a session cookie and an anti-CSRF value. A Telegram user is resolved through the bot boundary and persisted identities. The worker acts on persisted tenant/actor and job identifiers; Redis wakeups carry scheduling hints. Operators manage deploy admission, secrets, restores and access to infrastructure. PostgreSQL owns state and audit-relevant versions. SMTP, Telegram and the model provider receive independently scoped data. Treat model responses, fetched public data and all user input as untrusted.

## STRIDE

| Category | Boundary and abuse case | Control and remaining assurance |
| --- | --- | --- |
| Spoofing | Browser → API, Telegram → bot → API; stolen proof, credential stuffing, forged actor or wrong browser | Purpose-bound proof and CSRF; hashed cookies; rate counters; Telegram bot bearer. Add configurable network trust, scoped service credentials, current-password policy, revocation and release-edge verification. |
| Tampering | API → transaction / queue / storage; foreign parent or role; stale jobs; mixed ownership or repeated writes | Scoped lookups, expected versions, idempotency and claims. Cover all nested lookups and role/membership transitions with concurrent tests. |
| Repudiation | Privileged changes, sessions, grants and provider charges | Durable receipt and job states provide partial evidence. Add audit events, authorization denials and a documented access/retention policy for logs. |
| Information disclosure | API → UI, Telegram chat, email, model provider, filesystem, logs, backups | Scoped DTOs, redacted errors, TLS SMTP, encrypted outbox and guarded file lookup. Verify actual TLS/endpoints and downstream retention, link handling, logs, dumps and canaries. |
| Denial of service | Public proofs, password verification, slow requests, shared limiter, worker queue, large renders and paid workloads | Bounded password shares per process, staging body limit, durable claims and some scoped quotas. Verify request admission, resource isolation, global control design and recovery under failure. |
| Elevation of privilege | Browser roles, legacy Telegram service trust, worker execution and model-to-tool boundary | Server-side principal and role checks, scoped worker revalidation and typed outputs. Prove service separation, live revoke fencing and authorization of each tool input. |

Additional abuse cases include email bombing, account farming, tool instruction injection through retrieved content, repeated exports, and sending account links to a non-private chat. The text model can propose a route or content. Application code and persisted permissions must decide what data and effects are allowed.

## Evidence scope

The initial 16-file suite ran against isolated PostgreSQL 15 and Redis 7 using synthetic users and an unreachable local model provider. The suite passed all 105 cases with zero skips. It covered Web session and authentication, email credential/outbox, links, legacy HTTP and safe-fetch boundaries, projects, documents, usage, sharing, workspace requests and images. See tests linked in the registry and ASVS map. Source inventories do not establish completeness of individual controls across every endpoint.

Production registration/deployment, production access tests, verified historic credential revocation, actual runtime policies, dependency/container scan gate, a restore drill and joint RC qualification are open. No paid interfaces were exercised in this audit.
