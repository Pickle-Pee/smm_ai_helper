# Web authentication rate limits

Provide the API replicas an independent `WEB_AUTH_RATE_LIMIT_SECRET` of at least 32 bytes from the environment's secret store. Use the same secret and Redis service for replicas within one environment. Configure each environment independently. Rotate the key across these replicas together. Counter windows start again after a key rotation or migration of the Redis namespace.

The API limits email and linked-account operations by their normalized source and subject. The Redis script checks and updates both scopes atomically. IPv4-mapped addresses share their IPv4 key. IPv6 uses a /64 source bucket. A source's spending does not decrement other sources' buckets. Critical operations return a safe error if Redis or the limiter configuration is unavailable.

Uvicorn must receive the real client address from the trusted reverse proxy. Set `FORWARDED_ALLOW_IPS` to the exact proxy peer IPs in the backend process environment. The proxy must replace inbound forwarded client headers, and network policy must prevent other clients reaching the same trusted peer boundary. An empty allowlist is suitable for direct isolated traffic. Verify actual startup arguments and the client address seen by the application before enabling public email authentication.
