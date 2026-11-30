# LINK-03 · Telegram archive reads

The Web archive covers an email-authenticated browser and a verified Telegram connection, whether the source has the same or a distinct owner. Web, email and account linking feature gates all apply. There are no new archive migrations. Telegram login, navigation and project writes continue through their existing entry points.

`GET /v2/me/telegram-history` returns up to 50 saved item headers, ordered by activity then public ID. Offset, source type, status and title-prefix filters follow the existing Telegram history service. The response exposes public ID, source type, title, description, status and timestamps. A browser without an active link receives `409 telegram_identity_required`.

`GET /v2/me/telegram-history/{public_id}/conversation` accepts `l:chat` or a `c:<epoch>` conversation. It returns the newest 50 rows in chronological order, including only user and assistant text, trimmed to 4,000 characters each. A missing or foreign conversation receives `404 not_found`.

`GET /v2/me/telegram-history/{public_id}` returns at most 20 plain-text sections with up to 4,000 characters each. It reads task presentation content, validated workflow artifacts, the public graph projection and saved module or calculation receipts. Entries without a saved presentation return `404 not_found`. Receipt retention and graph deduplication come from the existing history projection.

`GET /v2/me/telegram-brand` returns the original Telegram brand name, product, audience, tone, goals and channels. The profile remains with the Telegram owner. Arbitrary metadata, execution records and media storage identifiers remain private.

`GET /v2/me/telegram-history/{public_id}/discussion` pages over saved project discussion and mentor turns. It checks both the original resource owner and the completed discussion's provenance. The response contains only the author's visible question and reply text.

The account-link share lock spans the source lookup and the owner-scoped read. Unlink takes an exclusive lock and revokes Web sessions. Subsequent requests resolve authorization again. No organization member, Telegram actor header, or caller-supplied owner can confer access. Both responses are private and uncacheable. These endpoints never restore state or start model work.
