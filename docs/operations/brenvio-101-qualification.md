# Brenvio 1.0.1 artifact qualification

The Wave 4 PR targets the #345 branch. Its qualification workflow checks ancestry and migration equality, creates clean source trees with `git archive`, and builds linux/amd64 with pinned base digests. The #344 baseline and #337 reader are separate immutable source selections. Only the PR head includes the spend replay fix. The ordinary container smoke and dependency scans remain independent controls.

The recipe appends the reviewed wheel versions to the source requirements and compares the installed Python and Alpine inventories (including APK checksums) to the repaired baseline. Mutable upstream indexes may disappear or change. A different inventory fails qualification. This procedure reproduces a checked package set. Build metadata, caches and layer encodings can change digests. Always retain the exact approved archive.

1. Select the successful run **and attempt** at the reviewed PR head. For each role download its Actions ZIP and compare SHA-256 with that artifact's GitHub digest. Extract into a clean directory, then run `sha256sum -c SHA256SUMS`. Check the run URL and control SHA in `ci.txt`.
2. From the control checkout run `python .github/qualification/archive.py /path/to/backend.tar SOURCE_SHA`. Compare its output to `oci.json` and the approved manifest. Check the scan database date, zero HIGH and CRITICAL, SBOM, inventory and test log. Repeat the scanner step on the same tar at handoff. A subsequent build or rerun needs new review.
3. Preserve the ZIP and checksums outside the 30-day CI retention window. Load the reviewed tar only, verify the running config/manifest and API and worker identity. Never deploy from a floating tag or from the ordinary smoke build.

## Spend and recovery

PostgreSQL owns each call ID. The original transport consumes its one chance to report proven non-dispatch before the first settlement await. A restarted caller with just the ID cannot release an unresolved hold. Positive validated usage can settle once under the budget lock. A lost commit retries only the local transaction. No schema change or automatic settlement of historical holds. Application rejection and provider billing are independent.

Keep writes, dispatch and delivery closed during recovery. Drain both lanes and in-flight work, retain the database, image volume, keys, receipts and queues. Prefer restoring the identical qualified API and Web archives. Verify head 20261210_0041, saved reads and isolation, unchanged counters and zero outbound traffic. A verified #337 reader can serve an allowlist of compatible reads only behind an enforced read-only boundary, with workers and bot stopped. It lacks keyed Mentor GET. Never substitute POST. The #344 baseline lacks the new release guard. Neither older artifact is a full rollback. Reopening requires a separate decision.

## Wave 5 defect verification

The follow-up PR targets the unchanged Wave 4 branch. Historical #344 uses
the original Wave 4 tests for its bot protocol. The new archive additionally
runs graph notifications and fixed workflows with the dispatch fence.
No migration is required. Follow the [rollout constraints](telegram-production-runbook.md).

RT-TG-30 requests a list of short headlines. The full Creator post contract
requires a body and a call to action. A bounded headline request now goes to
the existing dialogue path with distinct items and a separate word limit per
headline. Explicit complete post requests retain the Creator contract.
Stored posts are immutable. Reopening historical material does not reformat it.
