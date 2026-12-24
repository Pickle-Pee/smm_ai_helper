"""Quiescent recovery of a bounded test series, with no external transport."""

import asyncio
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
import shutil
import sqlite3

import httpx
import pytest

from app.config import settings
from app.llm import spend_journal as journal
from app.llm.provider_admission import ProviderDispatchPaused, ProviderSpendUnknown
from tests.test_dynamic_spend import ok, runtime
from tests.test_spend_journal import post


def _checkpoint(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        sequence = db.execute("SELECT COUNT(*), COALESCE(MAX(seq), 0) FROM events").fetchone()
    return sequence, sha256(path.read_bytes()).digest(), Path(str(path) + ".head").read_bytes()


def test_quiescent_archive_rejects_stale_pair_and_preserves_unknown(runtime, tmp_path, monkeypatch):
    source = Path(runtime.path)
    calls = []

    def transport(request):
        calls.append(request.method)
        if len(calls) == 2:
            raise httpx.ReadTimeout("offline fault")
        return ok(request)

    def send(actor):
        with journal.runtime_operation("telegram", [actor, "request"], ["fixture"]):
            asyncio.run(post(transport))

    def copy_pair(path, name):
        directory = tmp_path / name
        directory.mkdir()
        for suffix in ("", ".head"):
            shutil.copyfile(str(path) + suffix, directory / (path.name + suffix))
        return directory / path.name

    send(1)
    stale = copy_pair(source, "earlier")
    with pytest.raises(httpx.ReadTimeout):
        send(2)
    # Stand-in for a separately retained record. Neither the old archive nor
    # the restored copy gets to supply the expected checkpoint.
    expected = _checkpoint(source)
    assert expected[0] == (6, 6)
    archive = copy_pair(source, "archive")
    assert len(journal.inspect(replace(runtime, path=str(stale)))) == 1
    assert _checkpoint(stale) != expected

    restored = copy_pair(archive, "working")
    assert _checkpoint(restored) == expected
    authority = replace(runtime, path=str(restored))
    records = journal.inspect(authority)
    assert [r["state"] for r in records.values()] == ["confirmed", "unknown"]
    assert sum(r["maximum"] for r in records.values()) == 40
    monkeypatch.setattr(settings, "PROVIDER_JOURNAL_PATH", authority.path)
    for actor in (1, 2, 3):
        with pytest.raises(ProviderSpendUnknown):
            send(actor)
    assert calls == ["POST", "POST"]
    assert _checkpoint(restored) == _checkpoint(archive) == _checkpoint(source) == expected


@pytest.mark.parametrize("state", [None, b"closed\n", b"open", b"open\nextra"])
def test_operator_stop_prevents_new_journal_entry(runtime, tmp_path, monkeypatch, state):
    switch = tmp_path / "operator-state"
    if state is not None:
        switch.write_bytes(state)
    monkeypatch.setattr(settings, "PROVIDER_DISPATCH_STATE_FILE", str(switch))
    with journal.runtime_operation("telegram", [1, "request"], ["fixture"]):
        with pytest.raises(ProviderDispatchPaused):
            asyncio.run(post(lambda _: pytest.fail("dispatch despite stop")))
    assert journal.inspect(runtime) == {}
