# LINK-03 · Telegram archive reads

The initial Web archive covers an email-authenticated browser and a verified link to a distinct Telegram owner. Web, email and account linking feature gates all apply. There are no new migrations. Telegram login, navigation and project writes continue through their existing entry points.

`GET /v2/me/telegram-history` returns up to 50 saved item headers, ordered by activity then public ID. Offset, source type, status and title-prefix filters follow the existing Telegram history service. The response exposes public ID, source type, title, description, status and timestamps. A browser without an active link receives `409 telegram_identity_required`.

`GET /v2/me/telegram-history/{public_id}/conversation` accepts `l:chat` or a `c:<epoch>` conversation. It returns the newest 50 rows in chronological order, including only user and assistant text, trimmed to 4,000 characters each. A missing or foreign conversation receives `404 not_found`. Detailed results from other source types require a dedicated projection.

The account-link share lock spans the source lookup and the owner-scoped read. Unlink takes an exclusive lock and revokes Web sessions. Subsequent requests resolve authorization again. No organization member, Telegram actor header, or caller-supplied owner can confer access. Both responses are private and uncacheable. These endpoints never restore state or start model work.
