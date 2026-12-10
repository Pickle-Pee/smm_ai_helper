# Data flow and processing inventory

This technical inventory applies to the audited candidate in the [threat model](THREAT_MODEL.md). Each retention policy and external recipient contract needs an owner and approval before qualification or separate legal review.

| Flow | Data, trust boundary and destination | Lifecycle evidence |
| --- | --- | --- |
| Email account | Browser sends mailbox/name, proofs and password over HTTPS. API keeps password hashes in PostgreSQL. Registration binds a browser secret and purpose. Durable mail worker decrypts an outbox payload only for SMTP delivery. | Proof and outbox expiry exist. [Cleanup entrypoint](../../app/web_auth_cleanup.py) has no verified deployed schedule. SMTP/provider retention and restoration invalidation are open. |
| Web session | Browser session cookie → API → hashed token, proof method and expiry in PostgreSQL; CSRF derived per session. | Idle and absolute leases, current logout and some credential-change revocation. Active-session management, duplicate-cookie policy and restore fence remain open. |
| Telegram identity and content | Telegram update → long-polling bot → legacy/internal API using service auth and actor context. User data is stored in the account/history tables. Delivery sends scoped results back to Telegram. | Private-chat gating on Web authentication/link handlers. Verify every sensitive response across group chat and live delivery revocation. Telegram retains messages according to its own policy. |
| Web Workspace | Same-origin UI → current session → membership/project checks → persisted thread, request, document and result state. Explicit grants let resolved linked identities see or continue selected personal threads. | Versioned documents and soft-deleted threads/docs; organization/person export, deletion and eventually erasing versions/snapshots require lifecycle policy. |
| AI processing and public sources | API/worker selects scoped brand, thread, document-derived or graph context → OpenAI-compatible provider. Public URL analyzer fetches bounded pages through the public-address transport. Provider and web responses enter validation/rendering. | Provider receipt fields are separate from prompt content. Provider retention, minimization, image-fetch trust and all context envelopes need independent verification. |
| Images and document exports | Worker/API writes media to configured image storage used by backend and worker. HTTP hands out authorized downloads. Backend renders document export in process. | Current source scopes download; audit symlink handling, render limits, snapshots, deletion, orphan cleanup and backup coupling. No general file-upload route in the inventory. |
| Telemetry and operations | Application/transport logs and provider telemetry → collector; CI artifacts, deployed environment and backups may hold confidential values. | Some exception redaction exists. Confirm effective logging, independent access control, log retention and restore/deletion fences. |
| Configuration/secrets | Env/secret files provide database, Redis, SMTP, bot, release operator, CSRF, mail encryption and provider credentials. Container/workers have different operational needs. | Verify key custody, minimum per-service grants, environment isolation and rotation. No secret values belong in this inventory. |

## PostgreSQL models

All 51 attached tables on the audited runtime metadata, grouped by function. Policies apply across each group and to copies in backups.

| Classification and owner | Tables | Current control and open lifecycle decision |
| --- | --- | --- |
| Restricted identity and credentials | `users`, `user_preferred_names`, `external_identities`, `email_credentials`, `email_auth_proofs`, `email_delivery_jobs`, `auth_tokens`, `browser_attempts`, `web_sessions` | Internal account/auth services. Hashes for passwords and proofs, encrypted outbox payload, expiry where applicable. Decide backup fences, deletion and operational retention. |
| Restricted account-link metadata | `account_links`, `active_account_links`, `account_link_challenges`, `first_telegram_attachments`, `linked_telegram_brand_selections`, `principal_telegram_brand_selections` | Owner and explicitly linked access. Exercise concurrent state changes and purge expired or detached state. |
| Confidential legacy Telegram content | `brand_profiles`, `conversations`, `messages`, `tasks`, `task_sessions`, `project_sessions`, `active_project_bindings`, `project_discussion_turns` | Actor-scoped services; account export/erasure and stale session retention are open. |
| Confidential orchestration and delivery | `marketing_runs`, `marketing_artifacts`, `orchestration_plans`, `owned_product_snapshots`, `copilot_interpretations`, `positioning_verifications`, `jobs`, `job_executions`, `worker_admission`, `worker_attempts`, `workflow_deliveries` | Owner-bound runtime, operator controls and lease fencing. Determine erasure, provider privacy, and recovery of pending or ambiguous work. |
| Mixed confidential public-source cache | `url_cache` | Backend fetch pipeline. Inspect per-user context derivation and expiry; URLs and cached content can contain confidential material. |
| Confidential tenant content and grants | `organizations`, `memberships`, `projects`, `project_brands`, `workspace_threads`, `workspace_messages`, `workspace_result_snapshots`, `workspace_telegram_shares`, `workspace_telegram_deliveries`, `workspace_telegram_origins`, `project_documents`, `project_document_revisions` | Membership roles, personal grants, scoped parent lookups and versioning. Define archive restrictions, export and retention across all copies. |
| Restricted commercial metadata | `organization_entitlements`, `workspace_provider_usage`, `organization_subscriptions`, `organization_member_beta_grants` | Owner usage view and worker/provider accounting. Financial retention, spend fences and anonymized audit retention require qualification. |

