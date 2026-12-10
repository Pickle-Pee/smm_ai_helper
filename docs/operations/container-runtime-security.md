# Running the backend with reduced container privileges

The application image runs as UID/GID 10001. The Compose definitions give the API, bot, worker and migrate processes a read-only root filesystem, a bounded temporary filesystem, no Linux capabilities and no privilege escalation. PostgreSQL, Redis and the proxy have separate runtime requirements and should retain independently reviewed configurations.

For a new environment the image creates its media directory with the runtime ownership. Before switching an existing installation, verify that UID 10001 can traverse and access the required media paths and mounted certificates. Back up the volume and check a copy in isolation before changing ownership on the target. Preserve access to the prior image, volume and deployment configuration, and verify readiness and the API/worker write-read round trip before accepting traffic.

The built image passed local checks for UID, effective capabilities, no-new-privileges, read-only application root, media writes and health. Read-only host observations are recorded separately. Validate SSH, firewall including IPv6, proxy routing, egress, live service credentials and Redis/PostgreSQL isolation for each deployed environment before release qualification.
