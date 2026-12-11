# W2-B02 · Web thread storage

The initial authenticated Workspace slice implements thread creation and thread/message reads. It uses the existing
Web session, CSRF check and organization membership rules. Workspace access requires `WEB_API_ENABLED` and
the default-off `WEB_WORKSPACE_ENABLED`. Browser requests identify the project or thread by UUID. The server
resolves the organization, role and author, and holds a shared membership lock while reading a message page
or creating a thread. Cross-tenant reads return the same 404 as nonexistent threads.

| Method | Path | Success |
| --- | --- | --- |
| GET | `/v2/projects/{project_id}/threads` | 200 `ThreadList`. Viewer or higher. `limit` and `cursor`. |
| POST | `/v2/projects/{project_id}/threads` | 201 `Thread`, 200 for replay. Editor or owner. Existing session and CSRF. |
| GET | `/v2/threads/{thread_id}` | 200 `Thread`. Viewer or higher. |
| GET | `/v2/threads/{thread_id}/messages` | 200 `ThreadMessagesPage`. Viewer or higher. `limit`, one optional sequence cursor. |

POST accepts an optional principal-scoped `Idempotency-Key` UUID. The same key and payload return the original
thread. A different project or payload with the same key returns 409. Rows are ordered by updated time descending
and then UUID ascending. Message history is ordered by sequence ascending. No cursor selects the latest page,
`before_seq` selects older messages, and `after_seq` returns the next newer messages. Both sequence cursors in one
request return 422. Responses are private and non-cacheable. Disable the gate to withdraw the routes without
changing persisted data.

Alembic revision `20261208_0029` adds a Web projection separate from Telegram conversation memory and from
core receipts. A composite foreign key binds each thread to its project and organization. PostgreSQL constrains
each sequence within a thread and each request revision in the author's namespace. A nullable title preserves the
distinction between an explicit title and one to derive from the first request. The schema reserves a removal
timestamp; this slice has no DELETE or retention job. Downgrade refuses to discard existing thread rows.

Submission, snapshot materialization, in-flight tracking and removal are later slices. The thread advertises
both capabilities as disabled; history currently projects stored user inputs only. No Workspace GET invokes a
provider. The frontend can reuse these read/create DTOs but requires the submission slice for cabinet activation.
The edge must forward only the implemented paths and approved methods, rewriting `/api/v2` to `/v2`.
