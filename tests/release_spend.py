"""Source admission fixture for the isolated container SIGTERM test only."""
import json
from pathlib import Path
import runpy
import sys

from app.config import settings
from app.llm import spend_journal as journal
from app.llm.provider_admission import check_provider_admission, provider_admission, has_provider_admission

ROOT = Path("/finance")
SERVER = "http://fake-provider:8090/v1"
LIMIT = 250000


def provision():
    # The disposable fake server seeds its own named volume before readiness.
    root = Path("/data/images")
    if (root / "authority").exists():
        return
    stages = ("intent", "module.POSITIONING", "module.VIRTUAL_CMO", "module.EXPERIMENTS")
    operations = {}
    for epoch, count in ((1, 3), (2, 4)):
        operations[journal.digest(epoch)] = {
            "limit": [count, 0, count * LIMIT],
            "stages": {s: ["text", settings.DEFAULT_TEXT_MODEL_HARD, 1, LIMIT] for s in stages[:count]},
        }
    auth = journal.provision(root / "test.db", {
        "series": journal.digest("container-smoke"), "pricing": journal.pricing(),
        "total": [7, 0, 7 * LIMIT], "operations": operations,
    })
    (root / "authority").write_text(json.dumps([auth.pin, 1]))


def authority():
    pin, epoch = json.loads((ROOT / "authority").read_text())
    return journal.Authority(str(ROOT / "test.db"), pin, epoch)


async def approve_fake(call, kind, payload, name):
    if settings.OPENAI_BASE_URL != SERVER or kind != "text" or has_provider_admission():
        raise AssertionError("Unexpected smoke transport")
    auth = authority()
    settings.PROVIDER_JOURNAL_PATH = auth.path
    settings.PROVIDER_JOURNAL_PIN = auth.pin
    settings.PROVIDER_RECOVERY_EPOCH = auth.epoch

    async def source():
        return journal.digest(auth.epoch)

    with provider_admission(source):
        return await journal.begin(call, kind, payload, name, LIMIT,
                                   source=await check_provider_admission(), input_limit=202000)


def verify(recover):
    auth = authority()
    calls = journal.inspect(auth)
    if recover:
        assert len(calls) == 3 and auth.epoch == 1
        pending, = [key for key, row in calls.items() if row["state"] in journal._PENDING]
        assert calls[pending]["stage"] == "module.VIRTUAL_CMO"
        updated = journal.reconcile(auth, pending, journal.digest(["fake-provider", 2, pending]))
        (ROOT / "authority").write_text(json.dumps([updated.pin, updated.epoch]))
    else:
        assert auth.epoch == 2 and len(calls) == 7
        assert [row["state"] for row in calls.values()].count("confirmed") == 6
        assert [row["state"] for row in calls.values()].count("reconciled") == 1
    print("Independent smoke ledger verified", len(calls))


if __name__ == "__main__":
    if settings.OPENAI_BASE_URL != SERVER or settings.DEPLOYMENT_ENV != "development":
        raise RuntimeError("Requires the disposable container fake")
    action = sys.argv[1]
    if action in ("verify", "recover"):
        verify(action == "recover")
    else:
        # Only the synthetic source and fixed test price are injected. Both
        # processes exercise the real reserve, send fence and receipt history.
        journal.standard = approve_fake
        if action == "worker":
            runpy.run_module("app.worker", run_name="__main__")
        elif action == "backend":
            import uvicorn
            uvicorn.run("app.main:app", host="0.0.0.0", port=8000)
