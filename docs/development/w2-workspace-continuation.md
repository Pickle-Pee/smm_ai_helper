# W2 Copilot clarification and conversation context

A clarification is a new revision of the same request key. It keeps the original message and runs through the same provider admission and PostgreSQL claim. The first accepted result and every revision remain in the thread.

For a new structured Copilot request, the Web adapter can reuse the previous accepted business input of the same author in the same thread. It freezes the source message and typed fields with the new request. The shared Copilot resolver applies these fields at the conversation tier. Explicit current input and configured brand fields have higher precedence. A new brand or membership version discards the previous input. Attached sources, provider-generated statements and Web chat history do not enter this fallback.

The PostgreSQL/Redis HTTP scenario covers a missing field, clarification under the same key, idempotent replay, a new request using accepted context, and brand-version invalidation.

## Synthetic conversation acceptance

The existing Copilot thread submission can save a web_chat.v1 CHAT_REPLY. The shared Copilot interpreted intent still selects typed tasks, calculations and workflows. Ordinary questions and explicit references to earlier answers use the shared ChatResponseService. A request to adjust a saved strategy can reuse that accepted strategy without starting a replacement graph.

The adapter selects up to four accepted exchanges from the same thread, organization, project, author, brand version and membership version. Serialized history is limited to 10,000 UTF-8 bytes. The frozen selection records message and snapshot IDs locally. The model receives only role and excerpt pairs. Prior assistant content supplies references for edits. Business facts come from the separate typed input and brand fields. Existing reply-format checks enforce sentence and table shape before persistence.

The execution store owns the durable claim before calls. It checks the original project scope again before recording a chat response. A changed scope fences the claim and discards the reply. Refresh and same-key replay read existing state through the existing endpoints.

This delivery enables the capability only for an explicitly enabled, disposable smm_mvp_test_w2_ database with the local loopback fake endpoint and a dummy credential. The gate defaults to off. A production conversation data policy and separately approved staging configuration are required before enabling outbound Workspace history.
