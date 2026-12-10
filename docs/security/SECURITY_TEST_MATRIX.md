# Backend security test matrix

Use independent synthetic users and organizations with PostgreSQL and Redis. Observe both HTTP outcomes and durable state. Disable live model and SMTP transport for CI. Match each report to the exact commit and record executed, failed, skipped and missing cases.

| Coverage | Automated baseline | Qualification still required |
| --- | --- | --- |
| Identity, email and credential policy | Email HTTP, credential, outbox, authentication and linking regressions | Real provider delivery in staging using synthetic mailboxes, credential ownership and rotation evidence |
| Session safety | Web auth and HTTP lifecycle with concurrent PostgreSQL operations | Environment isolation, stale browser/pair behavior and production cookie/edge observations |
| Tenant and nested resources | Projects, Workspace messages and artifacts, documents, Telegram sharing and worker scope checks | Complete role, revocation and parent-child coverage from the [API access matrix](API_ACCESS_MATRIX.md) |
| Validation and network boundaries | Typed request/response rejection, origin checks, safe outbound URL transport and legacy HTTP checks | Proxy behavior on effective configuration, parser and body limits, and allowed egress policy |
| LLM context and paid work | Workspace graph and staging policy, synthetic provider transport and commercial usage tests | Every context envelope, unified monetary reservation, queue/timeout boundaries and resource budget |
| Files, privacy and recovery | Project document lifecycle, private image workflows, session/credential cleanup | Account export/deletion, protected backup restore at realistic volume, privacy and orphan retention |
| Supply chain | Static, changed-commit secrets, dependency and image checks on candidate plus SBOM | Historical credential disposition, image and environment inventory, branch enforcement |
| Live environment | No live stage in the CI workflow | Joint browser/backend smoke checks, independent environment evidence and incident readiness |

The dedicated CI job blocks skipped or empty security runs. The general application suites remain required because shared runtime changes can affect Telegram, graph execution and migration behavior outside the focused test files.
