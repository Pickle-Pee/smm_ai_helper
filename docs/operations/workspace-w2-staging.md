# W2 Workspace staging

## Status and boundaries

The isolated loopback mode still requires its disposable database, dummy credential and fake endpoint. Live synthetic staging reuses the Workspace execution, snapshot and recovery paths through the existing AI Core. It has a separate transport policy. Production keeps Workspace conversation history disabled.

Live staging requires explicit approval of the exact canonical payload for each actual OpenAI POST. A compatible endpoint, a reviewed model and an authenticated Workspace scope are also required. The exact-payload rule is a conservative implementation of source admission for synthetic fixtures. It still needs an approved stage corpus and a review workflow for dynamic outputs. Any downstream input that differs from its approval is blocked, including model-derived input to QC, verification, later graph stages and follow-ups. Consequently, this candidate does not yet support an unattended full LIVE acceptance run.

## Outbound policy

- Destination and transport. Only the exact official HTTPS Responses and Images generations URLs are accepted. HTTPS verifies certificates, ignores proxy environment variables and does not follow redirects. Staging image requests exclude the internal user identifier and accept inline bytes only. Responses use `store: false`.
- Origin and access. Only the server-owned Workspace admission path is eligible. The existing recheck validates the request author, organization, project, thread, revision, editor access, current membership version and current brand version. The allowlist is configured by the operator after reviewing exact fully serialized synthetic fixtures. A database name, a feature flag, masking or text submitted by a tester is insufficient.
- Allowed data. Review only synthetic scenario text, synthetic brand facts, synthetic evidence, selected accepted synthetic excerpts and reviewed model-derived text. Disallow production histories, credentials, cookies, session tokens, internal IDs, real personal data, unprojected database rows and internal documents. Reject a payload that contains any of these categories during review. Never copy them into the fixture corpus. Only keep approved SHA-256 digests in staging configuration.
- Context. Workspace history selects at most four accepted turns and 10,000 UTF-8 bytes from the same authorized thread, owner, project, membership and brand version. The history projection contains only roles and excerpts. The live transport independently checks the actual serialized body against 48,000 bytes, a conservative 50,000 input-token estimate including framing, and a 16,000 output-token cap. Actual tokens come from the provider receipt.
- Failure and logging. Each outbound attempt checks the exact digest and atomically reserves a call from the shared Redis ledger. One in-flight call is allowed across backend and worker. Missing approvals, unavailable or exhausted ledger, and uncertain transport outcomes fail closed. An unsupported-region 403 latches the ledger. Do not clear the lock after a lost response or region rejection until the operator reconciles provider usage. Keep only status, timing, safe IDs, model and token counts in provider evidence. Never record authorization, raw HTTP bodies or login links.

## Setup

1. Confirm with the OpenAI project owner that the staging operator and NL runtime access are permitted by the services agreement and the supported country list. Verify a separate staging project and restricted service-account key with read access to models and the required generation endpoints. Confirm approved model IDs, data handling and the spend cap in the project. Verify account and region terms before credentials are provisioned.
2. Build backend and frontend images on CI or another trusted builder. Set the exact candidate SHA as the frontend APP_VERSION. Build with the dedicated SITE_URL and enable CABINET_ENABLED, WORKSPACE_UI_ENABLED, WORKSPACE_IMAGES_UI_ENABLED and EMAIL_AUTH_UI_ENABLED. Review the image digests and load them on the host without building there.
3. Put the files from `deploy/w2-staging` in a dedicated directory. Set `STAGING_BACKEND_IMAGE`, `STAGING_FRONTEND_IMAGE`, `STAGING_POSTGRES_IMAGE`, `STAGING_REDIS_IMAGE`, `STAGING_MAIL_IMAGE` and `STAGING_EDGE_IMAGE` to reviewed digest references. Set `STAGING_HOST` to a hostname in the staging browser certificate. Provide `secrets/edge/tls.crt` and `tls.key`; enable trust only for the test client. Bind both published ports to host loopback. Forward them over the authorized SSH session for the browser and Mailpit and resolve the dedicated HTTPS hostname to loopback on the test client. The provider traffic originates directly from the NL containers.
4. Provision the staging DB password through `secrets/db-password` and the matching dedicated `DATABASE_URL` in `secrets/runtime.env`. Also set `OPENAI_API_KEY`, a fresh `WEB_CSRF_SECRET` and a distinct staging-only `BOT_BACKEND_TOKEN` required for backend startup. Set `WEB_EMAIL_SENDER`, the Mailpit-only `WEB_EMAIL_SMTP_USER` and `WEB_EMAIL_SMTP_PASSWORD`, the reviewed model settings, `WEB_WORKSPACE_STAGING_MODELS` and `WEB_WORKSPACE_STAGING_PAYLOAD_SHA256` as JSON arrays. Generate a TLS server certificate for `staging-mail` and place it, its key and separate Mailpit SMTP and UI authentication files in `secrets/mail`. Mount its CA as `secrets/smtp-ca.pem`. Restrict access to the staging directory and secret files. Mailpit stays on the internal data network. The staging edge forwards its authenticated UI on a dedicated host-loopback port reached over the SSH tunnel. Mailpit runs without relay and uses dedicated SMTP credentials.
5. Approve input categories and exact digests against the isolated synthetic test corpus. Compute digests with `app.llm.staging_policy.payload_digest` using the complete final endpoint envelope including schema, settings and `store: false`. Review dynamic stages individually before allowing transmission. Do not populate approvals from arbitrary browser requests or from logs.
6. Reconcile the original text-call allowance with the three prior rejected POSTs and any other recorded calls. An original allowance of 32 means at most 29 before any new runs, assuming exactly those three and an explicit allowance. Preserve the existing image allowance if the owner confirms it is unused. Initialize the `brenvio:w2:provider-budget:v1` hash on the dedicated persistent Redis exactly once with confirmed `text` and `image` counts. Do not reset counters for a new container or rehearsal. Set and verify provider-side monetary limits separately. Counts are not costs.
7. For operational commands use `docker compose -p brenvio-w2-staging -f compose.yaml`. Validate configuration quietly, start with `up --no-build -d --wait`, and confirm backend readiness, container network separation, TLS and limits before accepting traffic. Run `python -m scripts.w2_staging_provider_preflight` inside the running `staging-backend` and then `staging-worker` with `exec -T`. It performs authenticated GET /v1/models from each runtime and logs only status, model allowlist, DNS record count, network namespace, cgroup limits and remaining call counts. Stop after a failed preflight. There is no inference in preflight.

