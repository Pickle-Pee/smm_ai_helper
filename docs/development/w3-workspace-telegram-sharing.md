# W3 · Read saved Web conversations in Telegram

With `WEB_SHARED_HISTORY_ENABLED` and the Web API, email, account linking and Workspace gates enabled, an owner using an email-authenticated browser can choose a conversation in an active personal project and make it visible to their verified Telegram account. Sharing binds one Workspace thread to the exact active link or attachment. Unlink removes the bot's ability to read the thread. After relinking the user explicitly shares the thread again. Team, archived, deleted and foreign threads are outside this capability.

The browser can discover whether the sharing control is enabled under `Me.features.telegram_thread_sharing`. The control uses the existing same-origin cookie and CSRF boundary. `GET /v2/threads/{thread_id}/telegram-share` returns the current `active` boolean. `PUT` enables access and returns the same resource. `DELETE` disables access and returns 204. An owner with no verified link receives `409 telegram_identity_required` on activation. Responses are private and non-cacheable. Public edge and frontend integration must be coordinated with the generated Web contract.

The private bot transport lists an eligible project's shared threads with `GET /internal/identity/linked-web-threads?project_id=…`. It reads history in chronological sequence with `GET /internal/identity/linked-web-threads/{thread_id}/messages`. The usual bot service authentication and actor binding apply. The private chat commands are `/webthreads <project>` and `/webthread <thread>`. The underlying saved Workspace rows are authoritative. Reads display persisted text and validated result excerpts, with no inference, recovery writes or artifact downloads.

Revision `20261209_0032` adds share preferences. Removing a preference or rolling back the revision withdraws the connection to Telegram. Workspace messages, saved results and both original accounts remain in their normal stores.


## Authorized continuation from Telegram

In addition to the read gate, set `WEB_SHARED_HISTORY_WRITES_ENABLED` to surface the ability to continue a shared personal Workspace thread. The email-authenticated owner grants write access separately through `GET`, `PUT` or `DELETE /v2/threads/{thread_id}/telegram-continuation`. GET and PUT return the current `active` boolean, and DELETE returns 204. PUT requires an existing read share under the current link. `Me.features.telegram_thread_continuation` advertises availability for the current browser session. Existing read preferences alone confer no write authority.

In the private bot, `/webreply <thread-id> <message>` submits through the trusted transport. `/webstatus <thread-id> <message-id>` checks the saved execution. The canonical Workspace message keeps the authenticated Telegram user's durable author ID. The project resource owner, Telegram actor, origin, grant version, membership and brand versions are recorded separately. Duplicate deliveries reuse one canonical request ID. The native Workspace claim, provider admission and workers handle execution. History selection consumes only data within the active grant, and Web turns using linked history retain that dependency for later stages. Revocation can stop a queued or in-flight result while preserving already saved history.

Revision `20261209_0036` adds write opt-in and trusted transport provenance. Existing read-only preferences gain no write permission automatically. Downgrade refuses to discard existing delegated delivery records.
