# AUTH & LINK acceptance

Use a disposable HTTPS environment with a separate database, Redis, image storage, bot, mailbox and provider project. Record the backend and frontend commit SHAs and the Alembic revision. Use synthetic personal projects for all generation. Keep `COPILOT_EXPERIMENTS_ENABLED=false`. Never start a local poller with the token of a bot already being polled elsewhere.

## Install staging secrets

1. Create a dedicated SMTP credential restricted to the staging sender. Verify the sender or its domain with the SMTP provider. Use the provider’s implicit-TLS endpoint, normally port 465. The adapter validates the server certificate and uses SMTP authentication.
2. In the staging backend’s private Compose directory, create `.env.smtp` with mode `0600` (Linux) or an ACL limited to the launching account (Windows). Enter `WEB_EMAIL_SMTP_HOST`, `WEB_EMAIL_SMTP_PORT`, `WEB_EMAIL_SMTP_USER`, `WEB_EMAIL_SMTP_PASSWORD` and `WEB_EMAIL_SENDER` as raw `NAME=value` lines without surrounding quotes. Launch the staging services with the files `-f docker-compose.yaml -f docker-compose.smtp.yaml`, in that order. The overlay loads SMTP credentials for the backend service only. Set `WEB_APP_ORIGIN` in the staging runtime `.env` to the exact public HTTPS staging origin, without a trailing slash, and set an independent `WEB_CSRF_SECRET`. Use the deployment secret store for unattended runs. Avoid shell arguments, terminal transcripts, `docker compose config` output and screenshots of messages or environment files.
3. Create a separate Telegram test bot in BotFather. Set `TELEGRAM_BOT_TOKEN` for the staging bot and a separate random `BOT_BACKEND_TOKEN` shared between that bot and backend. Set `API_BASE_URL` to the private backend URL. Open the test bot directly by its BotFather username. Use the code and link it issues with the staging frontend.
4. On staging, set `WEB_API_ENABLED`, `WEB_TELEGRAM_LOGIN_ENABLED`, `WEB_EMAIL_AUTH_ENABLED`, `WEB_ACCOUNT_LINKING_ENABLED`, `WEB_FIRST_TELEGRAM_ATTACHMENT_ENABLED`, `WEB_EMAIL_ATTACHMENT_ENABLED`, `WEB_TELEGRAM_BRAND_SELECTION_ENABLED` and `WEB_TELEGRAM_BRAND_GENERATION_ENABLED` to `true`. Build the staging frontend with `CABINET_ENABLED`, `EMAIL_AUTH_UI_ENABLED`, `ACCOUNT_LINK_UI_ENABLED` and `EMAIL_ATTACHMENT_UI_ENABLED` set to `true`. Verify health and migration head on the staging database. Check that incoming Web API requests use the HTTPS staging origin and that the edge forwards the documented paths.

## Real SMTP and browser

Record each case as pass or fail, with elapsed delivery time and the terminal HTTP status if available. Keep message bodies, token URLs, credentials, cookies and account identifiers out of evidence.

| Case | Steps and expected result |
| --- | --- |
| Registration | Register a fresh controlled address. Confirm the neutral accepted response and receipt of a verification message. Sign-in before verification is rejected. |
| Verification | Open the message in the registering browser. Confirm the session and one email identity. Reusing the token or opening it in a fresh browser fails. |
| Password recovery | Keep two sessions open. Request a reset and open the delivered message. Reset the password, verify both old sessions are revoked, the old password fails, the new password works and the reset link cannot be reused. |
| Email attachment | Sign into the cabinet via the staging Telegram bot, open account settings and add a fresh controlled address. Open the attachment message in that session and confirm. Sign into the same account by email. Repeat the link and confirm it fails. |

Use mailbox receipt as the delivery criterion. The neutral accepted response deliberately covers delivery failures and unknown addresses. A `web_email_delivery_failed` log event identifies a transport failure without SMTP replies or message fields. Check the provider’s private dashboard, sender authorization, port and certificate for diagnosis.

## Real Telegram transport

Use private chats and separate browser profiles. Exercise fake model responses through the existing injected adapters or HTTP mock transport in automated tests before using the live bot. Selected Web-brand traffic rejects custom provider endpoints. Keep the real provider project budget bounded and run one synthetic Copilot scenario end to end with the existing trusted endpoint.

| Case | Expected evidence |
| --- | --- |
| Telegram-first → Web | Request and confirm login via Telegram, enter the cabinet, then attach and confirm email. Both sign-in methods resolve to the original account. |
| Web-first → Telegram | Register and verify email, then start first Telegram attachment with a fresh test Telegram account. The same Web project remains accessible. Reusing the Telegram proof fails. |
| Two existing accounts | Give both test accounts existing data. Prove both owners, inspect the preview and confirm. Both original identities and owned projects persist. |
| Web archive | Seed saved Telegram history before link. Open the list, result and discussion in Web. Repeat the reads and verify provider call count stays fixed. Check a foreign result ID is rejected. |
| Web brand in Telegram | Create two ready Web brands and a deliberately different native Telegram profile. Preview and select in the bot. Change the project brand version and verify a stale confirmation fails. |
| Copilot | Run one synthetic Copilot request with the selected brand. Inspect accepted output and saved provenance. Verify the native Telegram profile is absent. Inspect the saved result again with no provider call. |
| Unlink and relink | After unlinking, verify a queued or unfinished branded job cannot generate a new stage and old Web access to the archive is revoked. Verify retained results from the Telegram owner’s history. Relink, choose the brand again, and start a new request. A new grant starts empty. |
| Telegram-only | Use an unlinked test account to run a normal Telegram request and check the native onboarding and profile flow. |

## Release sign-off

Run changes on the tips of the verified stacks. Verify the new pull request checks and rehearse the baseline-to-candidate migration on an isolated copy. Preserve the additive schema during an image rollback if branded results already exist. Keep frontend `DEPLOY_ENABLED=false` while the old push-triggered workflow is on `main`. Record the real SMTP and Telegram results separately from automated fixtures. Production migration, deployment and feature activation each require the owner’s release authorization.

Before enabling selected-brand generation, verify that the backend and both worker lanes run the same candidate. Before a rollback to workers that lack this provenance check, close generation ingress and follow [Worker Drain Control](worker-drain-control.md). With ingress closed, use compatible workers to finish or safely reject every pending and deferred branded job. Pause and verify the live drain before switching workers. If the branded backlog cannot be resolved, keep claims paused on the rollback target. Preserve completed artifacts and their provenance.
