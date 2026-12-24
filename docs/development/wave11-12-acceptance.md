# Wave 11.12 · Authenticated runtime acceptance

**Passed on disposable infrastructure with a controlled HTTP transport. LIVE remains on hold.**

Run `python -m tests.wave1112_acceptance` in a clean checkout with no `.env`,
repository dependencies, local Docker and cached `postgres:15` and
`redis:7-alpine` images. This opt-in test creates two loopback-only containers,
migrates a new database to head, provisions a temporary journal and starts
three consecutive Python processes. It removes its own containers and temporary
directory on exit. Run on a trusted isolated host. No provider, SMTP, Telegram
or deployment credentials are required.

The three processes use FastAPI lifespan, ASGI HTTP clients, cookie sessions,
CSRF, scoped bot authentication, real email registration and linking services,
member grants, SQL spending reservations and the dynamic journal. The test
supplies ephemeral entropy for required startup secrets. It removes the
authorization header at HTTPX transport entry and rejects non-loopback socket
connections. It checks each request body against the dispatching journal row.
It also checks the child output for the generated secrets, a document and its
email marker before reporting counts. This check covers the selected markers
in this run only.

The isolated configuration uses `DEPLOYMENT_ENV=production`, the authenticated
dialogue gate, usage enforcement, documents, image generation, structured
Mentor and both Telegram bridges. Experiments, synthetic dialogue and live
staging are off. No staging input list or wire corpus is used. All 32 Responses
requests set `store=false`. Provider-side data handling still requires separate
review.

## Observations

| Process | Verified result | Cumulative mock POSTs | Workspace usage rows | SQL charged / held, simulated microUSD |
| --- | --- | ---: | ---: | ---: |
| First | Two owners with distinct brands, two fresh histories, replay without a new send | 6 | 6 | 150 / 0 |
| Resume | Fresh login, preceding user and assistant text recovered only for the owner, both Telegram directions, calculation, edit, strategy, Mentor, image queued | 31 | 27 | 775 / 0 |
| Reopen | Redis image wakeup discarded, new worker recovered the PostgreSQL job, PNG verified and read twice, saved results reopened | 33 | 29 | 3,800 / 0 |

* A keyed native Telegram message and its replay produced one exchange. Web
  attached that conversation after confirmation and continued using its prefix.
  Revocation made the prefix unavailable. A separate Web thread granted
  Telegram continuation, accepted a Telegram message and its replay, then
  continued on Web. After revocation Telegram received 404 and the next Web
  prompt omitted the delegated text. A foreign actor received 404. The editor
  handoff on the delegated route returned 403 before spending.
* The calculation returned 20 leads for a budget of 10,000 at 500 per lead.
  The editor sent one redacted selection with no chat history, received an
  insertable revision and left v1 unchanged until a separate versioned save.
  Both v1 and v2 reopened after process restart.
* The strategy returned 202 with polling, then a completed RUN after the
  graph worker executed Positioning and Virtual CMO. Mentor returned eight
  explanation sections and a grounded follow-up. Repeating the question key
  returned the saved answer. The image worker ran the brief, generation and
  local rendering path. The image endpoint returned private, no-store PNG
  bytes. Foreign reads of the dialogue, calculation, strategy, Mentor answer,
  document and image returned 404. Reopening these results caused zero POSTs.

## Reconciliation

The transport observed 9 intent, 9 answer, 8 QC, 1 facts, 1 summary, 1
Positioning, 1 Virtual CMO, 1 Mentor, 1 brief and 1 image request. The ordered
physical IDs matched all 33 confirmed journal rows and all 33 SQL reservations.
Workspace usage matched its 29 calls, 26 from Web and 3 from delegated Telegram.
The 4 native Telegram calls belong to the separate Telegram policy.

Each text response reported 20 input and 5 output tokens priced at 1 simulated
microUSD per token. The single image used a 3,000 microUSD fixture ceiling.
SQL therefore charged 32 × 25 + 3,000 = 3,800 simulated microUSD with no hold.
The independent journal retained the full approved stage ceilings totalling
32,003,000 simulated microUSD. These values have no billing or pricing authority.

The test covers the backend Web and bot HTTP contracts. Browser behavior, a
running Telegram client, provider quality, actual billing and latency remain
outside this evidence. The Redis check covers a lost wakeup, not a Redis data
restore.
