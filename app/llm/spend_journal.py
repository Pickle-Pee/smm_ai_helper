"""Single-host independent expenditure authority. No automatic creation or refund."""
import asyncio
from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import time

from app.config import settings
from app.llm.provider_admission import (
    ProviderBudgetExhausted, ProviderBusy, ProviderJournalUnavailable, ProviderSpendUnknown,
    ProviderDispatchPaused, RuntimeIdentity, check_provider_admission, has_native_admission, has_workspace_admission,
)
from app.llm.provider_retry import confirmed_refusal
from app.llm.telemetry import correlation_fields
from app.model_generation_policy import ModuleOutputBudget

_stage = ContextVar("spend_stage", default=None)
_PENDING = {"reserved", "dispatching", "unknown"}
_PROTOCOL = 1
_runtime = ContextVar("runtime_spend", default=None)
_POLICIES = {"workspace", "telegram", "image", "mentor", "graph", "discussion"}
_WAIT_SECONDS = 150


class _Busy(Exception):
    """A different operation still owns the single dispatch slot."""


class QueuedIdentity(RuntimeIdentity):
    """An accepted Web operation has no authority to retry a physical stage."""


def runtime_identity(policy, identity, binding, *, images=0):
    _require(policy in _POLICIES and identity and binding)
    return RuntimeIdentity(policy, digest(["runtime.v1", identity]), digest(binding), images)


@contextmanager
def runtime_operation(policy, identity, binding, *, images=0):
    """Only enter after a server claim. Never use payload content as a replay key."""
    token = _runtime.set(runtime_identity(policy, identity, binding, images=images))
    try:
        yield
    finally:
        _runtime.reset(token)


@contextmanager
def stage(name):
    token = _stage.set(name)
    try:
        yield
    finally:
        _stage.reset(token)


def text_stage(task, profile):
    if profile is ModuleOutputBudget.POSITIONING_VERIFICATION:
        return "reviewer"
    if _stage.get():
        return _stage.get()
    module = correlation_fields().get("module_id")
    if module:
        return "module." + module
    return {"copy": "answer", "qc_json": "qc", "image_brief": "brief",
            "facts_json": "facts", "summary": "summary"}.get(task, "main")


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _require(condition):
    if not condition:
        raise ProviderDispatchPaused("Independent spend authorization unavailable")


@dataclass(frozen=True)
class Authority:
    path: str
    pin: str
    epoch: int


def _limit(values):
    _require(isinstance(values, (tuple, list)) and len(values) == 3 and all(type(n) is int and 0 <= n <= 10**15 for n in values))


def pricing():
    if settings.WEB_WORKSPACE_LIVE_SYNTHETIC_STAGING:
        return digest(["W2", settings.WEB_WORKSPACE_STAGING_MAX_POST_MICROUSD])
    return digest(["standard", settings.OPENAI_BASE_URL, settings.PROVIDER_TEXT_RATES_MICROUSD_PER_MILLION,
                   settings.PROVIDER_IMAGE_MAX_POST_MICROUSD])


def _validate(plan):
    dynamic = "policies" in plan
    table = "policies" if dynamic else "operations"
    _require(set(plan) == {"series", "pricing", "total", table})
    if dynamic:
        _require(not settings.WEB_WORKSPACE_LIVE_SYNTHETIC_STAGING and plan[table])
    for key in ("series", "pricing"):
        _require(re.fullmatch("[0-9a-f]{64}", plan[key]))
    _limit(plan["total"])
    wires = set()
    for op, row in plan[table].items():
        if dynamic:
            _require(op in _POLICIES and set(row) == {"limit", "stages"})
        else:
            _require(re.fullmatch("[0-9a-f]{64}", op) and set(row) in (
                {"limit", "stages"}, {"limit", "stages", "wires"}))
        _limit(row["limit"])
        for wire, name in row.get("wires", {}).items():
            _require(re.fullmatch("[0-9a-f]{64}", wire) and wire not in wires and name in row["stages"])
            wires.add(wire)
        for name, spec in row["stages"].items():
            _require(re.fullmatch("[a-zA-Z0-9_.-]{1,128}", name))
            _require(isinstance(spec, (tuple, list)) and len(spec) == 4)
            kind, model, attempts, ceiling = spec
            _require(kind in ("text", "image") and re.fullmatch("[a-zA-Z0-9_.-]{1,120}", model))
            _limit([attempts, ceiling, attempts * ceiling])
            _require(attempts and ceiling)


