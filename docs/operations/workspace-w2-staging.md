# W2 Workspace staging

## Status and boundaries

The isolated loopback mode still requires its disposable database, dummy credential and fake endpoint. Live synthetic staging reuses the Workspace execution, snapshot and recovery paths through the existing AI Core. It has a separate transport policy. Production keeps Workspace conversation history disabled.

Live staging admits a reviewed source corpus and runs the normal AI Core. The operator binds each complete submitted fixture and brand projection to the owner, organization, project, thread, revision, membership version and brand version. Inline synthetic evidence is part of the approval. Network-acquired evidence is disabled in this mode. The database name and feature flag are runtime guards.

A server-owned provenance record binds the current corpus to the durable Workspace request, frozen brand, and selected history. API calls and workers recheck the same Workspace scope before egress. Accepted history comes only from authorized, completed results of the same corpus and dialogue. Graph jobs continue through the existing persisted plan, leases and accepted dependencies. Mentor questions need their own source approval against the source strategy scope. Mentor reuses accepted case artifacts and prior admitted Mentor turns, and excludes user feedback from its staging packet.

## Outbound policy

- Destination and transport. Only the exact official HTTPS Responses and Images generations URLs are accepted. HTTPS verifies certificates, ignores proxy environment variables and does not follow redirects. Staging image requests exclude the internal user identifier and accept inline bytes only. Responses use `store: false`.
- Origin and access. A server-owned Workspace path checks current editor access, the original revision, membership and brand versions. It rechecks the approved source and the integrity of the frozen execution. Legacy history without this provenance stays excluded. A changed corpus invalidates records from the previous corpus, so configure all approved fixtures for the dialogue before the first turn.
- Allowed data. Review synthetic submissions, brand fields, inline evidence and Mentor questions. Existing AI Core stages may pass model-derived intermediates within that execution under their normal contracts and Quality Gates. Never include production histories, personal data, credentials, internal documents, or external/private sources in the corpus. Keep only source digests in runtime configuration. Static provider fixtures can still use exact canonical payload digests.
- Context. Workspace history selects at most four accepted turns and 10,000 UTF-8 bytes from the same authorized thread, owner, project, membership and brand version. The history projection contains only roles and excerpts. The live transport checks ordinary bodies against 48,000 bytes and a conservative 50,000 input-token estimate including framing. Provenance-bound strict module execution and independent Positioning verification can use up to 160,000 bytes and a conservative 162,000 input-token estimate. The GPT-6 Luna Virtual CMO profile can use up to 200,000 bytes and 202,000 estimated input tokens when it explicitly selects Standard processing and the existing ledger reserves at least 38,000 microUSD per attempt. This floor includes default 30-minute input cache writes and the regional premium. All text paths retain the 16,000 output-token cap. Actual tokens come from the provider receipt.
- Failure and logging. Every actual POST, including retries, verification and QC, reserves a text/image attempt and a conservative cost ceiling in one Redis transaction. One in-flight call is allowed across backend and worker. Missing approvals, exhausted or corrupted counters and uncertain outcomes fail closed. An unsupported-region 403 latches the ledger. Reconcile provider usage before clearing an uncertain reservation. Provider evidence includes the dispatched wire SHA-256, safe request IDs, status, timing, model and token counts. Authorization headers, raw bodies and login links stay out of logs.

## Setup

