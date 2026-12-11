"""Read a single bounded image from the authorized storage path."""
import errno
import hashlib
import os
import re
import stat
from contextlib import ExitStack
from pathlib import Path

from app.config import settings

MAX_STORED_IMAGE_BYTES = 16 * 1024 * 1024


def opaque_owner_directory(owner: str) -> str:
    return hashlib.sha256(owner.encode()).hexdigest()


def purge_owner_images(folders: set[str]) -> None:
    if not folders:
        return
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        root_fd = os.open(Path(settings.IMAGE_STORAGE_PATH).resolve(strict=True), flags)
    except FileNotFoundError:
        return
    try:
        for folder in folders:
            if not re.fullmatch(r"[a-f0-9]{64}", folder):
                raise ValueError("Invalid media directory")
            try:
                owner_fd = os.open(folder, flags, dir_fd=root_fd)
            except FileNotFoundError:
                continue
            try:
                for name in os.listdir(owner_fd):
                    if not re.fullmatch(r"[a-f0-9]{32}\.png", name):
                        raise OSError("Unrecognized entry in the media directory")
                    try:
                        os.unlink(name, dir_fd=owner_fd)
                    except FileNotFoundError:
                        continue
            finally:
                os.close(owner_fd)
            try:
                os.rmdir(folder, dir_fd=root_fd)
            except FileNotFoundError:
                continue
        os.fsync(root_fd)
    finally:
        os.close(root_fd)


def resolve_telegram_image_path(image_id: str, owner: str) -> Path | None:
    if not re.fullmatch(r"[a-f0-9]{32}", image_id):
        return None
    numeric = owner.removeprefix("tg:")
    if not numeric.isascii() or not numeric.isdecimal():
        return None
    # Older Linux volumes used the tg: owner directory.
    for folder in (numeric, f"tg:{numeric}"):
        candidate = Path(settings.IMAGE_STORAGE_PATH) / folder / f"{image_id}.png"
        if candidate.is_file():
            return candidate
    return None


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
