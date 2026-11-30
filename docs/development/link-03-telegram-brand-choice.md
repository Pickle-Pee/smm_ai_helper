# LINK-03 · Web brand preference in Telegram

The separate `WEB_TELEGRAM_BRAND_SELECTION_ENABLED` flag defaults off. Both bot and backend also require the Web API, email authentication and account-linking gates.

In a private chat, `/webbrands` lists up to ten active projects from the linked email owner's personal organization. Each project requires its current owner membership. `/webbrand <project-id>` previews a candidate. The explicit confirmation command carries the brand version from the preview and stores the choice under the live grant. `/webbrand clear` clears it. All lookups require the trusted bot actor, an active account link and the current membership. Team projects, archived projects and incomplete brand profiles cannot be selected. A revoked grant can no longer retrieve its selection and a new grant starts empty.

The internal API offers a paged GET at `/internal/identity/linked-web-brands`, a candidate GET at `/internal/identity/linked-web-brands/{project_id}`, and PUT/DELETE at `/internal/identity/linked-web-brand-selection`. The PUT accepts `project_id`, `brand_version` and `confirm: true`. Readiness uses the existing product, audience and goal predicate.

Revision `20261130_0024` is additive. The current choice is a preference only. Generation admission and execution continue to use the original Telegram context until the relevant route contracts accept and revalidate an explicitly selected Web brand.
