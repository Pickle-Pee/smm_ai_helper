# Security remediation and release backlog

Assess the current release tip within each PR. Use independent PRs for changes with independent release or rollback boundaries and stack only where there is a direct dependency.

| Work item | Exit evidence |
| --- | --- |
| BSEC-00 | Source/runtime inventory, negative baseline, restricted finding evidence, open control gaps and candidate SHAs. Production topology and detailed assessment still need operator evidence. |
| Priority release blockers | Triage historical credential matches, confirm revocation/rotation where needed, close material admission, egress and service-scope gaps on the chosen RC. |
| BSEC-01 Passwords | Bounded admission, 15-character set/change policy, canonicalized Unicode with legacy verification, approved compromised-password blocklist, saturation and leakage tests. |
| BSEC-02 Email | Diagnose historical verification error using controlled evidence, preserve browser/session/purpose binding and single use; verify duplicate resend, SMTP ambiguity, cleanup and restore fences. |
| BSEC-03 Sessions | Owner-scoped list/revoke-one/revoke-others/revoke-all, cookie ambiguity and concurrent lock/credential-revocation checks; frontend contract review. |
| BSEC-04 Telegram | Scope service credentials; verify current identity, consent, freshness, private chat and revocation across bot, edge and internal API. |
| BSEC-05 Authorization | Contract/route parity with denial, role changes, foreign IDs and durable workers for every resource family; evaluate RLS after measuring the current tenancy model. |
| BSEC-06 API validation | Uniform error/size controls, DTO bounds, network policy for every open outbound path and typed API contract checks. |
| BSEC-07 DoS | Atomic separated counters with trusted IP, independent protection for expensive operations, outage/restart behavior, load evidence. |
| BSEC-08 AI | Verify each context envelope and provider/tool boundary with synthetic tenant markers, typed output and deny-by-default authorization. |
| BSEC-09 Spend | Atomic durable monetary admission and idempotent finalization, kill switch and offline concurrency/recovery validation on every paid surface. |
| BSEC-10 Files | Bounded private image read/export, symlink/parent isolation, resource limits and orphan cleanup. |
| BSEC-11 Privacy | Technical processing register, export/deletion/retention and an auditable restore/deletion fence. |
| BSEC-12 Secrets | Complete redacted history triage, rotate affected credentials, segregate per-service grants and reject weak production configuration. |
| BSEC-13 Platform | Verify production/staging effective images, privileges, network policy, access, service exposure and TLS; exercise rollback only in an authorized environment. |
| BSEC-14 Monitoring | Structured security events, incident signals, alerts and synthetic secret canaries. |
| BSEC-15 Recovery | Isolated data/volume restore drill with elapsed timing, rotation, stale-proof and deletion safeguards; signed-off runbook. |
| BSEC-16 Supply chain | Reviewed scans, immutable provenance, dependency update path and SBOM with blocked Critical/High findings unless accepted by owner. |
| BSEC-17 Gate and joint qualification | Required checks on exact backend/frontend pair, real PostgreSQL/Redis, offline security regressions, signed operator environment evidence and review. |

**Release status NO-GO.** Passing application CI and synthetic integration checks are partial inputs. Production registration and deployment need separate authorization after qualification.
