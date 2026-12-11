# W2-B03 · Web request and result API

All operations require the existing Web session. POST also requires same-origin evidence and CSRF.
`WEB_API_ENABLED` and `WEB_WORKSPACE_ENABLED` must both be set. Workspace stays default-off.
A request identifies its thread and idempotency key. The server resolves the author and current
editor/owner membership, checks the project and brand, and freezes the brand data before dispatch.
The existing authorization callbacks recheck the captured scope at provider stages and graph completion.

| Method | Backend route | Result |
| --- | --- | --- |
| POST | `/v2/threads/{thread_id}/messages` | `MessageResult`, 200 for a durable terminal state or 202 for running work |
| GET | `/v2/threads/{thread_id}/requests/{request_key}` | `MessageResult`, author only, current revision |
| GET | `/v2/messages/{message_id}` | `MessageResult`, project reader, accepts request or reply ID |
| GET | `/v2/messages/{message_id}/result` | Immutable `ResultSnapshot`, project reader, accepts request or reply ID |

The request key is `w-` plus a lowercase UUIDv7. PostgreSQL serializes the thread slot and the author
namespace. The Web adapter uses separate receipt identities per revision in the existing receipt table
and core execution service. The receipt and the durable charge-prevention marker commit together before
provider work. A lost receipt with a marker cannot authorize re-admission. A pre-claim request under seven
days may resume with the same body and key. Clarification keeps the request key and original message and
advances the revision. The original clarification snapshot is durable before accepting the next revision.
Per-author admission is bounded by `WEB_WORKSPACE_DAILY_LIMIT` over the preceding 24 hours.

The async graph path runs on the existing Redis wakeup and PostgreSQL due-scan worker. Synchronous DIRECT
and module work stay inside the HTTP application path, bounded by the existing core timeout. Free conversation
returns the existing `UNSUPPORTED` projection and does not delegate to Telegram chat. Provider uncertainty
stays fenced. GET reads PostgreSQL and can lazily materialize a snapshot; it never invokes a provider.
Saved snapshots remain readable when the execution receipt is absent. Alembic revision `20261208_0030`
adds admission metadata to messages and the result snapshot projection. Downgrade refuses to discard
persisted Workspace results or admitted inputs.

For frontend review, apply the existing W2 drafts before wiring the cabinet. Forward the four B02 operations
and the four above, with same-origin cookies, and rewrite the frontend `/api/v2` prefix to backend `/v2`.
Authorize forwarding by exact method/path. Keep the synchronous edge timeout above the core request timeout.
Use the server's `next_action` and `poll_after_ms` together with the existing bounded
`RequestCoordinator`, persist the key under the authenticated principal, and keep the production gate closed
during acceptance. Responses use the proposed Workspace DTOs in the frontend OpenAPI; no Telegram token or
actor reaches the browser.

Typical failures are 401 for a missing/expired session, 403 for role/CSRF/capability failures, tenant-safe
404 for unknown or inaccessible resources, 409 for conflicting keys/revisions, a busy thread, or unreadable
snapshot format, 410 for expired/ambiguous results, 422 for invalid input and 429 for the daily cap.
A temporary dependency failure returns 503; recovery is read-only. Pending and running are explicit states
and a polling timeout must not be used to manufacture a terminal state.
