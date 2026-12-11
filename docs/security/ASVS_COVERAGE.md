# ASVS 5.0.0 Level 2 coverage

The [threat model](THREAT_MODEL.md) records the audit baseline. The closure evidence evaluates specific controls with the scope shown in each row. PASS requires evidence for that scope. PARTIAL and NOT TESTED remain open for release qualification.

| ASVS chapter | Status | Implementation and evidence | Remaining coverage |
| --- | --- | --- | --- |
| V1 Encoding and Sanitization | Partial | Typed DTOs and bounded export parsing with HTTP(S) link policy. [Renderer](../../app/services/document_exports.py). | Validate export, browser rendering and every logging/output encoding boundary. |
| V2 Validation and Business Logic | Partial | Typed Web operations, idempotency and durable state. [Workspace requests](../../app/services/workspace_requests.py). | HTTP framing, parser/size limits, numeric constraints and misuse evidence across exposed routes. |
| V3 Web Frontend Security | Partial | Origin/Fetch Metadata middleware, cookie-bound CSRF and same-origin edge contract. [Boundary](../../app/web_security.py). | CSP, cookies, client-side sanitization, external navigations and joint pair qualification. |
| V4 API and Web Service | Partial | Explicit route inventory, bot and session boundaries. [Access matrix](API_ACCESS_MATRIX.md). | Complex request cases, effective proxy policies and secured management endpoints. |
| V5 File Handling | Partial | Scoped image downloads and local document exports. [Image router](../../app/routers/images.py), [Document router](../../app/routers/web_documents.py). | Bound file/resource usage, prove storage isolation and cleanup. General upload lacks a current route. |
| V6 Authentication | Partial | Argon2id, synthetic credential verification, one-use scoped proofs. [Credential service](../../app/services/email_auth.py). | Modern password policy/blocklist, high-concurrency limits, stronger inter-service boundary and verified proof restore policy. [NIST SP 800-63B-4](https://pages.nist.gov/800-63-4/sp800-63b.html). |
| V7 Session Management | Partial | Hashed random token, idle and absolute expiry, current logout and lifecycle regressions. [Session service](../../app/services/web_auth.py). | User revocation controls, ambiguous cookie handling, environment independence and restore invalidation. |
| V8 Authorization | Partial | Active membership, ordered roles, nested ownership and scoped background execution. [Organizations](../../app/services/organizations.py), [workspace dispatch](../../app/services/workspace_execution.py). | Exhaustive denial/revocation evidence and operation-specific bot grants. |
| V9 Self-contained Tokens | Scope reviewed | Authentication uses opaque server-side credentials and database-backed proofs. | Confirm deployment introduces no self-contained identity token trust boundary. |
| V10 OAuth and OIDC | Scope reviewed | Email and Telegram login have local proof workflows. | Confirm no identity provider integration in deployed edge. |
| V11 Cryptography | Partial | Argon2id credential hashing, secure random proofs/tokens, HMAC and AES-GCM email outbox. [Outbox](../../app/services/email_outbox.py). | Segregation, nonce/key lifecycle, rotation and recovery evidence. |
| V12 Secure Communication | Partial | HTTPS browser origin, local staging TLS edge, SMTPS and protected public fetch transport. [Staging edge](../../deploy/w2-staging/Caddyfile), [mailer](../../app/services/email_delivery.py). | Actual certificate policy, Redis/Postgres and east-west exposure. |
| V13 Configuration | PARTIAL | The consolidated candidate adds the pinned runtime and service-scoped ACL manifests. [Runtime image](../operations/backend-runtime-image.md), [Redis ACL](../operations/redis-application-acl.md). | Effective environment, deployment rules and runtime verification. |
| V14 Data Protection | PARTIAL | The personal Web scope has bounded export, erasure and an external recovery journal. [Data lifecycle](../operations/account-data-lifecycle.md). | Owner-approved retention, shared and Telegram account handling, backup access and offsite recovery. |
| V15 Secure Coding and Architecture | Partial | DB access through SQLAlchemy; scoped provider hooks and workspace state; known dependency bounds. [Dependencies](../../requirements.txt). | Scanning and provenance, AI context envelope and provider authorization, resource isolation. |
| V16 Security Logging and Error Handling | Partial | Minimal Web error DTO and exception filtering. [Logging](../../app/logging.py), [Web boundary](../../app/web_security.py). | Structured event trail, alert evidence and synthetic leakage canaries. |
| V17 WebRTC | Scope reviewed | Route/worker inventory contains no WebRTC service. | Confirm deployment topology in qualification. |

Track OWASP API Security Top 10 cases primarily under BSEC-05 through BSEC-07 and BSEC-09. Track OWASP LLM risks for untrusted instructions/data, output/agency, disclosure and unbounded consumption under BSEC-08 through BSEC-10, and provider/supply chain risk under BSEC-12/BSEC-16. [OWASP ASVS](https://owasp.org/projects/asvs), [OWASP API Security](https://owasp.org/projects/api-security-project), [OWASP GenAI LLM Top 10](https://github.com/GenAI-Security-Project/GenAI-LLM-Top10).

## Requirement-level release checks

| ASVS 5.0.0 | Status | Evidence and scope |
| --- | --- | --- |
| 6.2.1, 6.2.5 | PASS | New Web password policy runs server-side and preserves legacy verification. [Password tests](../../tests/test_email_password_policy.py). |
| 6.2.4 | PARTIAL | The offline list contains 3,248 distinct entries. Runtime inclusion remains a release check. [Password PR](https://github.com/Pickle-Pee/smm_ai_helper/pull/306). |
| 6.3.1 | PARTIAL | Redis subject and source counters were tested. Effective client attribution and distributed load require environment evidence. [Rate limiter tests](../../tests/test_email_auth_rate.py). |
| 7.2.1, 7.2.2, 7.3.1, 7.3.2 | PARTIAL | PostgreSQL verifies randomly generated server-owned credentials and expiry. Production timeout qualification remains open. [Session lifecycle tests](../../tests/test_web_auth_postgresql.py). |
| 7.4.1, 7.4.2 | PASS | For the Web session contract, logout, targeted or bulk revocation, and erasure invalidate the applicable sessions. [Session tests](../../tests/test_web_session_http_postgresql.py), [erasure tests](../../tests/test_privacy_erasure_postgresql.py). |
| 8.2.1, 8.2.2, 8.3.1 | PARTIAL | Server ownership and role checks are exercised. Exhaustive resource, worker and cross-channel coverage remains open. [Access matrix](API_ACCESS_MATRIX.md). |
| 16.2.1, 16.2.2, 16.3.1, 16.3.2 | PARTIAL | Structured events and canaries cover authentication and selected actions. Log sink ingestion and alert delivery remain open. [Security event tests](../../tests/test_security_audit.py). |
| V12 deployed cross-stack | NOT TESTED | The final backend and Web pair still requires runtime TLS and private routing qualification. |
| V13 effective baseline | FAIL | The production baseline failed the cache authentication gate. Validate the running deployment after rolling out the scoped Redis ACL. [Redis ACL](../operations/redis-application-acl.md). |
| V9 and V17 application scope | NOT APPLICABLE | Inventoried authentication uses opaque database-backed tokens and the candidate provides no WebRTC service. Review newly introduced edge integrations if the deployment changes. |