## Runtime and queue inventory

| Entry point | Work | Authoritative state |
| --- | --- | --- |
| [API startup and release barrier](../../app/main.py) | HTTP admission, readiness, inline legacy tasks, provider calls, login and API lifecycle | PostgreSQL, per-instance barrier state file and process-local state. |
| [Backend worker](../../app/worker.py) | Fixed marketing workflows, graph execution and encrypted email delivery lanes; PostgreSQL due scans cover missing Redis wakeups | Database-backed jobs, leases, worker drain state, delivery state and outbox. |
| [Telegram poller](../../bot/main.py), [delivery loop](../../bot/delivery.py) | Update routing, process-local FSM, send/ack marketing and explicitly shared results | Telegram API, in-process dispatcher state and PostgreSQL delivery claims. |
| [Redis wakeups](../../app/workflows/queue.py) and [staging ledger](../../app/llm/staging_policy.py) | Wakeup queues, email/login rate counters, staging provider admission | Counters are Redis state; wakeups are hints; staged provider safety depends on trusted Redis operation. Test persistence/restart and network ACL independently. |
| [Auth maintenance](../../app/web_auth_cleanup.py) | Expiry cleanup for sessions, login/proof records and link challenges | PostgreSQL; scheduling evidence needed. |
| [Migrations](../../migrations/env.py) | Schema upgrades and migration checks | PostgreSQL; verify service identities and restore discipline. |

## Telegram dispatcher inventory

`create_dispatcher()` registers 63 handlers for message and callback events, counting repeated filters on the same handler. Registration is in the bot process. The API separately derives actor/project authorization from the corresponding trusted backend boundary. Private-chat restrictions and delivery destinations still require end-to-end verification.

| Source | Event | Registered handlers |
| --- | --- | --- |
| [bot.handlers.web_login](../../bot/handlers/web_login.py) | `message` | `send_link`, `confirm` |
| [bot.handlers.account_link](../../bot/handlers/account_link.py) | `message` | `link_account` |
| [bot.handlers.web_brand_choice](../../bot/handlers/web_brand_choice.py) | `message` | `web_brands`, `web_brand` |
| [bot.handlers.web_shared_history](../../bot/handlers/web_shared_history.py) | `message` | `web_threads`, `web_thread`, `web_reply`, `web_status`, `web_source` |
| [bot.project_navigation](../../bot/project_navigation.py) | `message` | `edit_preferred_name`, `start` (2 filters), `navigate` (2 filters), `form_input`, `onboarding_input`, `active_message` |
| [bot.project_navigation](../../bot/project_navigation.py) | `callback_query` | `navigation_callback`, `retry_onboarding_answer` |
| [bot.handlers.copilot](../../bot/handlers/copilot.py) | `message` | `saved_result`, `recent_runs`, `new_or_cancel`, `run_status` |
| [bot.handlers.copilot](../../bot/handlers/copilot.py) | `callback_query` | `earlier_runs`, `check_status`, `continue_request` |
| [bot.handlers.mentor](../../bot/handlers/mentor.py) | `message` | `feedback`, `history`, `question` |
| [bot.handlers.mentor](../../bot/handlers/mentor.py) | `callback_query` | `explain` |
| [bot.handlers.workflow](../../bot/handlers/workflow.py) | `message` | `analyze`, `brand`, `context`, `runs`, `saved_run` |
| [bot.handlers.workflow](../../bot/handlers/workflow.py) | `callback_query` | `continue_workflow` |
| [bot.handlers.agent_flow](../../bot/handlers/agent_flow.py) | `message` | `image_platform`, `image_use_case`, `image_message`, `image_variants`, `image_overlay`, `get_task_description`, `ask_details`, `unsupported_flow_input` (7 filters) |
| [bot.handlers.agent_flow](../../bot/handlers/agent_flow.py) | `callback_query` | `choose_agent`, `choose_image`, `on_strategy_full`, `on_content_more`, `on_analytics_more`, `on_promo_more`, `on_trends_more` |
| [bot.handlers.history](../../bot/handlers/history.py) | `message` | `cmd_history` |
| [bot.handlers.history](../../bot/handlers/history.py) | `callback_query` | `on_task_show`, `on_task_repeat` |
| [bot.handlers.chat](../../bot/handlers/chat.py) | `message` | `chat_message` |
| [bot.handlers.chat](../../bot/handlers/chat.py) | `callback_query` | `on_action` |