1. Confirm with the OpenAI project owner that the staging operator and NL runtime access are permitted by the services agreement and the supported country list. Use the approved project credential from the server secret store. Verify project identity, approved model IDs, model discovery and the required generation permissions. When the owner approves sharing the application project credential, account for the shared provider rate limits and coordinate spend through the existing staging ledger.
2. Build backend and frontend images on CI or another trusted builder. Set the exact candidate SHA as the frontend APP_VERSION. Build with the dedicated SITE_URL and enable CABINET_ENABLED, WORKSPACE_UI_ENABLED, WORKSPACE_IMAGES_UI_ENABLED and EMAIL_AUTH_UI_ENABLED. Review the image digests and load them on the host without building there.
3. Put the files from `deploy/w2-staging` in a dedicated directory. Set `STAGING_BACKEND_IMAGE`, `STAGING_FRONTEND_IMAGE`, `STAGING_POSTGRES_IMAGE`, `STAGING_REDIS_IMAGE`, `STAGING_MAIL_IMAGE` and `STAGING_EDGE_IMAGE` to reviewed digest references. Set `STAGING_HOST` to a hostname in the staging browser certificate. Provide `secrets/edge/tls.crt` and `tls.key`; enable trust only for the test client. Bind both published ports to host loopback. Forward them over the authorized SSH session for the browser and Mailpit and resolve the dedicated HTTPS hostname to loopback on the test client. The provider traffic originates directly from the NL containers.
4. Provision the staging DB password through `secrets/db-password` and the matching dedicated `DATABASE_URL` in `secrets/runtime.env`. Also set `OPENAI_API_KEY`, a fresh `WEB_CSRF_SECRET` and a distinct staging-only `BOT_BACKEND_TOKEN` required for backend startup. Set `WEB_EMAIL_SENDER`, the Mailpit-only `WEB_EMAIL_SMTP_USER` and `WEB_EMAIL_SMTP_PASSWORD`, the reviewed model settings, `WEB_WORKSPACE_STAGING_MODELS` and `WEB_WORKSPACE_STAGING_PAYLOAD_SHA256` as JSON arrays. Generate a TLS server certificate for `staging-mail` and place it, its key and separate Mailpit SMTP and UI authentication files in `secrets/mail`. Mount its CA as `secrets/smtp-ca.pem`. Restrict access to the staging directory and secret files. Mailpit stays on the internal data network. The staging edge forwards its authenticated UI on a dedicated host-loopback port reached over the SSH tunnel. Mailpit runs without relay and uses dedicated SMTP credentials.
5. Before generating, create the approved synthetic owner, project, brand and threads in the isolated Web API. Compute the corpus digests offline from the final submitted JSON excluding request key and revision, the server's full brand projection and the durable Workspace scope. Use the submitted fixture with the 'submission' category and the question string with the 'mentor_question' category in app.services.workspace_execution.synthetic_input_digest. Revision is part of the scope. Plan the source corpus for all revisions and continuations. A static fixture uses the optional WEB_WORKSPACE_STAGING_PAYLOAD_SHA256 and app.llm.staging_policy.payload_digest over its complete canonical provider envelope.
6. Reconcile earlier attempts and actual provider spend. Configure the owner-approved WEB_WORKSPACE_STAGING_TEXT_POST_LIMIT, WEB_WORKSPACE_STAGING_IMAGE_POST_LIMIT and WEB_WORKSPACE_STAGING_SPEND_LIMIT_MICROUSD and a reviewed JSON map WEB_WORKSPACE_STAGING_MAX_POST_MICROUSD. For every allowed model, the map must cover the maximum uncached bill per permitted envelope at current pricing, including input, output/reasoning and supported image size/quality. Reserve the full reviewed ceiling before each attempt and do not release money automatically. Set the project spend limit, enable provider-side enforcement where available and monitor costs in the project's Usage view. Provider accounting can lag, so reconcile it independently. Initialize 'text', 'image' and 'microusd' in the persistent 'brenvio:w2:provider-budget:v1' hash only when provisioning a new ledger. If upgrading an existing ledger, preserve its counters and latches and add only the operator-reconciled remaining money field. Never reset an allowance after restart or upon repeating a test.
7. For operational commands use `docker compose -p brenvio-w2-staging -f compose.yaml`. Validate configuration quietly, start with `up --no-build -d --wait`, and confirm backend readiness, container network separation, TLS and limits before accepting traffic. Run `python -m scripts.w2_staging_provider_preflight` inside the running `staging-backend` and then `staging-worker` with `exec -T`. It performs authenticated GET /v1/models from each runtime and logs only status, model allowlist, DNS record count, network namespace, cgroup limits and remaining call counts and reserved-budget balance. Stop after a failed preflight. There is no inference in preflight.

For Mentor on a saved strategy after adding approved inputs, `WEB_WORKSPACE_STAGING_PRIOR_MENTOR_CORPORA` may contain a JSON array of complete prior digest sets. A prior set must be a strict subset of the active set and exactly match the saved corpus proof. The current question, submitted input, owner, scope and brand must still pass admission. Omitting any former approval invalidates that corpus. Other paid paths still require the current corpus proof.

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
