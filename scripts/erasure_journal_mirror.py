"""Mirror one signed journal record, or reconstruct records in an isolated restore."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys


_HOST = "brenvio-erasure"
_ENTRY = "erasure-event"
_TAG = "brenvio-erasure-v1"
_ANCHOR = "brenvio-erasure-anchor-v1"
_MAX_RECORD = 16 * 1024
_MAX_JOURNAL = 16 * 1024 * 1024


def _restic(*args, data=None):
    binary = Path(os.environ["SMM_RESTIC_BINARY"])
    if not binary.is_absolute():
        raise ValueError("Restic is unconfigured")
    result = subprocess.run(
        [str(binary), "--no-cache", *args], input=data, capture_output=True, timeout=26,
        check=True,
    )
    return result.stdout


def _record_hash(record):
    if (len(record) > _MAX_RECORD or record.count(b"\n") != 1
            or not re.fullmatch(rb"\[[ -~]+\] [a-f0-9]{64}\n", record)):
        raise ValueError("Malformed erasure journal record")
    return hashlib.sha256(record).hexdigest()


def _backup(record, *tags):
    args = ["backup", "--json", "--stdin", "--stdin-filename", _ENTRY, "--host", _HOST]
    for tag in tags:
        args.extend(("--tag", tag))
    lines = _restic(*args, data=record).splitlines()
    summaries = [row for line in lines if (row := json.loads(line)).get("message_type") == "summary"]
    if len(summaries) != 1 or not re.fullmatch(r"[a-f0-9]{8,64}", summaries[0].get("snapshot_id", "")):
        raise ValueError("Restic did not confirm the erasure snapshot")
    return summaries[0]["snapshot_id"]


def _serve():
    record = sys.stdin.buffer.read(_MAX_RECORD + 1)
    digest = _record_hash(record)
    _backup(record, _TAG, digest)
    print(digest, flush=True)


def _restore(anchor, out):
    if not re.fullmatch(r"[a-f0-9]{8,64}", anchor):
        raise ValueError("An independently recorded anchor snapshot is required")
    anchors = json.loads(_restic("snapshots", "--json", "--host", _HOST, "--tag", _ANCHOR))
    match = [row["id"] for row in anchors if row["id"].startswith(anchor)]
    if len(match) != 1 or _restic("dump", match[0], f"/{_ENTRY}") != b"brenvio-erasure-v1\n":
        raise ValueError("Erasure repository anchor could not be verified")
    snapshots = json.loads(_restic("snapshots", "--json", "--host", _HOST, "--tag", _TAG))
    records = {}
    size = 0
    for row in snapshots:
        tags = [tag for tag in row["tags"] if re.fullmatch(r"[a-f0-9]{64}", tag)]
        if len(tags) != 1 or not re.fullmatch(r"[a-f0-9]{64}", row["id"]):
            raise ValueError("Invalid snapshot provenance")
        digest, = tags
        if digest in records:
            continue
        record = _restic("dump", row["id"], f"/{_ENTRY}")
        if _record_hash(record) != digest:
            raise ValueError("An erasure snapshot did not match its tag")
        records[digest] = record
        size += len(record)
        if size > _MAX_JOURNAL - _MAX_RECORD:
            raise ValueError("Recovered journal exceeds its capacity")
    with out.open("xb") as stream:
        for record in records.values():
            stream.write(record)
        stream.flush()
        os.fsync(stream.fileno())
    print(json.dumps({"anchor_verified": True, "events_recovered": len(records)}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("serve")
    actions.add_parser("anchor")
    restore = actions.add_parser("restore")
    restore.add_argument("anchor")
    restore.add_argument("journal", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        if args.action == "serve":
            _serve()
        elif args.action == "anchor":
            print(_backup(b"brenvio-erasure-v1\n", _ANCHOR))
        else:
            _restore(args.anchor, args.journal)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        print("Erasure journal storage operation failed", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
