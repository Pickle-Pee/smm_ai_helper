# Wave 11.12 · Waiting for provider capacity

## Reproduction and measurements

An offline HTTPX transport delayed the first customer's response by 15 s on
the Wave 11.11 baseline. A second customer reached the same independent
journal while the first was dispatching. After 10.016 s the waiter raised
the generic dispatch-pause exception. Only one POST reached the adapter.
The 10 s journal deadline caused this failure. The first call kept the
campaign's only dispatch slot until settlement.

The table gives measured **wall seconds to drain the whole burst** after
the change. Four isolated processes ran the owner counts in parallel. Each
case used an empty temporary authority, the real text transport and journal,
one operation per owner and no authorization header. The first response
was delayed in real time. The remaining owners entered during its POST
and received immediate responses once dispatched.

| First response, s | 2 owners | 5 owners | 10 owners | 20 owners |
|---:|---:|---:|---:|---:|
| 1 | 1.391 | 1.953 | 2.594 | 2.609 |
| 5 | 5.531 | 6.047 | 6.750 | 6.328 |
| 10 | 10.094 | 10.829 | 11.000 | 11.422 |
| 15 | 15.203 | 15.844 | 15.968 | 16.172 |
| 30 | 30.062 | 30.781 | 30.984 | 31.422 |
| 60 | 60.437 | 60.672 | 61.141 | 60.984 |
| 120 | 120.234 | 120.516 | 120.891 | 121.515 |

All 28 cases passed. The 259 unique operations across the isolated series
produced 259 mock POSTs, 259 confirmed journal records, zero duplicates,
zero denials, zero unresolved calls and a peak of one active POST per series.
The retained fixture ceiling was 259 × 20 = 5,180 microUSD. Actual provider
traffic and charges were zero. There was no SQL guard in this timing matrix.
The SQL and Web checks below run separately. These measurements cover a
single slow first request on a local disk. They establish no production
SLA, throughput, fairness or guarantee when every response is slow.

Run the opt-in matrix with `python -m pytest -q -s tests/provider_wait_matrix.py`.
Each cell is also selectable by pytest ID such as `test_wait[2-15]`.
The matrix uses real sleeps and is separate from the fast regression suite.

## Web recovery contract

1. A Web message commits its request key, revision and frozen scope before
   any core claim. If a dynamic campaign has a reserved or dispatching call,
   the browser receives HTTP 202 with `Retry-After: 2`, `state=pending`,
   `user_message.state_reason=provider_busy` and `next_action=resubmit_same_key`.
   No SQL spend reservation, provider usage attempt or model call is made
   for that waiting message. The normal submission quota still applies.
2. Wait at least two seconds before reading the message or request by key.
   Read-only GET returns 200. Only the author sees the advisory busy reason
   on this status lookup. The reason clears once the slot appears available.
   A concurrent change can occur between the response and any subsequent
   POST. While the message remains pending, recover with the author's explicit
   same-key action and identical payload. Never generate a replacement key.
   The server rechecks the claim, payload, visibility, role, project, brand
   and admission. Replaying a committed claim cannot start another execution.
3. To stop before admission, the Web author with current edit access posts
   `/v2/messages/{message_id}/cancel` without a body under the usual session,
   origin and CSRF checks. A successful response is HTTP 200 with
   `expired/never_admitted`. The tombstone remains. A foreign ID returns
   404. A claimed, completed, expired, delegated or image request cannot be
   cancelled this way and returns 409. Closing a tab never cancels a call.
4. Pending recovery survives API restart and lasts for the existing seven
   days. Only the original author can resubmit. Redis carries no request
   payload. GET never drives generation. A submitted claim reports `running`
   and `poll` while active. Never steal an overdue claim. Interrupted or
   stalled reservations require offline investigation under the recovery plan.
   Record loss or elapsed recovery windows return `expired` with no automatic
   new-request recommendation.

The synchronous Copilot claim can represent a direct calculation, dialogue,
clarification or transition into a graph. The existing worker queues require
an already planned graph node or fixed workflow step. Enqueuing the unclassified
payload there would bypass the Web claim and clarification contracts. The
existing PostgreSQL pending record provides client-driven recovery. There is
no background auto-resubmission. Graph and image jobs keep their existing
PostgreSQL leases, status projections, claim fencing and Redis wakeups.

## After a claim

For dynamic operations racing past the advisory probe, Telegram and workers,
the transaction retries only an uncommitted reservation blocked by a different
operation. Waiting backs off from 50 ms to 500 ms, rechecking admission and
the expected identity. The wait budget is 150 s subject to caller deadlines
plus storage and check latency. The default graph and fixed workflow execution
timeouts remain 300 s and 240 s. A reservation in another process can be
orphaned. A busy observation says only that the slot is occupied. No timeout,
cancellation or stale lease releases it. Lost responses and explicit unknowns
keep the global spending fence. The prior static and staging policies retain
their fail-closed behavior.

The Web execution receipt stores only the bounded provider reason on failure.
Legacy readers still see a fenced ambiguous receipt. New direct-request readers
project these outcomes. A reason concerns the failed step, and can follow a
paid intent or other completed stage.

| State | User message reason | Handling |
|---|---|---|
| pending | provider_busy | Wait, check by key, then explicitly reuse the same payload |
| failed | provider_busy | The post-claim wait elapsed. This key is fenced |
| failed | provider_budget_exhausted | A journal or SQL limit prevented reservation |
| failed | provider_paused | Dispatch or policy denied the operation |
| failed | provider_refused | Explicit rate-limit refusal with no generation evidence |
| ambiguous | provider_spend_unknown | Hold and reconcile, including response loss |
| ambiguous | provider_journal_unavailable | Keep egress closed and verify the independent record |
| failed | null | Includes local output rejection. No fabricated assistant reply |
| ambiguous | null | Legacy or unclassified failure. Investigate before spending |

A refusal is not a refund. `next_action=none` for provider failures and
ambiguity. The existing `start_new_request` suggestion is limited to explicit
local rejection or a never-admitted request. Follow the published next action.

`tests/test_provider_wait.py` exercises SQL settlement on disposable PostgreSQL
for a cancellation, revoked admission, elapsed wait, unknown response and
successful drain. It checks that an unsent waiter releases only its own SQL
hold, the original owner retains its ceiling, and an unknown prevents the next
POST. `tests/test_web_workspace_requests_postgresql.py` exercises authenticated
status, authorization, duplicate submission, application recomposition, manual
resume, cancellation, pause, quota and uncertain outcomes with disposable
PostgreSQL and Redis. No application schema or journal format change is needed.