## Production monitoring

Measure production readiness latency and queue depth before start and every 15 seconds during the single sequential run. Capture five minutes of baseline under representative production traffic. The proposed initial limits in Compose total 1,216 MiB and 1.20 vCPU for steady state, plus the 192 MiB migration container before the app starts. Use one fixed worker lane and one graph lane. Check host and container memory, swap, events, disk and CPU. Treat these thresholds as provisional until repeated baseline confirms the headroom.

| Metric | Stop staging when |
| --- | --- |
| Available RAM and swap | RAM below 768 MiB twice in succession, or swap grows by 128 MiB over baseline with continued swap-in/out |
| OOM | Any new host or container OOM event |
| Host CPU | Idle below 15% for 60 seconds |
| Production readiness and latency | Readiness fails or baseline p95 readiness latency triples and exceeds 100 ms for 60 seconds |
| Production backlog | Pending + running count grows by five or oldest pending age grows by 60 seconds in two successive samples |
| Root or Docker data disk | Free space below 10 GiB or filesystem usage above 80% |

Use `stop staging-edge staging-worker staging-backend staging-web staging-mail` on the named staging project during an incident. After evidence collection, `down` without `--volumes` removes the temporary project containers and networks while preserving staged evidence, database and budget state. Never run global prune. If the run failed with a possibly accepted call, stop and reconcile before reusing the preserved ledger.

## Browser acceptance and evidence

Use genuine browser → isolated HTTPS → Web API → shared AI Core / worker → OpenAI → durable result → browser. Exercise email verification via Mailpit with a reserved synthetic domain. For each row save the UTC timestamp, redacted request and visible result, execution route, actual model, provider request ID/status/error, usage and latency, cost source, Quality Gate result, saved-result reference and provider call delta on reopen. Ensure every reopen and refresh of an already accepted result records zero new POSTs.

| Scenario | LIVE evidence |
| --- | --- |
| Web-only user and email verification | Pending |
| Project and brand creation | Pending |
| Ordinary conversation | Pending |
| Previous answer continuation | Pending |
| Exact point reference | Pending |
| Requested response format | Pending |
| Clarification | Pending |
| Positioning | Pending |
| Full strategy | Pending |
| Strategy continuation | Pending |
| Mentor | Pending |
| Image generation | Pending |
| Browser refresh | Pending |
| Staging worker recovery | Pending |
| Saved result reopening and zero delta | Pending |
| Tenant isolation | Pending |
| Desktop and mobile rendering | Pending |

Archive only sanitized evidence. Keep Compose, immutable candidate SHAs and image digests, the measurement log, usage and cost reconciliation, fixtures and CI records for future staging runs. Keep SMTP proofs, keys and unredacted project/runtime details out of GitHub.
