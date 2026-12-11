# Web session management

The Web API lists and revokes sessions belonging to the authenticated principal's account. A link between accounts grants scoped access to selected data. Each account continues to own and manage its own sessions.

| Method and path | Outcome |
| --- | --- |
| `GET /v2/auth/sessions` | `200` with `schema_version`, `items` and `next_before_id`. Each item carries the public session ID, proof method, issue and expiry times, and whether it is the requesting session. |
| `DELETE /v2/auth/sessions/{session_id}` | `204` for revoking one of the caller's active sessions. An unavailable session, including another account's session, returns `404 not_found`. |
| `POST /v2/auth/sessions/revoke-others` | `204` with the requesting session preserved. |
| `POST /v2/auth/sessions/revoke-all` | `204` with all the caller's active sessions revoked. |

Public session IDs and cursors are decimal strings in response payloads. List by descending ID, with `limit` from 1 to 50 (default 20). Pass a returned `next_before_id` as `before_id`. The current session cookie is cleared when revoking the current session by ID or revoking all sessions.

All operations require a live session. Mutations also require the same-origin browser boundary and a session-bound CSRF token. A subsequent authorization rejects a revoked session, and requests concurrently started before revocation can finish under their existing authorization. Concurrent session administration for the same owner is serialized and rechecks the caller before updating rows. Session credentials and hashes stay server-side.

The routes are available in backend FastAPI OpenAPI. The production-facing Web edge must explicitly route them before a browser client exposes the feature.