def _head(db):
    # Small, bounded campaigns. Verify the complete history on every transition.
    plan = db.execute("SELECT manifest, instance FROM campaign").fetchone()
    events = list(db.execute("SELECT seq, entry FROM events ORDER BY seq"))
    return digest([_PROTOCOL, plan, events])


def _anchor(path):
    return Path(path + ".head")


def _publish(db, path, *, initial=False):
    # Write ahead of COMMIT while holding the SQLite writer lock. An interrupted
    # pair closes the authority until an offline audit. Never repair on open.
    with _anchor(path).open("xb" if initial else "r+b") as output:
        output.write(_head(db).encode())
        output.flush()
        os.fsync(output.fileno())


def provision(path, plan):
    """Offline only. Create an entirely new, owner-approved series once."""
    _validate(plan)
    path = str(Path(path).resolve())
    instance = os.urandom(32).hex()
    Path(path).touch(mode=0o600, exist_ok=False)
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA synchronous=FULL")
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE campaign(manifest TEXT NOT NULL, instance TEXT NOT NULL)")
        db.execute("CREATE TABLE events(seq INTEGER PRIMARY KEY, entry TEXT NOT NULL)")
        db.execute("INSERT INTO campaign VALUES (?, ?)", (json.dumps(plan, sort_keys=True), instance))
        _publish(db, path, initial=True)
        db.commit()
    return Authority(path, digest([_PROTOCOL, plan, instance]), 1)


def _load(db, auth):
    _require(_anchor(auth.path).read_bytes() == _head(db).encode())
    raw, instance = db.execute("SELECT manifest, instance FROM campaign").fetchone()
    plan = json.loads(raw)
    _require(digest([_PROTOCOL, plan, instance]) == auth.pin)
    epoch, calls = 1, {}
    for entry, in db.execute("SELECT entry FROM events ORDER BY seq"):
        event = json.loads(entry)
        if event["state"] == "reconciled":
            epoch += 1
        if event["call"]:
            calls.setdefault(event["call"], {}).update(event)
    _require(epoch == auth.epoch)
    return plan, calls


def _transaction(auth, transition, *args):
    try:
        _require(Path(auth.path).is_absolute() and auth.pin and type(auth.epoch) is int)
        with closing(sqlite3.connect(Path(auth.path).as_uri() + "?mode=rw", uri=True, timeout=2)) as db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            try:
                plan, calls = _load(db, auth)
            except ProviderDispatchPaused:
                raise ProviderJournalUnavailable("Independent spend record unverified") from None
            event = transition(plan, calls, *args)
            if event is not None:
                db.execute("INSERT INTO events(entry) VALUES (?)", (json.dumps(event, sort_keys=True),))
                _publish(db, auth.path)
                db.commit()
            return calls
    except (sqlite3.Error, OSError, ValueError, TypeError, KeyError, IndexError):
        raise ProviderJournalUnavailable("Independent spend record unconfirmed") from None


def inspect(auth):
    return _transaction(auth, lambda plan, calls: None)


async def queue_ready(operation):
    """Check independent history before claiming. Reservation repeats the stage fence."""
    auth = Authority(settings.PROVIDER_JOURNAL_PATH, settings.PROVIDER_JOURNAL_PIN,
                     settings.PROVIDER_RECOVERY_EPOCH)

    def verify(plan, calls):
        _require("workspace" in plan.get("policies", {}) and plan["pricing"] == pricing())
        if any(r["operation"] == operation or r["state"] == "unknown" for r in calls.values()):
            raise ProviderSpendUnknown("Unresolved or previously dispatched operation")
        if any(r["state"] in _PENDING for r in calls.values()):
            raise _Busy()

    try:
        await asyncio.to_thread(_transaction, auth, verify)
    except _Busy:
        return False
    return True


async def slot_busy():
    """Advisory Web preclaim check. Never a dispatch permit or a release."""
    if not settings.PROVIDER_JOURNAL_PATH or settings.WEB_WORKSPACE_LIVE_SYNTHETIC_STAGING:
        return False

    def probe(plan, calls):
        if "policies" in plan and any(r["state"] in {"reserved", "dispatching"} for r in calls.values()):
            raise _Busy()

    auth = Authority(settings.PROVIDER_JOURNAL_PATH, settings.PROVIDER_JOURNAL_PIN,
                     settings.PROVIDER_RECOVERY_EPOCH)
    try:
        await asyncio.to_thread(_transaction, auth, probe)
    except _Busy:
        return True
    except ProviderDispatchPaused:
        # Keep the actual authorization decision in the transport. Local
        # operations with no provider call may still be available.
        pass
    return False


