"""Run as root only inside CI's disposable, networkless Linux container."""
import os
import stat

import pytest

from scripts.provider_dispatch_state import prepare


@pytest.fixture
def ops(tmp_path):
    previous = os.umask(0o077)
    try:
        yield tmp_path
    finally:
        os.umask(previous)


def assert_closed(ops):
    directory = ops / "provider-state"
    for path, mode in ((directory, 0o750), (directory / "state", 0o640)):
        info = path.stat()
        assert (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) == (0, 10001, mode)
    assert (directory / "state").read_bytes() == b"closed\n"


def test_first_install_redeploy_and_rebuild(ops):
    prepare(ops)
    assert_closed(ops)
    state = ops / "provider-state/state"
    original = state.stat().st_ino
    prepare(ops)
    assert_closed(ops)
    assert state.stat().st_ino == original
    state.unlink()
    prepare(ops)
    assert_closed(ops)
    state.unlink()
    state.parent.rmdir()
    prepare(ops)
    assert_closed(ops)


def test_repair_legacy_install_and_rollback(ops):
    directory = ops / "provider-state"
    directory.mkdir(mode=0o755, exist_ok=True)
    state = directory / "state"
    state.write_bytes(b"closed\n")
    state.chmod(0o644)
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    prepare(ops)
    assert_closed(ops)
    directory.chmod(0o755)
    state.chmod(0o604)
    prepare(ops)
    assert_closed(ops)


@pytest.mark.parametrize("data", [b"open\n", b"closed", b"", b"closed\nextra"])
def test_never_reopen_or_overwrite_unexpected_state(ops, data):
    prepare(ops)
    state = ops / "provider-state/state"
    state.write_bytes(data)
    state.parent.chmod(0o700)
    with pytest.raises(ValueError):
        prepare(ops)
    assert state.read_bytes() == data
    assert stat.S_IMODE(state.parent.stat().st_mode) == 0o700


@pytest.mark.parametrize("kind", ["directory", "file", "hardlink", "fifo", "owner"])
def test_reject_unsafe_paths(ops, kind):
    directory = ops / "provider-state"
    state = directory / "state"
    outside = ops / "outside"
    outside.write_bytes(b"closed\n")
    if kind == "directory":
        directory.symlink_to(ops)
    else:
        directory.mkdir()
        if kind == "file":
            state.symlink_to(outside)
        elif kind == "hardlink":
            state.hardlink_to(outside)
        elif kind == "fifo":
            os.mkfifo(state)
        else:
            state.write_bytes(b"closed\n")
            os.chown(state, 10001, 10001)
    with pytest.raises((ValueError, OSError)):
        prepare(ops)
    assert outside.stat().st_gid == 0 and stat.S_IMODE(outside.stat().st_mode) == 0o600


def test_reject_writable_parent_and_unrelated_files(ops):
    ops.chmod(0o777)
    with pytest.raises(ValueError):
        prepare(ops)
    assert not (ops / "provider-state").exists()
    ops.chmod(0o700)
    directory = ops / "provider-state"
    directory.mkdir()
    (directory / "unrelated").touch()
    with pytest.raises(ValueError):
        prepare(ops)
    assert not (directory / "state").exists()


@pytest.mark.parametrize("target,mode", [("directory", 0o770), ("directory", 0o707),
                                         ("file", 0o660), ("file", 0o606)])
def test_reject_previously_shared_write_access(ops, target, mode):
    prepare(ops)
    directory = ops / "provider-state"
    path = directory if target == "directory" else directory / "state"
    path.chmod(mode)
    with pytest.raises(ValueError):
        prepare(ops)
    assert stat.S_IMODE(path.stat().st_mode) == mode
