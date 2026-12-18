# Telegram production runbook

Use with `copilot-production-checklist.md` and the hardening report. This document
does not authorize deployment. Keep one polling bot per Telegram token.

## Configuration and start

1. Record the previous image/code SHA, schema head and worker drain procedure.
2. Verify `DATABASE_URL`, `REDIS_URL`, `API_BASE_URL`, persistent
   `IMAGE_STORAGE_PATH`, `TELEGRAM_BOT_TOKEN`, `OPENAI_API_KEY` and shared independent
   `BOT_BACKEND_TOKEN` through the approved environment/secret injection. Do not
   paste values into logs or incident reports.
3. Run `docker compose config --quiet`. Start PostgreSQL/Redis and migrations,
   then backend/worker, then bot. This change adds no migrations.
4. Verify backend health/readiness and worker lanes before enabling Telegram ingress.
   Inspect bounded logs for error types, status codes and run IDs, not request bodies.

### Image model for existing deployments

For the official OpenAI endpoint, set `DEFAULT_IMAGE_MODEL=gpt-image-2.5-flare`
in the production Compose environment used by backend and worker. The repository
Compose file loads `.env` for both services. Check any deployment overrides as well,
since their explicit values take precedence over the application default. Remove
or clear a legacy `FALLBACK_IMAGE_MODEL=dall-e-3` override. The fallback is opt-in
for a configured alternate model after an explicit organization-verification
rejection. Recreate backend and worker through the release procedure to load the
updated environment, then check a live image request before accepting the change.
OpenAI lists the retirement dates and supported replacement models in its
[image generation API reference](https://developers.openai.com/api/reference/resources/images/methods/generate).

## Normal use and recovery

- New free text uses Copilot; `/copilot_runs` finds saved graph runs after restart.
  Status callbacks remain valid without Telegram FSM. `/copilot_status ID` opens a
  known graph run. A missing/foreign result returns a generic unavailable message.
- `/runs`, `/status ID`, `/result ID` recover fixed MVP artifacts. `/history`
  recovers standalone tasks. These reads do not repeat generation.
- `/new` clears local clarification. `/cancel` does not cancel an accepted backend
  workflow. During an active serialized request, both commands immediately explain
  that execution is still running; send `/new` after its response.
- Local URL confirmation and repeat-task buttons expire on restart. Suggested-action
  keyboards additionally expire after 15 minutes; capacity eviction or a replacement
  keyboard invalidates them. Reopen a fresh suggestion after expiry.
  Reopen history to request an intentional new repeat. Do not repeatedly start a
  synchronous task after an unknown HTTP outcome; check saved history first.
- Completed graph strategies offer **Объяснить решение**. This saves/opens eight
  sections from accepted strategy/evidence/lineage without provider calls. New
  followup questions invoke the backend model with Expert Core and bounded saved
  dialogue. Text stays bound to that case until `/new` or `/cancel`. After restart
  reopen the strategy and explanation; `/case_history` reads up to 50 saved turns.
- `/case_feedback worked | observations | metrics` records explicit user-reported
  results. Other statuses: applied, hypothesis_tested, did_not_work, corrected.
  For arithmetic supply one labelled cohort, for example: `Расход: 15000 ₽;
  Заявки: 30; Продажи: 3; Период: 1–7 октября`. Missing currency/period, ambiguous
  values and zero denominators require clarification. Feedback is explicitly
  user-reported and reused in subsequent same-case questions; it does not overwrite
  BrandProfile, change the original strategy or prove causality.

## Diagnosing failures

| Symptom | Check / action |
| --- | --- |
| bot fails startup | valid API URL and Telegram token shape, nonempty shared service token; fix injection, never print secrets |
| bot disconnected | Telegram reachability, polling conflict, bounded API errors; one poller per token |
| backend unavailable / timeout | readiness and DB connectivity; inspect `/copilot_runs`, `/runs`, `/history` before regeneration |
| analysis queued | worker lane enabled, drain/pause status, due jobs/leases; Redis wakeup loss alone must not lose PostgreSQL jobs |
| delivery pending/failed | claim lease, claim token, retry count/backoff, Telegram access; `/redeliver ID` requeues delivery for a fixed workflow or standalone image |
| image unavailable | ownership, persistent shared image volume, allowed backend `/images/*.png`, 10 MiB download cap; reopen saved result |
| mentor unavailable | source must have accepted VIRTUAL_CMO; check backend/DB and provider. Opening a saved explanation/history needs no provider. A new question may have unknown outcome; never clear its claim to force regeneration |
| malformed result | safe user error, run ID/status and deployment SHA for investigation; do not fabricate successful output |

Before sending a queued notice, the matching bot commits a single
`POST /internal/delivery/{delivery_id}/dispatch` with its active claim token.
Only an accepted response permits sending. The marker lives in the existing
PostgreSQL JSON payload. Pre-dispatch lease expiry remains recoverable.
An explicit Telegram rate limit can resume at the confirmed prefix.
Transport errors and 5xx at ACK permit one retry of the same receipt.
A lost response after commit can give a stale-token refusal. Check the stored
message ID and delivery status before drawing conclusions.

If dispatch may have begun, expiry records failed with the marker intact.
Automatic claim and /redeliver both exclude that item. Later parts stay blocked.
Even a crash just before a send can now leave an undelivered notice. Inspect
the stored result and reconcile with the recipient. Do not clear the marker,
requeue the job or regenerate. This fence covers queued delivery only.
Opening /result is a separate user action and may itself send a document.

Drain the old poller and settle all old sending claims before upgrading API
and bot together. Never run old writers or pollers against marked rows.
Wave 6 issues leases only via POST /internal/delivery/v2/claim. The removed
claim route returns 404 even with valid credentials. This cannot recall a
payload already held in memory. Confirm process exit, disable old restart
policies and fence old network access before starting one compatible poller.
A failed attempt with outcome_unknown retains its marker. Use /result to
read saved work. A lost ACK can leave a partial or missing notification.
Telegram delivery has no exactly-once guarantee.
A reader downgrade requires a write barrier, with worker and bot stopped.

The Telegram image wizard submits `POST /workflows/image` with a stable update
key. After its HTTP 202, the accepted image job is visible in `/runs` and `/status ID`.
The fixed worker stores the result and photo delivery rows together. `/result ID`
reads the saved PNGs, and `/redeliver ID` retries failed delivery rows. An expired
image-generation claim after a worker crash leaves an unknown provider outcome.
The worker records the uncertainty and sends a status message without submitting
the same image job again. The backend, worker and bot must be updated together.

Creative retains bounded retries until its image-generation reservation commits.
Once reserved, an expired lease or ambiguous outcome ends the step and leaves
the previously accepted analysis intact. The worker does not submit a second image
for that job. Drain older workers before rollout so unmarked Creative claims can
finish with the worker version that admitted them.

Fixed-workflow Responses calls also reserve their operation before the POST.
The worker can retry a confirmed HTTP 429 or a connection failure before send
when this job has no earlier potentially billable call. Loss of the response or
of a completed result commit ends the attempt without another submission.

## Graceful stop and restart

Stop ingress and allow/cancel owned bot handlers. The bot drains active update
tasks and delivery before closing its Telegram session. Workers own backend work;
use the existing durable drain controls before replacing them. Restart backend and
worker before bot, preserve PostgreSQL and image volumes, then reopen saved results.
Do not manually mark accepted runs failed because only Telegram stopped.

## Verification and rollback

In an explicitly disposable environment run compileall, pytest with both database
URLs and Redis test URL, `alembic upgrade head` and `alembic check`. CI must also
run container persistence, lane/shutdown and Copilot release checks. No real
provider calls or Telegram sends belong in this verification.

After an authorized deployment verify private-chat start, deterministic calculator,
source classification, graph status/history, explanation/reopen, legacy history and
image retrieval. A live provider request needs separate operator authorization.

Rollback: stop bot ingress, apply worker drain gate, stop app services, restore the
recorded code/images/config, retain schema and persistent volumes, restart backend /
workers / bot. Companion mentor artifacts use existing storage; old code ignores
their workflow type. Do not downgrade migrations or delete runs/artifacts. Capture
SHA, migration head, failing command, status and sanitized IDs when escalating.

Before reverting to a worker predating standalone images and these reservations,
stop Telegram ingress and let the current release settle the fixed queue before
pausing claims. Verify no queued or running `marketing.step` jobs remain. An old
worker cannot execute the new image step or honor the newer paid-call fences.
If the queue cannot settle, keep the worker claim gate paused throughout rollback until
the compatible worker returns. Preserve all queued jobs, results and deliveries.

## Synchronous result recovery and retention

The uncertainty response for a Copilot request supplies `/copilot_result KEY`.
Use it or repeat the identical payload/key to read a committed response within 30
days. The authenticated read API is GET `/copilot/executions/{request_key}`.
Graph history only lists graph runs; a synchronous module result is stored in its
execution receipt. Receipts expire opportunistically after 30 days. Never reuse an
expired key. Unknown running/ambiguous outcomes fail closed; do not reset claims
or tell users that an external call definitely failed. A new key is new work.

The Copilot receipt records the CONVERSATION delegation. Telegram `/chat/message`
stores the completed reply under the same keyed update in a separate chat receipt.
Replaying that exact chat request returns the committed reply. Legacy unkeyed
chat and the initial `/tasks/start` rely on their own history. A new request key
can generate and charge again.

## Explicit reply format

Choose execution depth from the requested deliverable. For example, a marketing goal
followed by a request for one action and three short points uses the conversational
path. A detailed strategy still uses the durable graph. Explicit answer-shape
instructions in the current turn take priority over older format preferences.

The constrained chat path generates the answer in the requested shape and checks
recognized sentence, word, list and table contracts before presentation. It skips
the generic rewrite and omits optional follow-up and suggestion messages. A response
that misses a checked constraint produces a clear failure without a second model call.
Case Mentor applies the same checks to new questions before saving an answer.

## Independent acceptance gates

Before release inspect `../reviews/pr129-final-acceptance.md` for all 309 original
requirement rows and the exact published candidate CI. Separate engineering
reliability, product-semantic contracts and live acceptance. With separate operator
authorization run the five linked VK/Telegram/audience/budget/measurement questions,
reopen the case after restart, then provide experiment metrics and inspect source
labels, unsupported numeric claims and conditional alternatives. Exercise actual
Telegram sends, media, ACK loss and shutdown in an isolated test deployment.
Fake-model JSON and green CI cannot replace these live quality gates.
