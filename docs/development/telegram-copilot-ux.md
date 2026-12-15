# Telegram Copilot UX (Task K)

The primary private-chat free-text route uses the production API merged in PR #64.
Telegram is an HTTP transport and presentation adapter, with no LLM intent router,
executor bindings, database/Redis access or graph execution. No migrations.

```text
message -> existing explicit command/task/image handlers, when applicable
        -> chat.chat_message -> copilot_flow.receive
           -> explicit URL-role UI / pending clarification
           -> CopilotClient POST /copilot/execute
              CONVERSATION       -> existing /chat/message HTTP integration
              DIRECT_RESULT      -> inputs + human formula + result + assumptions
              MODULE_RESULT      -> post or readable findings/sources/limitations
              NEEDS_INPUT        -> grouped clarification / website confirmation
              WORKFLOW_STARTED   -> acknowledgement + stateless status button
                                      |
                  existing backend Jobs / graph worker / PostgreSQL artifacts
                                      |
status button -> CopilotClient GET /copilot/runs/{run_id} -> result sections
```

## Boundary and routing

`bot/copilot_client.py` sends the existing bearer token and `X-Telegram-User-ID`.
Callbacks use the clicking actor, never the bot message's sender. The backend
remains the ownership authority; foreign and unknown runs have the same generic
«Результат не найден.» presentation. No caller-provided status URL is fetched:
GET paths are built from a validated run ID against the configured backend.

The client has a 10-second connection timeout, a read/write/pool timeout equal to `GRAPH_TIMEOUT_SECONDS`
and a total bound 10 seconds longer (300/310 with code defaults, 420/430 with the production release values). The bot process must therefore receive the same `GRAPH_TIMEOUT_SECONDS` as the backend. This accommodates the API's
execution budget. There are no hidden HTTP retries. It validates public responses
and keeps errors free of response bodies. Logs contain only actor, request key,
result kind, run ID and HTTP status, not message/context/site/token/provider data.

`bot/copilot_contracts.py` is the independent client-side mirror of the pinned
`copilot_api.v1` wire contract. Schema-parity tests cover request, execute response,
run response and error response. Importing the backend Copilot package would load
planning/Registry dependencies, so the bot deliberately does not share that
package's Python classes. An import guard checks both source and fresh-process
transitive imports.

`create_dispatcher()` retains menu, fixed workflow, standalone agent/image and
history handlers ahead of primary free text. Primary free text matches only an
empty FSM or Copilot pending state. Existing `/analyze`, `/brand`, `/context`,
`/runs`, `/status`, `/result`, `/redeliver`, task callbacks and explicit image flow
keep their original HTTP endpoints. Legacy action callbacks remain legacy actions.
New general text goes to Copilot first; when it returns `CONVERSATION/legacy_chat`,
the adapter calls the existing `_send_to_backend` once without a second answer.
Natural-language image behavior is available through that existing delegation;
the explicit image UI is unchanged. No new Copilot image generation is added.

## Request identity and FSM

The initial key is `tg:{actor_id}:{chat_id}:{message_id}`. Telegram message IDs are
stable within the chat, so redelivery derives the same key. No random key is
generated for transport retries. `NEEDS_INPUT` preserves this logical identity
while accumulating explicit context. A terminal synchronous response clears the
pending request; the next independent message derives its own key. `/new` or
«Начать новый запрос» clears the pending request and asks for a new message; that
message supplies the new deterministic key.

Aiogram's existing MemoryStorage is used with `SimpleEventIsolation` to serialize
messages and callbacks for each FSM key. Pending data contains:

- request key, original message and current public request payload;
- explicit scalar context, owned URL, competitor URLs, market URLs/excerpts;
- last grouped clarification requirements and next scalar field;
- unclassified/classified URLs, snapshot candidates and explicitly selected indices;
- presentation phase and callback token bound to a revision and local-dialog nonce.

Only indices into the saved API candidates are accepted by selection buttons;
statement IDs are never parsed from user text. Revision/nonce tokens invalidate old
URL/clarification/retry keyboards. A bounded ledger of the latest 64 message and
callback identities suppresses recent redeliveries, including duplicate scalar
answers and selection toggles. It is a convenience, not durable deduplication.
The backend actor/key/plan identity is the durable protection against duplicate
workflow creation; identical replay returns the same run and set of Jobs.

