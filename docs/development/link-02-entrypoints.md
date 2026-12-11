# LINK-02 · Protected account link entrypoints

This draft covers two existing, distinct owners with independent login methods. Enablement requires both `WEB_EMAIL_AUTH_ENABLED` and `WEB_ACCOUNT_LINKING_ENABLED`, with `WEB_API_ENABLED` and a valid canonical origin. All three Web gates apply before route execution. The draft does not authorize a new first Telegram attachment or expand access in existing project, history or generation routes.

| Operation | Body | Outcome |
| --- | --- | --- |
| GET /v2/account-links/status | — | `LinkState` with `linked`, for the email-authenticated browser. |
| POST /v2/account-links/start | `password` | Reauthenticates the browser and returns `LinkIssue` with a single-use `token` and `expires_at`. The user sends `/link <token>` in the private bot chat. |
| POST /v2/account-links/prove-email | `token`, `password` | Binds an existing email account and browser session to a Telegram-issued invite. 204. |
| POST /v2/account-links/preview | `token` | `LinkPreview` with the confirmed Telegram display name, bounded history and project counts with overflow flags, and whether a Telegram brand exists. No archive item titles or raw identity IDs. |
| POST /v2/account-links/confirm | `token`, `confirm: true` | Consumes the challenge and establishes the previously previewed pair. 204. |
| POST /v2/account-links/unlink | `password` | Requires fresh password proof, withdraws access to the other source and revokes both owner's Web sessions. 204 and browser cookie deletion. |

Web operations require the existing session. Writes require same-origin evidence and the session CSRF token. An invalid or foreign proof responds with the same `403 forbidden`. Existing incompatible links return `409 request_conflict` without source metadata. Rate limits cover the operation, source address and session principal, with `429 rate_limited` and `Retry-After`. Responses use `private, no-store`; the secret belongs in a request body or a URL fragment and should never enter logs or persistent browser storage.

The bot uses the authenticated internal boundary. `POST /internal/identity/account-link-issue` requires the bot credential and verified Telegram actor, and returns an exact Web URL ending in `/link#t=<token>`. `POST /internal/identity/account-link-prove` accepts `{token}` and records the same trusted actor. The first is used by `/link`; the second is used by `/link <token>`. The bot rejects non-private and forwarded messages. Neither endpoint performs the final confirmation.