def _within(limit, rows, kind, amount, count=1):
    if (sum(row["kind"] == kind for row in rows) + count > limit[0 if kind == "text" else 1]
            or sum(row["maximum"] for row in rows) + amount > limit[2]):
        raise ProviderBudgetExhausted("Independent spend limit exhausted")


def _reserve(plan, calls, entry):
    _require(entry["call"] not in calls)
    _require(plan["pricing"] == pricing())
    op, name = entry["operation"], entry["stage"]
    if "policies" in plan:
        _require(not settings.WEB_WORKSPACE_LIVE_SYNTHETIC_STAGING and op is None and entry.get("runtime"))
        policy, op, binding, images = entry.pop("runtime")
        entry.update(policy=policy, operation=op, binding=binding)
        rule = plan["policies"][policy]
        if name == "brief" and images:
            # Do not buy a brief for variants missing from the approved plan.
            slots = [rule["stages"][key] for key in ("image", "image.2", "image.3")[:images]]
            _require(all(slot[0] == "image" and slot[1] == settings.DEFAULT_IMAGE_MODEL
                         and 0 < settings.PROVIDER_IMAGE_MAX_POST_MICROUSD.get(slot[1], 0) <= slot[3]
                         for slot in slots))
            cost = rule["stages"][name][3] + sum(slot[3] for slot in slots)
            prior = [r for r in calls.values() if r["operation"] == op]
            for limits, rows in ((rule["limit"], prior), (plan["total"], calls.values())):
                _within(limits, rows, "image", cost, images)
        if "variant" in entry:
            entry["stage"] = name = entry.pop("variant")
        first_only = entry.pop("first_attempt_only", False)
        for row in calls.values():
            if row["operation"] == op:
                if first_only and row["stage"] == name:
                    raise ProviderSpendUnknown("Workspace stage already reserved")
                _require((row["policy"], row["binding"]) == (policy, binding))
            if row["state"] in _PENDING:
                if row["state"] == "unknown" or row["operation"] == op:
                    raise ProviderSpendUnknown("Unresolved independent spend")
                raise _Busy()
    else:
        _require(not any(r["state"] in _PENDING for r in calls.values()))
        entry.pop("runtime", None)
        entry.pop("variant", None)
        if op is None:
            op, = [key for key, row in plan["operations"].items()
                   if row.get("wires", {}).get(entry["wire"]) == name]
            entry["operation"] = op
        rule = plan["operations"][op]
        if entry["native"] or "wires" in rule:
            approval = entry.get("template", entry["wire"])
            _require(rule.get("wires", {}).get(approval) == name)
        if "template" in entry:
            parent = calls[entry["parent"]]
            _require(entry["native"] and parent["native"] and parent["operation"] == op
                     and parent["state"] == "confirmed" and parent["epoch"] == entry["epoch"]
                     and (parent["stage"], name) in {("facts", "answer"), ("brief", "image")})
    entry["replay"] = digest([op, name])
    kind, model, attempts, maximum = rule["stages"][name]
    _require((kind, model) == (entry["kind"], entry["model"]) and 0 < entry["maximum"] <= maximum)
    entry["maximum"] = maximum
    prior = [r for r in calls.values() if r["operation"] == op]
    previous = [r for r in prior if r["stage"] == name]
    _require(len(previous) < attempts)
    if previous:
        _require(previous[-1]["state"] == "refused" and previous[-1]["wire"] == entry["wire"])
    _within(plan["total"], calls.values(), kind, entry["maximum"])
    _within(rule["limit"], prior, kind, entry["maximum"])
    return dict(entry, attempt=len(previous) + 1, state="reserved")


def _advance(plan, calls, call, state, receipt=None):
    old = calls[call]["state"]
    if state == old and state in {"confirmed", "refused", "unknown"}:
        _require(receipt == calls[call]["receipt"])
        return None
    _require((old == "reserved" and state == "dispatching") or
             (old == "dispatching" and state in {"confirmed", "refused", "unknown"}))
    return dict(call=call, state=state, receipt=receipt)


