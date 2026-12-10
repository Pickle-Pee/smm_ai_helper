# Release security gate

Current verdict **NO-GO**. A candidate is qualified only after all of the following are true.

1. Record the backend and frontend SHAs, image digests, OpenAPI projection, deployed feature flags and migration heads. Verify that CI runs and artifacts correspond to that pair.
2. Require the repository application tests, container smoke, offline security regressions, supply-chain scans and frontend build and contract checks. Review the security checks on the final release branch and enforce them in the merge ruleset.
3. Resolve confirmed Critical/High findings and record the disposition of restricted credential candidates. Obtain operator confirmation for rotation and privilege changes where required.
4. Verify actual staging and production policy independently for service credentials, TLS, public/private routing, network exposure, authentication admission and storage. Save redacted evidence in the restricted record.
5. Exercise a joint browser/backend rehearsal in isolated staging and the documented restore and privacy checks. Capture actual test outcomes, skipped coverage and residual risks. Use an approved budget before any paid provider quality step.
6. Have the authorized release owner decide GO/NO-GO, recording evidence and explicit acceptance of residual risks. Public registration and deployment each require separate authorization.

A scanner error, unresolved Critical/High risk, missing required check, missing configuration evidence or unverified production-impacting remediation blocks GO.
