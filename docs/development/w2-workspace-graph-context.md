# W2 · Provider authorization for Web graph runs

Internal callers can resolve an accepted Web request through
`build_execution_context(db, verified_owner_id, message_id)`. The message and thread establish the author,
project and organization. The active membership and brand rows determine the captured versions. The existing
Copilot context mapper allowlists which brand fields enter the compiled plan. The adapter must supply that
snapshot and finish its transaction before provider work begins.

The optional graph `workspace_scope` is server-owned provenance stored with the existing run. Graph start
validates it under a shared lock. The graph worker rechecks author, thread, organizational access, membership
version and brand version using the existing request-local provider admission callback. Graph completion checks
again in the artifact transaction. Revoked access or a changed brand fences work without remapping a request
to revised brand content. The existing graph queue, worker, lease, retry policy and Quality Gates still apply.

Web graph results do not enqueue Telegram notices and the Telegram reader, history and Mentor exclude Web
graphs. The internal owner projection can read a saved graph after a channel adapter authorizes its source.
There is no new browser execution route in this slice.
