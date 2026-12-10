# ASVS 5.0.0 Level 2 coverage

Observed controls and evidence at the pinned revision in the [threat model](THREAT_MODEL.md). “Partial” means some implementation or tests were verified. “Open” means technical evidence is incomplete. This chapter-level mapping does not attest requirement-level Level 2 conformance.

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
| V13 Configuration | Open | Feature flags default off, CI and checked-in deployment manifests reviewed. [Settings](../../app/config.py). | Effective production config, API metadata exposure, images and CI protections. |
| V14 Data Protection | Open | [Data inventory](DATA_FLOW.md) maps storage and recipients. | Approved retention, technical privacy lifecycle and recovery. |
| V15 Secure Coding and Architecture | Partial | DB access through SQLAlchemy; scoped provider hooks and workspace state; known dependency bounds. [Dependencies](../../requirements.txt). | Scanning and provenance, AI context envelope and provider authorization, resource isolation. |
| V16 Security Logging and Error Handling | Partial | Minimal Web error DTO and exception filtering. [Logging](../../app/logging.py), [Web boundary](../../app/web_security.py). | Structured event trail, alert evidence and synthetic leakage canaries. |
| V17 WebRTC | Scope reviewed | Route/worker inventory contains no WebRTC service. | Confirm deployment topology in qualification. |

Track OWASP API Security Top 10 cases primarily under BSEC-05 through BSEC-07 and BSEC-09. Track OWASP LLM risks for untrusted instructions/data, output/agency, disclosure and unbounded consumption under BSEC-08 through BSEC-10, and provider/supply chain risk under BSEC-12/BSEC-16. [OWASP ASVS](https://owasp.org/projects/asvs), [OWASP API Security](https://owasp.org/projects/api-security-project), [OWASP GenAI LLM Top 10](https://github.com/GenAI-Security-Project/GenAI-LLM-Top10).

## Requirement-level release checks

| ASVS 5.0.0 | Evidence and adjudication |
| --- | --- |
| 6.2.1, 6.2.5 | Credential policy runs server-side. The password PR enforces length on new passwords, supports Unicode and retains legacy verification. [Password PR](https://github.com/Pickle-Pee/smm_ai_helper/pull/306). |
| 6.2.4 | The password PR adds an offline list with 3,248 distinct entries meeting the length policy. Verify the list is included in the deployed artifact for the final candidate. [Password PR](https://github.com/Pickle-Pee/smm_ai_helper/pull/306). |
| 6.3.1 | Redis subject and source counters are exercised using real Redis. Effective proxy trust, distributed load and recovery still require environment evidence. [Rate limiter PR](https://github.com/Pickle-Pee/smm_ai_helper/pull/310). |
| 7.2.1, 7.2.2, 7.3.1, 7.3.2 | PostgreSQL verifies randomly generated server-owned credentials and enforces idle and absolute expiry. Final timeout acceptance remains an environment decision. [Session lifecycle tests](../../tests/test_web_auth_postgresql.py). |
| 7.4.1, 7.4.2 | Tested logout and revocation of specific and multiple browser sessions. Account-disable/deletion and restore reconciliation remain separate controls. [Session management PR](https://github.com/Pickle-Pee/smm_ai_helper/pull/308). |
| 8.2.1, 8.2.2, 8.3.1 | Authorization is enforced by backend ownership and role checks. The release gate requires per-resource evidence across [the access matrix](API_ACCESS_MATRIX.md), including background and Telegram covers. |
| 16.2.1, 16.2.2, 16.3.1, 16.3.2 | Structured Web events and canaries cover part of the authentication and denial surface. Validate log sinks, actual UTC timestamps and audit coverage for all security-sensitive mutations. |
