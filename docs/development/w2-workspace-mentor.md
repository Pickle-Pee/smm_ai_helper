# W2-B05 · Mentor on saved Web graph results

The Web adapter authorizes the project and checks the integrity of the saved RUN snapshot. On success it
passes the persisted source scope into the existing CaseMentorService. It accepts both message IDs of the
request/reply pair and returns the canonical reply ID. No additional storage or migration is introduced.

| Method | Path | Authorization |
| --- | --- | --- |
| GET | `/v2/messages/{message_id}/mentor` | Result author with current project membership. Returns the saved explanation. |
| POST | `/v2/messages/{message_id}/mentor` | Result author with session/CSRF and a current write scope in the project. Creates a deterministic explanation from accepted artifacts. |
| GET | `/v2/messages/{message_id}/mentor/questions` | Result author with current project membership. Returns up to 50 saved turns. |
| GET | `/v2/messages/{message_id}/mentor/questions/{request_key}` | Result author with current membership. Reads one scoped receipt by Web request key, independent of the history window. |
| POST | `/v2/messages/{message_id}/mentor/questions` | Result author with session/CSRF. New model work additionally requires current project scope. |

The companion reuses existing execution claims and reply-format/grounding checks. Same-key replay serves the
existing response, mismatched prose conflicts, and unknown provider outcomes stay fenced under that key.
The same project scope is checked again after the call before delivering content. Existing Telegram entry
points cannot open Web graphs. Reads and deterministic explanations never regenerate the original strategy.
The routes use the default-off Workspace gate.

## Recovering a follow-up after response loss

Use the single-question GET with the original key. It never acquires an execution claim, prepares a
generation or calls the provider. The Web edge must allow GET on this path. History contains accepted
answers only. Absence from history gives no evidence about admission, completion or cost.

| Evidence | Web API v2 outcome | Client action |
| --- | --- | --- |
| New request refused before generation | Existing authorization, validation or quota error | Keep the draft where safe. Respect the refusal. |
| Committed answer for the key and source | 200 `MentorAnswerResult` on GET or POST | Display the saved answer. |
| Committed rejection of returned content by local grounding or format validation | 500 `mentor_answer_rejected` on GET or POST | Terminal. No retry or Retry-After. Keep the draft for editing. |
| Executing, expired claim, uncertain provider outcome or unproven commit | 503 `temporarily_unavailable` | Keep the key fenced. Reconcile only by GET. |
| Missing key or hidden resource on GET | 404 `not_found` | No automatic submission or new key. |

The rejection envelope contains only `schema_version`, `kind`, `code` and `request_id`. Treat an
unrecognized 5xx as uncertain. A denial during bounded recovery after an earlier response cannot establish
that no call was made. Neither status nor the local verdict is a billing receipt.

The existing `case_mentor_execution.v1` JSON stores `state=rejected` with
`rejection_source=returned_answer.v1` only after a returned generation fails the final local checks.
Unmarked legacy rejections remain fenced as uncertain. No migration or backfill is required.
The 1.0 rollback reader treats non-executing claims without an answer as unavailable and can still
replay saved answers. Older routers lack the keyed GET. Roll back the paired edge and client together,
retain outstanding keys and never use a POST as a status probe.
