# W2-B05 · Mentor on saved Web graph results

The Web adapter authorizes the project and checks the integrity of the saved RUN snapshot. On success it
passes the persisted source scope into the existing CaseMentorService. It accepts both message IDs of the
request/reply pair and returns the canonical reply ID. No additional storage or migration is introduced.

| Method | Path | Authorization |
| --- | --- | --- |
| GET | `/v2/messages/{message_id}/mentor` | Result author with current project membership. Returns the saved explanation. |
| POST | `/v2/messages/{message_id}/mentor` | Result author with session/CSRF and a current write scope in the project. Creates a deterministic explanation from accepted artifacts. |
| GET | `/v2/messages/{message_id}/mentor/questions` | Result author with current project membership. Returns up to 50 saved turns. |
| POST | `/v2/messages/{message_id}/mentor/questions` | Result author with session/CSRF. New model work additionally requires current project scope. |

The companion reuses existing execution claims and reply-format/grounding checks. Same-key replay serves the
existing response, mismatched prose conflicts, and unknown provider outcomes stay fenced under that key.
The same project scope is checked again after the call before delivering content. Existing Telegram entry
points cannot open Web graphs. Reads and deterministic explanations never regenerate the original strategy.
The routes use the default-off Workspace gate.
