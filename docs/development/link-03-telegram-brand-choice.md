# LINK-03 · Web brand preference in Telegram

The separate `WEB_TELEGRAM_BRAND_SELECTION_ENABLED` flag defaults off. Both bot and backend also require the Web API, email authentication and account-linking gates.

In a private chat, `/webbrands` shows the linked account's display name and lists up to ten active projects from its personal organization. Each project requires its current owner membership. `/webbrand <project-id>` previews a candidate. The explicit confirmation command carries the brand version from the preview and stores the choice under the live grant. `/webbrand clear` clears it. All lookups require the trusted bot actor, an active account link and the current membership. Team projects, archived projects and incomplete brand profiles cannot be selected. A revoked grant can no longer retrieve its selection and a new grant starts empty.

The internal API offers a paged GET at `/internal/identity/linked-web-brands`, a candidate GET at `/internal/identity/linked-web-brands/{project_id}`, and PUT/DELETE at `/internal/identity/linked-web-brand-selection`. The PUT accepts `project_id`, `brand_version` and `confirm: true`. Readiness uses the existing product, audience and goal predicate.

Revision `20261130_0024` stores the two-owner preference. Revision `20261130_0027` adds a preference scoped to the active proof for either single-principal variant and persists a task's brand provenance.

The separate `WEB_TELEGRAM_BRAND_GENERATION_ENABLED` gate defaults off. When enabled, agents, Copilot and AI Core, fixed marketing workflows, Mentor, ordinary chat, project discussions and image generation use the selected project's product, audience and goals. They use the same grant, project and brand-version checks. Text and image transports recheck before each provider request, including retries. Web-brand images bypass the shared background cache. Ordinary chat uses only the memory for the actor, chat epoch and selected reference.

Copilot clarification receipts, graph runs, workflow runs and task sessions retain the reference that admitted their generation. Revision `20261130_0028` carries the task session reference into new saved task results. Old task results without a reference retain their existing read behavior. The baseline did not link those saved rows to their task sessions, so no backfill guesses a brand from matching text or timestamps.

Mentor and project discussions generate only from a saved source with the same reference as the current selection. An unbranded historical source requires native context. A branded source with a stale grant, membership, project status or version keeps its saved history but cannot start a new model call. Start-from-source drafts follow the same rule at assembly and at later Copilot admission. Current Web links can read results produced under their own proof. A new proof cannot acquire another grant's branded history. Selected-brand ordinary chat memory is kept separately and is outside the legacy conversation archive contract.

The selection is supported only on the trusted provider endpoint. With no Web selection, the native Telegram admission applies. See [AUTH & LINK acceptance](../operations/auth-link-acceptance.md) for the staging runbook.
