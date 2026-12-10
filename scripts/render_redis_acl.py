"""Render a Redis 7 ACL file from distinct private password files."""

import argparse
import hashlib
import os
from pathlib import Path

from app.redis_keys import (
    EMAIL_AUTH_PREFIX, EMAIL_WAKEUP_KEY, FIXED_WAKEUP_KEY, GRAPH_WAKEUP_KEY, STAGING_BUDGET_KEY, TELEGRAM_CONFIRM_PREFIX,
)

_AUTH = f"(~{EMAIL_AUTH_PREFIX}* ~{TELEGRAM_CONFIRM_PREFIX}* +eval +get +incr +expire)"
_WAKE = f"~{FIXED_WAKEUP_KEY} ~{GRAPH_WAKEUP_KEY} ~{EMAIL_WAKEUP_KEY}"
_LEDGER_RUNTIME = f"(~{STAGING_BUDGET_KEY} +eval +hexists +hget +hgetall +hincrby +hset +hdel)"
_LEDGER_OPERATOR = f"(~{STAGING_BUDGET_KEY} +hget +hgetall +hset +hdel)"
_CONNECTION = "-@all +ping +client|setinfo"


def render_acl(password_files: dict[str, Path], *, staging: bool) -> str:
    roles = {
        "health": "",
        "backend": f"+multi +exec +discard ({_WAKE} +rpush +ltrim) {_AUTH}",
        "worker": f"+multi +exec +discard ({_WAKE} +rpush +ltrim +blpop)",
    }
    if staging:
        roles["backend"] += " " + _LEDGER_RUNTIME
        roles["worker"] += " " + _LEDGER_RUNTIME
        roles["ledger_operator"] = _LEDGER_OPERATOR
    if password_files.keys() != roles.keys():
        raise ValueError("Provide one password file per Redis role")
    seen = set()
    lines = ["user default off"]
    for role, rules in roles.items():
        source = password_files[role]
        if source.is_symlink() or source.stat().st_mode & 0o077:
            raise ValueError("Redis password files must be private")
        password = source.read_bytes().rstrip(b"\r\n")
        if not 32 <= len(password) <= 128 or any(byte < 33 or byte > 126 for byte in password):
            raise ValueError("Use independent high-entropy printable Redis passwords")
        digest = hashlib.sha256(password).hexdigest()
        if digest in seen:
            raise ValueError("Redis passwords must be distinct")
        seen.add(digest)
        lines.append(f"user {role} on #{digest} {_CONNECTION} {rules}".rstrip())
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--staging", action="store_true")
    parser.add_argument("--backend-password-file", type=Path, required=True)
    parser.add_argument("--worker-password-file", type=Path, required=True)
    parser.add_argument("--health-password-file", type=Path, required=True)
    parser.add_argument("--ledger-operator-password-file", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    files = {role: getattr(args, role + "_password_file") for role in ("health", "backend", "worker")}
    if args.ledger_operator_password_file is not None:
        files["ledger_operator"] = args.ledger_operator_password_file
    acl = render_acl(files, staging=args.staging)
    fd = os.open(args.output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as output:
        output.write(acl)


if __name__ == "__main__":
    main()
