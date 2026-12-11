# Authentication and access audit events

Collect logger `brenvio.security` from the backend. Records include a fixed event name, outcome, HTTP status, server-generated correlation ID when present and the authenticated principal's internal ID when available. They omit raw request targets, cookies, tokens, bodies and provider payloads. Treat the principal ID and IP fields in the operational access log as restricted telemetry subject to the environment's access and retention policy.

Use counters by event, outcome and environment. Alert on sustained changes in authentication failures, rate limit outcomes and denied access. Correlate with authentication and email delivery service health before deciding on incident actions. Preserve restricted incident evidence using only approved log and access systems.

Feature coverage includes Web sign-in, email verification, password changes and resets, Web session revocation and Web identity linking. Tenant membership changes, operator actions, account deletion and commercial abuse need instrumentation at their own authoritative mutation points. Alert routing and metric thresholds belong to the deployed environment.
