"""Read a single bounded image from the authorized storage path."""
import errno
import os
import stat
from contextlib import ExitStack
from pathlib import Path

from app.config import settings

MAX_STORED_IMAGE_BYTES = 16 * 1024 * 1024


def read_image(path: Path) -> bytes:
    root = Path(settings.IMAGE_STORAGE_PATH).absolute()
    path = path.absolute()
    if path.parent.parent != root or path.parent.name in {".", ".."}:
        raise FileNotFoundError()
    try:
        with ExitStack() as stack:
            if os.open in os.supports_dir_fd and hasattr(os, "O_NOFOLLOW"):
                flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
                root_fd = os.open(root.resolve(strict=True), flags)
                stack.callback(os.close, root_fd)
                owner_fd = os.open(path.parent.name, flags, dir_fd=root_fd)
                stack.callback(os.close, owner_fd)
                fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=owner_fd)
                stack.callback(os.close, fd)
                stream = stack.enter_context(os.fdopen(fd, "rb", closefd=False))
            else:
                # Check that the opened file is the same regular file validated
                # under the authorized directory.
                canonical = root.resolve(strict=True) / path.parent.name / path.name
                if path.resolve(strict=True) != canonical:
                    raise FileNotFoundError()
                before = canonical.lstat()
                if not stat.S_ISREG(before.st_mode):
                    raise FileNotFoundError()
                stream = stack.enter_context(canonical.open("rb"))
                if not os.path.samestat(before, os.fstat(stream.fileno())):
                    raise FileNotFoundError()
            opened = os.fstat(stream.fileno())
            if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1:
                raise FileNotFoundError()
            if opened.st_size > MAX_STORED_IMAGE_BYTES:
                raise ValueError("Stored image exceeds the size limit")
            data = stream.read(MAX_STORED_IMAGE_BYTES + 1)
            if len(data) > MAX_STORED_IMAGE_BYTES:
                raise ValueError("Stored image exceeds the size limit")
            return data
    except OSError as exc:
        if exc.errno in {errno.ELOOP, errno.ENOTDIR}:
            raise FileNotFoundError() from None
        raise
