# Provider dispatch stop switch

Set `PROVIDER_DISPATCH_ENABLED=false` to disable new paid text and image calls in the API and workers. For a live operator switch, mount the same environment-local state file read-only into each process and set `PROVIDER_DISPATCH_STATE_FILE` to that path.

The file contains the single line `open` with an LF terminator when admission is enabled. Replace it atomically with a closed state to stop new dispatches. A configured file that is missing, malformed or unreadable closes admission. The environment flag also closes admission when the file is open.

Requests and jobs that encounter the switch after admission to the product can finish with the existing unavailable/failure outcome. Already dispatched traffic may settle or remain ambiguous under the normal accounting rules. Confirm that provider dispatch has stopped using request counts and the receipt ledger before taking further action. Reopen only after verifying environment state and the current cause of the stop.
