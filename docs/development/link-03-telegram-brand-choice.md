# LINK-03 · Web brand preference in Telegram

The separate `WEB_TELEGRAM_BRAND_SELECTION_ENABLED` flag defaults off. Both bot and backend also require the Web API, email authentication and account-linking gates.

In a private chat, `/webbrands` shows the linked account's display name and lists up to ten active projects from its personal organization. Each project requires its current owner membership. `/webbrand <project-id>` previews a candidate. The explicit confirmation command carries the brand version from the preview and stores the choice under the live grant. `/webbrand clear` clears it. All lookups require the trusted bot actor, an active account link and the current membership. Team projects, archived projects and incomplete brand profiles cannot be selected. A revoked grant can no longer retrieve its selection and a new grant starts empty.

The internal API offers a paged GET at `/internal/identity/linked-web-brands`, a candidate GET at `/internal/identity/linked-web-brands/{project_id}`, and PUT/DELETE at `/internal/identity/linked-web-brand-selection`. The PUT accepts `project_id`, `brand_version` and `confirm: true`. Readiness uses the existing product, audience and goal predicate.

Revision `20261130_0024` stores the two-owner preference. Revision `20261130_0027` adds a preference scoped to the active proof for either single-principal variant and persists a task's brand provenance.

The separate `WEB_TELEGRAM_BRAND_GENERATION_ENABLED` gate defaults off. When enabled, new agent tasks and legacy direct agent requests use the selected Web project's current product, audience and goals. A multi-step task records the grant, project ID and brand version. Each provider stage rechecks them before work. Images generated within the task pipeline use the same selected fields. Standalone image generation, Copilot and workflows require clearing the selection. Clearing the selection, unlinking, archiving the project or changing its brand rejects a stale continuation. Routes that cannot consume a selected Web context ask the user to clear the selection. With no Web selection, the native Telegram admission applies.
