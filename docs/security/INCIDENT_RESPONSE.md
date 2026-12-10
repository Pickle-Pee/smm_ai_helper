# Brenvio incident response

## Intake and containment

- Record time, environment, exact image digests, commit SHAs and affected paths or components. Keep identifiers to the minimum needed in a restricted incident record. Use request IDs, actor IDs and aggregate counts when correlating events.
- An authorized environment operator closes public enrollment and affected admission paths using the release barrier. Pause new paid operations with the provider switch when deployed. Quiesce worker claims or outbound email when the incident affects delivery or user proofs.
- Confirm that administrative access remains available. Preserve secured logs, relevant database receipts, control state and known-good backups before changing deployment state.
- For suspected credential exposure, revoke or rotate the affected credential at its issuer. Track the deployment of the replacement to each consumer and verify effective access in the intended environment. Keep credential material out of incidents, PRs and CI.
- Escalate suspected tenant or privacy exposure to product, incident and privacy owners for impact assessment and notification decisions. Store any sensitive evidence in the authorized restricted record.

## Recovery

Rebuild from the approved revision and pin all images. Restore only in an isolated environment. Reconcile revocations, deletion and role changes from trusted post-backup records. Reissue authorized access and repeat the [release gate](RELEASE_SECURITY_GATE.md) on the recovered revision before reopening affected routes. Record timing and residual risks in the incident record.
