# Telegram service authentication

Backend and bot can use three independent bearer credentials.

| Credential | Authorized surface |
| --- | --- |
| `BOT_BACKEND_TOKEN` | Existing actor-scoped Telegram APIs and bot configuration. Actor-scoped operations also require one valid Telegram actor header. |
| `BOT_IDENTITY_TOKEN` | Private `/internal/identity/…` routes for login, linking, brand selection and explicitly shared Workspace history. |
| `BOT_DELIVERY_TOKEN` | `/internal/delivery/…` claim and acknowledgement. Other resource reads needed for delivery still use the actor credential. |

Generate independent random values for each scope and supply the same three values to the authorized backend and bot processes in a given environment. Setting either scoped token requires all three values to be valid and distinct. Enable `BOT_SCOPED_AUTH_REQUIRED=true` to enforce the split at startup. Existing installations with the flag off and both scoped credentials absent use their existing bearer during migration.

Release the corresponding backend/bot pair, then enable required scoped authentication together. Rotate with coordinated secret injection and keep separate values for every environment. The edge must keep `/internal` and all Telegram-only backend routes on the private network. The identity credential authenticates the bot boundary and still relies on the bot to obtain the actor ID from a verified Telegram update. Keep the bot process and transport protected independently of bearer scope.