def reconcile(auth, call, evidence_sha256):
    """Offline, with all senders fenced. Retire a hold at its FULL ceiling."""
    def retire(plan, calls):
        _require(call is None or call in calls)
        pending = [key for key, row in calls.items() if row["state"] in _PENDING]
        _require(pending == ([call] if call else []) and re.fullmatch("[a-f0-9]{64}", evidence_sha256))
        return dict(call=call, state="reconciled", evidence=evidence_sha256, new_epoch=auth.epoch + 1)

    _transaction(auth, retire)
    return Authority(auth.path, auth.pin, auth.epoch + 1)


@dataclass(frozen=True)
class Ticket:
    authority: Authority
    call: str
    price: object | None
    model: str
    output_limit: int
    input_limit: int

    async def lost(self):
        try:
            await self.finish(None, False)
        except ProviderDispatchPaused:
            # DISPATCHING remains a global hold. Preserve the transport
            # exception and run the original SQL / telemetry finalizers.
            pass

    async def finish(self, response, valid):
        state, receipt = "unknown", None
        if response is not None:
            receipt = digest([response.status_code, response.headers.get("x-request-id"),
                              hashlib.sha256(response.content).hexdigest()])
            if valid and response.is_success:
                data = response.json()
                if self.price is not None:
                    from app.llm.monetary_guard import _observed_charge

                    amount = _observed_charge(self.price, response.status_code, data, True)
                    if amount is not None and 0 < amount <= self.price.max_microusd:
                        state = "confirmed"
                elif not self.output_limit:
                    state = "confirmed"  # image envelope already checked
                elif data.get("model", self.model) == self.model:
                    usage = data.get("usage")
                    if isinstance(usage, dict) and all(
                        type(usage.get(k)) is int and 0 < usage[k] <= bound
                        for k, bound in (("input_tokens", self.input_limit), ("output_tokens", self.output_limit))
                    ):
                        state = "confirmed"
            elif confirmed_refusal(response):
                state = "refused"
        await asyncio.to_thread(_transaction, self.authority, _advance, self.call, state, receipt)


async def standard(call, kind, payload, name):
    from app.llm import monetary_guard

    if not settings.PROVIDER_JOURNAL_PATH:
        raise ProviderJournalUnavailable("Missing independent spend authority")
    _require(payload)
    price = monetary_guard._new_reservation(call, kind, payload)
    return await begin(call, kind, payload, name, price.max_microusd, price=price)


async def begin(call, kind, payload, name, maximum, *, source=None, token=None, price=None, input_limit=0, continuation=None):
    auth = Authority(settings.PROVIDER_JOURNAL_PATH, settings.PROVIDER_JOURNAL_PIN,
                     settings.PROVIDER_RECOVERY_EPOCH)
    wire = digest(payload)
    entry = dict(operation=source, stage=name, kind=kind, model=payload["model"], maximum=maximum,
                 native=has_native_admission(),
                 call=call, epoch=auth.epoch, wire=wire,
                 reservation=token or call)
    expected = source
    if price is not None and source is None and not settings.WEB_WORKSPACE_LIVE_SYNTHETIC_STAGING:
        identity = _runtime.get()
        if has_workspace_admission():
            expected = await check_provider_admission()
            if isinstance(expected, RuntimeIdentity):
                identity = expected
            elif not identity or identity.policy != "mentor":
                identity = None
        entry["runtime"] = identity
        if isinstance(identity, QueuedIdentity):
            entry["first_attempt_only"] = True
        if kind == "image" and _stage.get() in {"image.2", "image.3"}:
            entry["variant"] = _stage.get()
    if continuation is not None:
        entry["template"], entry["parent"] = continuation
    deadline = time.monotonic() + _WAIT_SECONDS
    interval = 0.05
    while True:
        try:
            await asyncio.to_thread(_transaction, auth, _reserve, entry.copy())
            break
        except _Busy:
            # Retry only an uncommitted reservation. Never displace a pending call.
            await asyncio.sleep(interval)
            interval = min(0.5, 2 * interval)
            current = await check_provider_admission()
            if expected is not None:
                _require(expected == current)
            if time.monotonic() >= deadline:
                raise ProviderBusy("Dispatch slot still occupied") from None
    current = await check_provider_admission()
    if expected is not None:
        _require(expected == current)
    await asyncio.to_thread(_transaction, auth, _advance, call, "dispatching")
    # A slow fsync must not make the pre-reservation stop/rights check final.
    current = await check_provider_admission()
    if expected is not None:
        _require(expected == current)
    return Ticket(auth, call, price, payload["model"], payload.get("max_output_tokens", 0), input_limit)
