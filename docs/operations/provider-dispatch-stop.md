# Provider dispatch stop switch

Set `PROVIDER_DISPATCH_ENABLED=false` to disable new paid text and image calls in the API and workers. For a live operator switch, mount the same environment-local state directory read-only into each process and set `PROVIDER_DISPATCH_STATE_FILE` to the file inside it.

The file contains the single line `open` with an LF terminator when admission is enabled. Replace it atomically with a closed state to stop new dispatches. A configured file that is missing, malformed or unreadable closes admission. The environment flag also closes admission when the file is open.

Requests and jobs that encounter the switch after admission to the product can finish with the existing unavailable/failure outcome. Already dispatched traffic may settle or remain ambiguous under the normal accounting rules. Confirm that provider dispatch has stopped using request counts and the receipt ledger before taking further action. Reopen only after verifying environment state and the current cause of the stop.

## Linux release and rollback gate

UAT-BUG-007 affected the one-off 1.0 installer. Under umask 077 its directory request of 0755 produced 0700, and a later mkdir with exist_ok never repaired it. Even an open switch looked closed to every application process. Use the tracked preparation step below **in place of** the provider-state mkdir and write in the historical `final-production-prepare-compose.py`. Never rerun that installer over the prepared switch.

1. Fence user and worker admission per the release procedure. Close the current switch with the approved atomic replacement and confirm the closed state before changing the deployment. Serialize operator changes. Use an existing root-owned operations parent in a trusted path, without group or public write access. Set `OPS` to that absolute directory on the Linux Docker host.
2. Run the following as the host operator with root privileges from the release checkout.

```bash
set -eu
umask 077
python3 scripts/provider_dispatch_state.py prepare "${OPS:?set the operations directory}"
export BRENVIO_PROVIDER_STATE_DIRECTORY="$OPS/provider-state"
```

Preparation creates missing state closed with a single LF. It explicitly assigns root and service group 10001, directory 0750 and file 0640, even on redeploy. An existing open or malformed state stops preparation. Shared write permissions on the directory or file also stop preparation. Previously granted write handles may survive chmod. Keep admission fenced, investigate and restore to a fresh trusted directory before recreating all three services. Never widen access on the parent or pass root privileges to an application container.

3. Append `-f docker-compose.provider-state.yaml` to the approved Compose file list for this deployment. Preserve the project name and all pinned image and security overlays. Use that same configuration for every command below. Compose binds the whole directory read-only to backend, worker and bot and refuses to create a missing source. Recreate all three if the source directory was replaced. Restarting alone cannot repair host permissions.
4. After the services start, before resuming admission, verify each actual service as its ordinary user. These commands assume the full Compose file list is in `COMPOSE_FILE`. Supplying the script through stdin also supports a rollback image without the helper.

```bash
verify_switch() {
    source_id=$(stat -c '%d:%i' "$BRENVIO_PROVIDER_STATE_DIRECTORY") || return 1
    for service in backend worker bot; do
        docker compose exec -T "$service" python - verify "$1" "$source_id" \
            < scripts/provider_dispatch_state.py || return 1
    done
}
verify_switch closed
```

The check compares the host directory device and inode, read-only mount, service UID/GID, configured path, modes, owner and exact bytes. It makes no provider request. Repeat after any restart or rollback. For rollback use the prior pinned images, the same closed directory and the same overlay. If restoring from scratch, repeat preparation before creating containers.

5. Only after separately authorized activation, verify with `verify_switch open` before admitting users. The operator's atomic replacement must retain 0:10001 and 0640 on the new file. If any check fails, keep user and worker admission fenced, restore closed state and diagnose. Neither helper command opens provider access.
