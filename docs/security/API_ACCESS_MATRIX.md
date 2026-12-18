# API access matrix

Baseline `b07107129c68287277b87b5e3cc42ca21c3677f1`. The table inventories 128 registered method/path rows (68 Web, 15 internal, four framework metadata paths, two health probes and 39 legacy rows). The release-barrier middleware adds one conditional route. For split methods on the same path, each method has its own row.

The public staging edge projects backend `/v2/…` as `/api/v2/…`. [The checked-in staging Caddyfile](../../deploy/w2-staging/Caddyfile) denies internal paths and serves the frontend for other paths. Production edge configuration and direct service reachability require separate evidence. In the table, “viewer or higher” includes editor and owner. Every unsafe `/v2` method passes the browser origin/Fetch Metadata guard. Authenticated browser mutations also require session-bound CSRF. Feature flags apply in middleware and services. The stated scope is the contract/control path read at this commit. Negative and concurrent coverage is partial.

| Method | Backend path | Entry point | Principal and scope |
| --- | --- | --- | --- |
| GET / HEAD | `/openapi.json` | FastAPI | Framework metadata |
| GET / HEAD | `/docs` | FastAPI | Framework metadata |
| GET / HEAD | `/docs/oauth2-redirect` | FastAPI | Framework metadata |
| GET / HEAD | `/redoc` | FastAPI | Framework metadata |
| POST | `/internal/identity/web-login-link` | [internal_web_login](../../app/routers/internal_web_login.py) | Bot bearer + actor; issue / confirm proof for actor |
| POST | `/internal/identity/web-login-confirm` | [internal_web_login](../../app/routers/internal_web_login.py) | Bot bearer + actor; issue / confirm proof for actor |
| POST | `/v2/auth/telegram/challenge` | [web_sessions](../../app/routers/web_sessions.py) | Live login proof |
| POST | `/v2/auth/telegram/exchange` | [web_sessions](../../app/routers/web_sessions.py) | Live login proof + confirmed browser |
| GET | `/v2/auth/csrf` | [web_sessions](../../app/routers/web_sessions.py) | Current session only |
| GET | `/v2/me` | [web_sessions](../../app/routers/web_sessions.py) | Current session only |
| POST | `/v2/auth/logout` | [web_sessions](../../app/routers/web_sessions.py) | Optional current session; CSRF for active session |
| POST | `/v2/auth/email/resend-verification` | [web_email](../../app/routers/web_email.py) | Anonymous initiation; rate limit |
| POST | `/v2/auth/email/register` | [web_email](../../app/routers/web_email.py) | Anonymous initiation; rate limit |
| POST | `/v2/auth/email/verify` | [web_email](../../app/routers/web_email.py) | Registration proof + initiating browser; rate limit |
| POST | `/v2/auth/email/login` | [web_email](../../app/routers/web_email.py) | Mailbox credential; rate limit |
| POST | `/v2/auth/email/forgot-password` | [web_email](../../app/routers/web_email.py) | Anonymous initiation; rate limit |
| POST | `/v2/auth/email/reset-password` | [web_email](../../app/routers/web_email.py) | Reset proof + credential version; rate limit |
| POST | `/v2/auth/email/change-password` | [web_email](../../app/routers/web_email.py) | Current principal + session CSRF; fresh proof or credential as applicable |
| POST | `/v2/auth/email/attachment/start` | [web_email](../../app/routers/web_email.py) | Current principal + session CSRF; fresh proof or credential as applicable |
| POST | `/v2/auth/email/attachment/confirm` | [web_email](../../app/routers/web_email.py) | Current principal + session CSRF; fresh proof or credential as applicable |
| POST | `/v2/auth/email/attachment/unlink` | [web_email](../../app/routers/web_email.py) | Current principal + session CSRF; fresh proof or credential as applicable |
| GET | `/v2/account-links/status` | [account_links](../../app/routers/account_links.py) | Current principal and its link; writes require CSRF and operation-specific proof |
| POST | `/v2/account-links/start` | [account_links](../../app/routers/account_links.py) | Current principal and its link; writes require CSRF and operation-specific proof |
| POST | `/v2/account-links/prove-email` | [account_links](../../app/routers/account_links.py) | Current principal and its link; writes require CSRF and operation-specific proof |
| POST | `/v2/account-links/preview` | [account_links](../../app/routers/account_links.py) | Current principal and its link; writes require CSRF and operation-specific proof |
| POST | `/v2/account-links/confirm` | [account_links](../../app/routers/account_links.py) | Current principal and its link; writes require CSRF and operation-specific proof |
| POST | `/v2/account-links/unlink` | [account_links](../../app/routers/account_links.py) | Current principal and its link; writes require CSRF and operation-specific proof |
| POST | `/internal/identity/account-link-issue` | [account_links](../../app/routers/account_links.py) | Bot bearer + actor; actor’s challenge or authorized brand selection |
| POST | `/internal/identity/account-link-prove` | [account_links](../../app/routers/account_links.py) | Bot bearer + actor; actor’s challenge or authorized brand selection |
| GET | `/internal/identity/linked-web-brands` | [account_links](../../app/routers/account_links.py) | Bot bearer + actor; actor’s challenge or authorized brand selection |
| GET | `/internal/identity/linked-web-brands/{project_id}` | [account_links](../../app/routers/account_links.py) | Bot bearer + actor; actor’s challenge or authorized brand selection |
| PUT | `/internal/identity/linked-web-brand-selection` | [account_links](../../app/routers/account_links.py) | Bot bearer + actor; actor’s challenge or authorized brand selection |
| DELETE | `/internal/identity/linked-web-brand-selection` | [account_links](../../app/routers/account_links.py) | Bot bearer + actor; actor’s challenge or authorized brand selection |
| GET | `/v2/orgs` | [web_projects](../../app/routers/web_projects.py) | Current principal’s active memberships |
| GET | `/v2/orgs/{org_id}/projects` | [web_projects](../../app/routers/web_projects.py) | Active organization viewer or higher |
| POST | `/v2/orgs/{org_id}/projects` | [web_projects](../../app/routers/web_projects.py) | Active organization editor or owner |
| GET | `/v2/projects/{project_id}` | [web_projects](../../app/routers/web_projects.py) | Active organization viewer or higher |
| PATCH | `/v2/projects/{project_id}` | [web_projects](../../app/routers/web_projects.py) | Active organization editor or owner |
| GET | `/v2/projects/{project_id}/brand` | [web_projects](../../app/routers/web_projects.py) | Active organization viewer or higher |
| PATCH | `/v2/projects/{project_id}/brand` | [web_projects](../../app/routers/web_projects.py) | Active organization editor or owner |
| POST | `/v2/projects/{project_id}/brand/import-telegram` | [web_projects](../../app/routers/web_projects.py) | Personal organization owner + authorized Telegram brand source |
| GET | `/v2/projects/{project_id}/documents` | [web_documents](../../app/routers/web_documents.py) | Project viewer or higher; active document and matching version where applicable |
| POST | `/v2/projects/{project_id}/documents` | [web_documents](../../app/routers/web_documents.py) | Project editor or owner, active project; active document and matching version where applicable |
| GET | `/v2/documents/{document_id}` | [web_documents](../../app/routers/web_documents.py) | Project viewer or higher; active document and matching version where applicable |
| PUT | `/v2/documents/{document_id}` | [web_documents](../../app/routers/web_documents.py) | Project editor or owner, active project; active document and matching version where applicable |
| DELETE | `/v2/documents/{document_id}` | [web_documents](../../app/routers/web_documents.py) | Project editor or owner, active project; active document and matching version where applicable |
| GET | `/v2/documents/{document_id}/versions` | [web_documents](../../app/routers/web_documents.py) | Project viewer or higher; active document and matching version where applicable |
| GET | `/v2/documents/{document_id}/versions/{version}` | [web_documents](../../app/routers/web_documents.py) | Project viewer or higher; active document and matching version where applicable |
| POST | `/v2/documents/{document_id}/versions/{version}/restore` | [web_documents](../../app/routers/web_documents.py) | Project editor or owner, active project; active document and matching version where applicable |
| GET | `/v2/documents/{document_id}/export` | [web_documents](../../app/routers/web_documents.py) | Project viewer or higher; active document and matching version where applicable |
| GET | `/v2/orgs/{org_id}/usage` | [web_usage](../../app/routers/web_usage.py) | Active organization owner with usage route enabled |
| GET | `/v2/projects/{project_id}/threads` | [web_workspace](../../app/routers/web_workspace.py) | Viewer or higher; project/thread scope and live resource |
| POST | `/v2/projects/{project_id}/threads` | [web_workspace](../../app/routers/web_workspace.py) | Editor or owner; project/thread scope and live resource |
| GET | `/v2/threads/{thread_id}` | [web_workspace](../../app/routers/web_workspace.py) | Viewer or higher; project/thread scope and live resource |
| PATCH | `/v2/threads/{thread_id}` | [web_workspace](../../app/routers/web_workspace.py) | Editor or owner; project/thread scope and live resource |
| DELETE | `/v2/threads/{thread_id}` | [web_workspace](../../app/routers/web_workspace.py) | Editor or owner; project/thread scope and live resource |
| GET | `/v2/threads/{thread_id}/messages` | [web_workspace](../../app/routers/web_workspace.py) | Viewer or higher; project/thread scope and live resource |
| POST | `/v2/threads/{thread_id}/messages` | [web_workspace](../../app/routers/web_workspace.py) | Editor or owner; project/thread scope and live resource |
| GET | `/v2/threads/{thread_id}/requests/{request_key}` | [web_workspace](../../app/routers/web_workspace.py) | Viewer or higher; project/thread scope and live resource |
| GET | `/v2/messages/{message_id}` | [web_workspace](../../app/routers/web_workspace.py) | Viewer or higher; project/thread scope and live resource |
| GET | `/v2/messages/{message_id}/result` | [web_workspace](../../app/routers/web_workspace.py) | Viewer or higher; project/thread scope and live resource |
| GET | `/v2/messages/{message_id}/artifacts/{artifact_id}` | [web_workspace](../../app/routers/web_workspace.py) | Viewer or higher; scoped message and its artifact |
| GET | `/v2/messages/{message_id}/mentor` | [web_workspace](../../app/routers/web_workspace.py) | Viewer or higher; scoped message and saved run |
| POST | `/v2/messages/{message_id}/mentor` | [web_workspace](../../app/routers/web_workspace.py) | Editor or owner; scoped message and saved run |
| GET | `/v2/messages/{message_id}/mentor/questions` | [web_workspace](../../app/routers/web_workspace.py) | Viewer or higher; scoped message and saved run |
| POST | `/v2/messages/{message_id}/mentor/questions` | [web_workspace](../../app/routers/web_workspace.py) | Editor or owner; scoped message and saved run |
| GET | `/v2/projects/{project_id}/telegram-origin` | [web_workspace](../../app/routers/web_workspace.py) | Personal workspace scope + authorized Telegram conversation |
| POST | `/v2/projects/{project_id}/telegram-origin` | [web_workspace](../../app/routers/web_workspace.py) | Personal workspace scope + authorized Telegram conversation |
| GET | `/v2/threads/{thread_id}/telegram-share` | [web_shared_history](../../app/routers/web_shared_history.py) | Personal scope; explicit consent for reads and a separate grant for writes |
| PUT | `/v2/threads/{thread_id}/telegram-share` | [web_shared_history](../../app/routers/web_shared_history.py) | Personal scope; explicit consent for reads and a separate grant for writes |
| DELETE | `/v2/threads/{thread_id}/telegram-share` | [web_shared_history](../../app/routers/web_shared_history.py) | Personal scope; explicit consent for reads and a separate grant for writes |
| GET | `/v2/threads/{thread_id}/telegram-continuation` | [web_shared_history](../../app/routers/web_shared_history.py) | Personal scope; explicit consent for reads and a separate grant for writes |
| PUT | `/v2/threads/{thread_id}/telegram-continuation` | [web_shared_history](../../app/routers/web_shared_history.py) | Personal scope; explicit consent for reads and a separate grant for writes |
| DELETE | `/v2/threads/{thread_id}/telegram-continuation` | [web_shared_history](../../app/routers/web_shared_history.py) | Personal scope; explicit consent for reads and a separate grant for writes |
| GET | `/v2/threads/{thread_id}/telegram-origin` | [web_shared_history](../../app/routers/web_shared_history.py) | Personal scope; explicit consent for reads and a separate grant for writes |
| GET | `/internal/identity/linked-web-threads` | [web_shared_history](../../app/routers/web_shared_history.py) | Bot bearer + actor; live link, personal project and applicable share/continuation |
| GET | `/internal/identity/linked-web-threads/{thread_id}/messages` | [web_shared_history](../../app/routers/web_shared_history.py) | Bot bearer + actor; live link, personal project and applicable share/continuation |
| POST | `/internal/identity/linked-web-threads/{thread_id}/messages` | [web_shared_history](../../app/routers/web_shared_history.py) | Bot bearer + actor; live link, personal project and applicable share/continuation |
| GET | `/internal/identity/linked-web-threads/{thread_id}/messages/{message_id}` | [web_shared_history](../../app/routers/web_shared_history.py) | Bot bearer + actor; live link, personal project and applicable share/continuation |
| GET | `/internal/identity/linked-web-threads/{thread_id}/telegram-origin` | [web_shared_history](../../app/routers/web_shared_history.py) | Bot bearer + actor; live link, personal project and applicable share/continuation |
| GET | `/v2/me/telegram-history` | [web_telegram_archive](../../app/routers/web_telegram_archive.py) | Current principal + authorized Telegram source |
| GET | `/v2/me/telegram-history/{public_id}/conversation` | [web_telegram_archive](../../app/routers/web_telegram_archive.py) | Current principal + authorized Telegram source |
| GET | `/v2/me/telegram-history/{public_id}/discussion` | [web_telegram_archive](../../app/routers/web_telegram_archive.py) | Current principal + authorized Telegram source |
| GET | `/v2/me/telegram-history/{public_id}` | [web_telegram_archive](../../app/routers/web_telegram_archive.py) | Current principal + authorized Telegram source |
| GET | `/v2/me/telegram-brand` | [web_telegram_archive](../../app/routers/web_telegram_archive.py) | Current principal + authorized Telegram source |
| POST | `/agents/{agent_type}/run` | [agents](../../app/routers/agents.py) | Bot bearer + actor; legacy path/body/resource owner binding |
| GET | `/tasks/{task_id}` | [tasks](../../app/routers/tasks.py) | Bot bearer + actor; legacy path/body/resource owner binding |
| GET | `/tasks/by_user/{telegram_id}` | [tasks](../../app/routers/tasks.py) | Bot bearer + actor; legacy path/body/resource owner binding |
| POST | `/tasks/start` | [tasks](../../app/routers/tasks.py) | Bot bearer + actor; legacy path/body/resource owner binding |
| POST | `/tasks/answer` | [tasks](../../app/routers/tasks.py) | Bot bearer + actor; legacy path/body/resource owner binding |
| POST | `/images/generate` | [images](../../app/routers/images.py) | Bot bearer + actor; actor scope for referenced resources |
| GET | `/images/{image_id}.png` | [images](../../app/routers/images.py) | Bot bearer + actor; actor scope for referenced resources |
| POST | `/chat/message` | [chat_router](../../app/routers/chat_router.py) | Bot bearer + actor; legacy path/body/resource owner binding |
| GET | `/brand-profile/{telegram_id}` | [brand_profile](../../app/routers/brand_profile.py) | Bot bearer + actor; legacy path/body/resource owner binding |
| PATCH | `/brand-profile/{telegram_id}` | [brand_profile](../../app/routers/brand_profile.py) | Bot bearer + actor; legacy path/body/resource owner binding |
| POST | `/workflows` | [workflows](../../app/routers/workflows.py) | Bot bearer + actor; actor scope for referenced resources |
| POST | `/workflows/image` | [workflows](../../app/routers/workflows.py) | Bot bearer + actor; actor scope for referenced resources |
| GET | `/workflows` | [workflows](../../app/routers/workflows.py) | Bot bearer + actor; actor scope for referenced resources |
| GET | `/workflows/onboarding/config` | [workflows](../../app/routers/workflows.py) | Bot bearer; shared configuration |
| GET | `/workflows/onboarding` | [workflows](../../app/routers/workflows.py) | Bot bearer + actor; actor scope for referenced resources |
| PUT | `/workflows/onboarding/name` | [workflows](../../app/routers/workflows.py) | Bot bearer + actor; actor scope for referenced resources |
| PUT | `/workflows/profile` | [workflows](../../app/routers/workflows.py) | Bot bearer + actor; actor scope for referenced resources |
| GET | `/workflows/{run_id}` | [workflows](../../app/routers/workflows.py) | Bot bearer + actor; actor scope for referenced resources |
| PATCH | `/workflows/{run_id}/context` | [workflows](../../app/routers/workflows.py) | Bot bearer + actor; actor scope for referenced resources |
| POST | `/workflows/{run_id}/continue` | [workflows](../../app/routers/workflows.py) | Bot bearer + actor; actor scope for referenced resources |
| GET | `/workflows/{run_id}/artifacts/{step}` | [workflows](../../app/routers/workflows.py) | Bot bearer + actor; actor scope for referenced resources |
| GET | `/workflows/{run_id}/jobs/{job_id}` | [workflows](../../app/routers/workflows.py) | Bot bearer + actor; actor scope for referenced resources |
| POST | `/workflows/{run_id}/delivery/retry` | [workflows](../../app/routers/workflows.py) | Bot bearer + actor; actor scope for referenced resources |
| POST | `/internal/delivery/v2/claim` | [workflows](../../app/routers/workflows.py) | Bot bearer; durable delivery lease or receipt |
| POST | `/internal/delivery/{delivery_id}/dispatch` | [workflows](../../app/routers/workflows.py) | Bot bearer; durable delivery lease or receipt |
| POST | `/internal/delivery/{delivery_id}/ack` | [workflows](../../app/routers/workflows.py) | Bot bearer; durable delivery lease or receipt |
| POST | `/copilot/execute` | [copilot](../../app/routers/copilot.py) | Bot bearer + actor; actor scope for referenced resources |
| GET | `/copilot/executions/{request_key}` | [copilot](../../app/routers/copilot.py) | Bot bearer + actor; actor scope for referenced resources |
| GET | `/copilot/runs` | [copilot](../../app/routers/copilot.py) | Bot bearer + actor; actor scope for referenced resources |
| GET | `/copilot/runs/{run_id}` | [copilot](../../app/routers/copilot.py) | Bot bearer + actor; actor scope for referenced resources |
| POST | `/copilot/runs/{run_id}/mentor` | [copilot](../../app/routers/copilot.py) | Bot bearer + actor; actor scope for referenced resources |
| GET | `/copilot/runs/{run_id}/mentor` | [copilot](../../app/routers/copilot.py) | Bot bearer + actor; actor scope for referenced resources |
| POST | `/copilot/runs/{run_id}/mentor/questions` | [copilot](../../app/routers/copilot.py) | Bot bearer + actor; actor scope for referenced resources |
| GET | `/copilot/runs/{run_id}/mentor/questions` | [copilot](../../app/routers/copilot.py) | Bot bearer + actor; actor scope for referenced resources |
| POST | `/copilot/runs/{run_id}/mentor/feedback` | [copilot](../../app/routers/copilot.py) | Bot bearer + actor; actor scope for referenced resources |
| GET | `/projects/history` | [projects](../../app/routers/projects.py) | Bot bearer + actor; actor scope for referenced resources |
| GET | `/projects/items/{public_id}` | [projects](../../app/routers/projects.py) | Bot bearer + actor; actor scope for referenced resources |
| GET | `/projects/items/{public_id}/discussion` | [projects](../../app/routers/projects.py) | Bot bearer + actor; actor scope for referenced resources |
| GET | `/projects/context` | [projects](../../app/routers/projects.py) | Bot bearer + actor; actor scope for referenced resources |
| POST | `/projects/context` | [projects](../../app/routers/projects.py) | Bot bearer + actor; actor scope for referenced resources |
| POST | `/projects/context/messages` | [projects](../../app/routers/projects.py) | Bot bearer + actor; actor scope for referenced resources |
| POST | `/projects/context/draft` | [projects](../../app/routers/projects.py) | Bot bearer + actor; actor scope for referenced resources |
| GET | `/health` | [main](../../app/main.py) | Service probe |
| GET | `/ready` | [main](../../app/main.py) | Service probe |
| GET | `/internal/release/barrier` | [ReleaseBarrier](../../app/release_barrier.py) | Separate operator credential when the middleware is configured |

## Authorization beyond the HTTP boundary

| Surface | Authoritative check |
| --- | --- |
| Organizations, memberships and projects | Active membership joined to the organization; Role level before write; personal owner for Telegram import. No membership-management HTTP API in this candidate. |
| Workspace workers | Resolve message, thread, project, organization and owner from durable state. Recheck current membership and execution scope at worker/provider boundaries. |
| Document versions and export | Resolve document and organization first; select revision within that document. Archived project access policy and removal are checked by the service. |
| Artifacts and images | Workspace artifacts are reached through the authorized message and persisted artifact index; legacy media uses actor-specific storage resolution. |
| Linked accounts | Explicit proof and link state; distinct Web and Telegram principals. Legacy history/import follows the resolved Telegram owner. |
| Provider usage | Application-side admission and usage projection. Financial limits and consistency across legacy entrypoints remain separate release checks. |