After `WORKFLOW_STARTED`, pending context is dropped. FSM retains only `run_id`,
`status_url` and `request_key`, without a local workflow status. Status buttons
encode the 32-byte run ID as canonical unpadded base64url (`cs:` + 43 characters),
fitting Telegram's 64-byte callback limit. Decoding restores the exact public
64-hex ID without a lookup table. `/copilot_status [run_id]` is also available.

## Clarification and sources

The API's alternatives are OR groups. Business scalar fields in the first group
are presented together with Russian wording, then collected in a guided sequence
under the same request key. No model chooses which field the answer belongs to.
Canonical target/product/geography aliases map to the public context fields.
Unknown or non-scalar requirements receive a grouped request for a revised message,
never internal canonical keys. In particular, API v1's calculator parses a full
message, so the bot gives a supported example such as
«Рассчитай лиды при бюджете 10000 и CPL 500». It preserves the original message in
FSM and sends the revised complete calculation text under the same logical key;
it does not invent numeric API fields or calculate in the bot.

Every newly supplied HTTP(S) URL, including text-link entities, receives an explicit
role choice before submission: «Мой сайт», «Конкурент», «Источник рынка», or
«Не использовать как источник». URL position never determines role. The UI permits
one owned URL, at most three competitors (with a visible counter), and at most three
market URLs; request DTO validation independently enforces list bounds. An initial
message may contain up to 20 links to classify, each at most 2048 characters.
Ignored links remain in the original text but are absent from source lists; the API
explicitly masks raw-message URL fallback. Backend safe-fetch validation remains
authoritative. For excerpts the pending payload preserves `market_sources`; v1 UI
collects market URLs rather than introducing a new excerpt editor.

At the application boundary, the presence of current-request `competitor_urls`,
`competitor_or_category_scope`, `market_source_urls` or `market_sources` entries
(including empty masks) disables both legacy raw-URL inference and raw-URL counting.
Thus an ignored or market-source URL cannot trigger `single_competitor_required`
when one competitor is explicitly scoped. Internal callers without these entries
retain the legacy multi-URL clarification. The original Telegram message and the
interpreter's literal-reference validation remain unchanged.

An owned URL is submitted only in `owned_site_url`. Eligible API candidates are
displayed in one compact «Нашёл сведения о вашем бизнесе:» bullet block with
«Всё актуально», «Исправить сведения» and «Отмена» buttons. Only «Всё актуально»
adds snapshot ID, exactly the displayed statement IDs, `confirmed=true`
and a bounded `tg-confirm:` SHA-256 reference derived from the callback identity.
The backend loads and validates the exact persisted PostgreSQL snapshot without
fetching or extracting again; it supplies authenticated
attester identity. Manual product facts remain an alternative.

On `409 confirmation_unavailable`, the old confirmation and displayed snapshot
are removed and the callback token is renewed. The user can enter product facts
manually or start a new request. Recovery does not automatically reacquire and
does not claim the website changed. A new request requires a new explicit confirmation.
Source acquisition failures use safe Russian messages, never extraction details.

## Results, retries and cancellation

All Copilot text uses the existing `send_text` with explicit `parse_mode=None`.
Model/user/source strings are literal plain text, so HTML and Markdown cannot
create entities or break the layout. Each logical section is sent separately;
the shared deterministic UTF-16 splitter bounds oversized sections at 3500 units,
preserving all text and whole Unicode characters. No LLM rewrite/summarization.

Posts include headline, body, CTA and limitations. Findings include translated
section labels, human confidence wording, sources and limitations. Strategy output
includes strategic diagnosis, growth constraint, priorities, trade-offs, resource
priorities, strategic bets, roadmap, risks and decision triggers. Experiments follow
as a separate block. Evidence coverage displays accepted/supplied competitors;
missing market research, unavailable competitors/economics and other limitations
are visible in a separate warning block. Known API boilerplate is deterministically
translated; other public result/limitation prose retains the API's original language.

QUEUED/RUNNING have short status messages and another status button. Completed
runs render saved results. COMPLETED_WITH_LIMITATIONS adds a distinct limitations
block. BLOCKED uses the API's public reason/action (translated when known). FAILED
shows only «Не удалось завершить запрос. Можно попробовать снова.»

