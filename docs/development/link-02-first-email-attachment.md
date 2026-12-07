# LINK-02 · Add email to an existing Telegram account

A verified Telegram browser session created within the last ten minutes can start a mailbox proof. The email link is bound to that exact session, so completing it requires the same browser and its current CSRF token. The user confirms the address and chooses a password. The service attaches the credential to the existing Telegram owner and rotates to an email session on that same owner. A reused address follows the normal two-owner proof flow.

The protected operations under `/v2/auth/email/attachment` are `POST /start` with `email`, `POST /confirm` with `token`, `password` and `confirm: true`, and `POST /unlink` with the current `password`. Removing an attached email requires a fresh Telegram session and revokes the affected email sessions. Matching owner records, projects, brands and history remain in place. This flow requires the Web API, Telegram login, email auth, linking and `WEB_EMAIL_ATTACHMENT_ENABLED` gates.

Revision `20261130_0025` stores the purpose-bound session reference and the credential's attachment provenance. A database rollback refuses to discard live attachment state. There is no owner rekey or Telegram ID change.

For the reverse first attachment, the one-time assignment from NULL must be atomic with the verified trusted actor and leave an immutable Telegram ID thereafter. Concurrent Telegram onboarding must win or lose via the unique actor constraint without reassigning an existing principal. Persist the primary channel so detaching Telegram revokes its Web login and linked archive access while native bot records retain the original Telegram ID. Runtime paths that accept a Telegram session must enforce that provenance before selecting any Web organization.
