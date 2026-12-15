"""Linux deployment helper. Prepare only while fenced. Never authorize dispatch."""
import argparse
from contextlib import ExitStack
import os
from pathlib import Path
import stat


SERVICE_ID = 10001
MOUNT = Path("/run/brenvio-provider")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def prepare(ops: Path):
    """Provision the dedicated bind source under a trusted, operator-owned parent."""
    require(os.geteuid() == 0, "prepare requires the host operator")
    with ExitStack() as stack:
        def open_fd(path, flags, *, parent=None):
            fd = os.open(path, flags | os.O_NOFOLLOW, 0o600, dir_fd=parent)
            stack.callback(os.close, fd)
            return fd

        flags = os.O_DIRECTORY | os.O_RDONLY
        parent = open_fd(ops, flags)
        info = os.fstat(parent)
        require(info.st_uid == 0 and not info.st_mode & 0o022, "unsafe operations directory")
        try:
            os.mkdir("provider-state", 0o700, dir_fd=parent)
        except FileExistsError:
            pass
        directory = open_fd("provider-state", flags, parent=parent)
        info = os.fstat(directory)
        # Shared writers could swap entries during validation, or retain an
        # already-open writable file descriptor across a permission repair.
        require(info.st_uid == 0 and not info.st_mode & 0o022, "unsafe switch directory")
        require(set(os.listdir(directory)) <= {"state"}, "unexpected switch directory contents")
        try:
            state = open_fd("state", os.O_RDONLY | os.O_NONBLOCK, parent=directory)
        except FileNotFoundError:
            state = open_fd("state", os.O_RDWR | os.O_CREAT | os.O_EXCL, parent=directory)
            require(os.write(state, b"closed\n") == 7, "short switch write")
            os.lseek(state, 0, os.SEEK_SET)
        info = os.fstat(state)
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                and info.st_uid == 0 and not info.st_mode & 0o022,
                "unsafe switch file")
        require(os.read(state, 8) == b"closed\n", "expected a closed switch before deployment")
        # chmod after creation ignores even a restrictive operator umask.
        # Grant traversal last, only once the file is confirmed closed.
        for fd, mode in ((state, 0o640), (directory, 0o750)):
            os.fchown(fd, 0, SERVICE_ID)
            os.fchmod(fd, mode)
            os.fsync(fd)
        os.fsync(parent)


def verify(expected: str, source: str):
    """Read-only check executed under the actual container user, also on rollback."""
    from app.config import settings

    require(os.geteuid() == os.getegid() == SERVICE_ID, "unexpected service identity")
    state = MOUNT / "state"
    require(settings.PROVIDER_DISPATCH_STATE_FILE == str(state), "unexpected switch path")
    directory = MOUNT.lstat()
    require(f"{directory.st_dev}:{directory.st_ino}" == source, "different switch bind source")
    require(os.statvfs(MOUNT).f_flag & os.ST_RDONLY, "switch mount must be read-only")
    for info, mode in ((directory, stat.S_IFDIR | 0o750), (state.lstat(), stat.S_IFREG | 0o640)):
        require((info.st_uid, info.st_gid, info.st_mode) == (0, SERVICE_ID, mode),
                "unexpected switch ownership or permissions")
    require(state.stat().st_nlink == 1, "unexpected switch links")
    with state.open("rb") as stream:
        require(stream.read(8) == (expected + "\n").encode(), "unexpected switch contents")
    require(expected != "open" or settings.PROVIDER_DISPATCH_ENABLED, "dispatch disabled")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("prepare").add_argument("ops", type=Path)
    check = commands.add_parser("verify")
    check.add_argument("expected", choices=("closed", "open"))
    check.add_argument("source", help="host stat -c '%%d:%%i' of provider-state")
    args = parser.parse_args()
    try:
        if args.action == "prepare":
            prepare(args.ops)
        else:
            verify(args.expected, args.source)
    except (OSError, ValueError) as error:
        parser.exit(1, f"Provider switch {args.action} failed: {error}\n")
    print(f"Provider switch {args.action} passed")


if __name__ == "__main__":
    main()