Network errors, backend authentication/configuration errors, invalid client state
(422), conflicts (409), temporary unavailability (503), invalid execution results
(500 `execution_invalid`), malformed responses and
unexpected server failures have separate safe handling. «Повторить» reuses the
unchanged payload/key after network/503/server failure. Completed synchronous
Copilot responses replay a saved receipt for 30 days; provider ambiguity fails
closed. A new key is a new operation and can incur new provider work.
The uncertainty message supplies `/copilot_result KEY`: this authenticated read
restores the saved response after FSM restart without generation. A CONVERSATION
receipt contains only delegation and this recovery command never calls legacy chat.
`execution_invalid` is recognized only in a validated 500 error envelope with
explicit `schema_version`, `kind`, `owned_site` and `code` fields. It stops
the pending request and offers a new request or cancellation without «Повторить».
Malformed 500 envelopes and other error codes retain generic server handling.
`request_conflict` never silently changes the key or auto-retries with new context;
the user must start a new request. `/cancel` clears pre-run pending data. An already
started analysis cannot be cancelled through Telegram v1; no graph status is changed.

## Restart and delivery limits (Task L)

### Hardening and saved case mentorship

The outer operation guard responds to `/new` or `/cancel` during a pending HTTP
execution immediately, explaining that active execution cannot be canceled here.
It does not reset an in-flight FSM or allow a second same-user request to overwrite
it. Once execution responds, `/new` clears local pending input as before. Update
tasks and delivery are drained before the Telegram session closes.

A completed saved strategy offers «Объяснить решение». The `cm:` callback embeds
the same compact reversible run ID as `cs:`; the backend independently authorizes
the clicking actor. POST `/copilot/runs/{id}/mentor` creates or replays a persisted
eight-section explanation based only on accepted strategy/lineage/context. There
is no provider generation when opening the explanation. New followup questions
use the backend model with Expert Core, accepted case context, the latest 12 saved
turns and five user reports. Eight case sections are capped at 4000 characters
each; prior answers at 2000 characters each. Truncation is identified in the packet.
The source strategy is unchanged. `/case_history` reads up to 50 saved turns.
`/new` or `/cancel` leaves that mode; after restart reopen the strategy button
and continue its persisted dialogue. `/case_feedback` stores reported observations
separately from forecasts, with deterministic arithmetic only for valid labelled
inputs and a common period. Missing facts trigger clarification; reports never
prove causal effects or automatically update BrandProfile.

Automatic result delivery: when a graph run becomes terminal, the backend records
one durable notice in the same PostgreSQL transaction, and the existing delivery
poller (`bot/delivery.py`, the one that already serves the fixed workflow) sends the
result to the run owner without any button press, FSM state or open chat. Failed or
blocked runs are notified the same way. The poller reads the saved result through
the read-only run endpoint, so delivery never re-executes the graph or calls a
provider. «Проверить готовность», `/copilot_runs` and `/copilot_status` stay as
additional read-only ways to see the status or re-read a saved result; pressing the
button while automatic delivery is sending shows the result twice by design (two
explicit reads). Telegram outages are retried with back-off for at most 8 attempts;
progress is kept per message, so a retry continues after the messages Telegram
confirmed (an ambiguous send may repeat one message). Backend PostgreSQL is
authoritative and workers continue independently. Before this change graph results
were shown only when the user pressed the status button (owner report of
16.11.2026); older runs are not re-sent.

A bot restart loses unfinished clarification, candidate selections, source roles,
the recent event ledger and the convenience pointer for `/copilot_status` without
an ID. Old pre-run buttons tell the user to start again. Already delivered run
status buttons keep working after restart because they contain a reversible run
identity. If the process dies after backend acceptance but before Telegram receives
the acknowledgement, `/copilot_runs` fetches the authenticated user's latest graph
runs and reconstructs status buttons. Choosing a terminal run renders its accepted
backend artifacts again. Paging callbacks contain only a bounded offset; both list
and status use the clicking actor, without FSM lookup or bot-side result storage.
The delivery guarantee is **at-least-recoverable**, not exactly-once. Recent
Telegram-event deduplication and synchronous reply delivery are not exactly-once
guarantees. Completed synchronous Copilot responses replay within the receipt
window; legacy chat/task starts and new logical keys may still repeat external work.

