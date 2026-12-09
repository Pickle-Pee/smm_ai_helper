# Project documents Web API

`WEB_DOCUMENTS_ENABLED` defaults to false. The feature bit `Me.features.documents` reports backend availability. Browser clients use the same session cookie, CSRF header and Origin checks as Workspace. Authorize the project membership on every operation. Members can read documents in their active project, owners and editors can make changes while the project is active or draft, and foreign tenants receive 404.

## Storage

A document is a project-scoped Markdown source with a searchable title and a pointer to its latest revision. Markdown is stored as text. Export adds an attachment header. DOCX and PDF are generated locally from the saved revision. The renderer never fetches a linked image. Link text and safe HTTP(S) links remain available. Clients that render Markdown must keep raw HTML disabled and apply safe URL handling. Saves and restores create immutable revisions under the document row lock. Delete is a soft delete with an optimistic version check. The document and its revision history remain available for operational retention and disappear from the application.

An imported source must be a readable, persisted Workspace assistant result in this exact project. The server verifies the immutable result schema and payload hash and stores the assistant ID and hash. The Markdown body contains the user's editable representation of the source. It is not a trusted copy of provider metadata. A document remains valid if the originating Workspace thread is removed. Import never calls the model.

## Endpoints

| Method and path | Behavior |
| --- | --- |
| GET /v2/projects/{project_id}/documents | List active documents. Optional `title`, `limit` and `cursor`. |
| POST /v2/projects/{project_id}/documents | Create from `title`, optional `markdown` and optional `source_result_id`. Requires a UUID `Idempotency-Key`. |
| GET /v2/documents/{document_id} | Read the saved current revision. |
| PUT /v2/documents/{document_id} | Save `title` and `markdown` with `expected_version`. |
| DELETE /v2/documents/{document_id} | Soft-delete with the `expected_version` query parameter. |
| GET /v2/documents/{document_id}/versions | List prior revisions. Use `limit` and `before`. |
| GET /v2/documents/{document_id}/versions/{version} | Read the immutable revision. |
| POST /v2/documents/{document_id}/versions/{version}/restore | Append a revision copied from the requested earlier version. Requires `expected_version`. |
| GET /v2/documents/{document_id}/export | Download saved content with optional format=markdown, docx or pdf. |

Title is bounded to 200 characters and Markdown to 100,000 characters. Expect 409 `stale_document` when another writer changed the document and 409 `idempotency_conflict` if a creation key is reused for different content. Retrying an identical completed creation returns 200 with the existing document. Repeated deletion with the matching version returns 204. Clients should retain drafts and allow users to compare before replacing newer content.

## Migration

Revision `20261209_0031` upgrades from `20261208_0030`. The two new tables are additive. An application rollback can disable the feature and retain the tables. The migration downgrade refuses to discard saved documents.
