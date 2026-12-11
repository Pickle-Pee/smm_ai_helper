# LINK-02 · Attach an unused Telegram actor to an email principal

The Web-origin link command supports first attachment only when `WEB_FIRST_TELEGRAM_ATTACHMENT_ENABLED` and the Web, email and linking gates are on. The password-proved browser starts a request. The private bot proves the exact actor, keeping the request bound to its original browser and credential. Preview and confirm check the original owner, actor, challenge and current state. If native onboarding takes the actor first, confirmation fails with a generic conflict.

Revision `20261130_0026` adds the attachment audit and permits an atomic NULL-to-ID update backed by that row. The existing identity mirror produces the verified external identity. The composite database foreign key requires the actor and assigned owner to agree. A set Telegram ID remains immutable. A prior owner or orphaned Telegram history prevents first attachment.

Unlink revokes Telegram Web login, its Web sessions and email access to the Telegram archive. The original email credential, actor ownership and native Telegram records stay in place. Reattaching requires fresh proofs for the same actor. Older Telegram login links are fenced by the new activation timestamp. Browser status reports the proof type as `telegram_attachment`, `email_attachment` or `two_owners` when an active link exists.
