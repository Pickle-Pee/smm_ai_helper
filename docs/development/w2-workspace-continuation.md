# W2 Copilot clarification and conversation context

A clarification is a new revision of the same request key. It keeps the original message and runs through the same provider admission and PostgreSQL claim. The first accepted result and every revision remain in the thread.

For a new structured Copilot request, the Web adapter can reuse the previous accepted business input of the same author in the same thread. It freezes the source message and typed fields with the new request. The shared Copilot resolver applies these fields at the conversation tier. Explicit current input and configured brand fields have higher precedence. A new brand or membership version discards the previous input. Attached sources, provider-generated statements and Web chat history do not enter this fallback.

The PostgreSQL/Redis HTTP scenario covers a missing field, clarification under the same key, idempotent replay, a new request using accepted context, and brand-version invalidation.