Keeping the short pre-run interaction in MemoryStorage avoids a new persistence
model for transient unconfirmed observations. After restart, start the request
again. Old pre-run callbacks fail closed even if Telegram redelivers the original
message and recreates the same logical key: the new local-dialog nonce differs.
Plain new text after restart starts a fresh request, never resumes missing facts.
There is no silent confirmation or recovery of previously selected website claims.

## Verification and manual checks

`tests/test_telegram_copilot.py` covers HTTP contract parity/security/errors, real
dispatcher routing and concurrent duplicate updates, context/URL/confirmation
state, stale callbacks, retries, cancellation, rendering and import boundaries.
`tests/test_telegram_copilot_postgresql.py` uses fake Telegram/provider capabilities
with real authenticated HTTP routing, production Copilot composition, PostgreSQL
and graph workers. It checks DIRECT, POST, CONVERSATION, strategy/experiments,
optional competitor failure, owned-site reacquisition, duplicate Jobs and foreign
ownership. Release suites also simulate acceptance before crash/timeout, list
recovery and redelivery with the ledger lost. Container CI exercises the real
polling lifecycle with a fake Telegram transport; no Telegram network is used.

Manual checks on a configured private-chat bot:

1. Send the calculation example; inspect inputs, formula, result and assumptions.
2. Request a post, then an ordinary conversation; each uses its intended result path.
3. Start a strategy without product facts, answer the grouped prompts, and check status.
4. Supply own/competitor/market links, explicitly classify each; test the fourth competitor limit.
5. Select only a subset of site claims and confirm. Change the page and verify reconfirmation.
6. Check completed/limited/failed strategy states, separate experiments and research coverage.
7. Restart only the bot; an earlier run status button and `/copilot_runs` must work,
   including completed presentation. Unfinished clarification must be restarted.
8. Verify legacy `/analyze`, standalone task buttons, `/history` and image UI remain available.

## Ephemeral legacy action expiry

Suggested-action keyboards live for 15 minutes from creation, without sliding
expiry. They retain at most 1000 actors and 10 actions per actor, each at most
4000 characters. Creating a new keyboard invalidates that actor's older tokens;
capacity evicts the oldest keyboard. Expiry is enforced on creation and consumption.
Consumption removes a token before awaiting HTTP. Restart, eviction and expiry
require a fresh suggestion; identical later text never reactivates old callbacks.
This storage is process-local and the deployment remains one poller per bot token.

## Acceptance boundaries

Engineering reliability is verified with deterministic providers, real disposable
PostgreSQL/Redis and fake Telegram. Product-semantic tests verify the context
packet and response contract against distinct model fixtures; they cannot establish
live model quality. Real Telegram transport, model relevance, numerical honesty and
resistance to source injection require separately authorized operator acceptance.
The current evidence is in `../reviews/pr129-final-acceptance.md`.


### Explicit output constraints in 1.0.1

Ordinary chat carries an explicit Russian or English request and exact or
maximum word count into the provider schema and checks the rendered reply.
A failed check never dispatches another generation automatically.

Standalone Creator requests for two or three ads receive a separate headline,
body and CTA for each. The provider returns a bounded array. The decoder
validates each ad and folds it into the existing Post fields, using blank
lines between ads. Quoted CTAs and supported price and length requirements
are checked before the result is accepted. The format is excluded from
commercial evidence. When the owner asks for ready copy only, the accepted
receipt omits the standard capability notice. Specific limitations and
assumptions stay visible. Reopening uses the same presentation. Graph
limitations and failure states remain visible. These changes do not migrate existing receipts.

## Saved images (UAT-BUG-005)

Telegram receives the original stored creative as a PNG document on initial
delivery, in chat and through /result. This is the final composed asset at
the selected dimensions. Telegram photo compression previously changed it
into a JPEG. The bot checks the private actor-bound response, size, MIME
and PNG integrity before uploading the same bytes. Reopening uses GET only.
Older photo messages remain unchanged. Owners can use /result while the
original file is retained.
