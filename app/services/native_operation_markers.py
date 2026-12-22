"""Native replay fences. Admission callers hold the internal User lock first."""
from datetime import datetime, timedelta
import hmac
import re

from sqlalchemy import delete, func, or_, select, tuple_
from sqlalchemy.dialects.postgresql import insert

from app.config import settings
from app.models import MarketingRun, NativeMarkerKey, NativeOperationMarker as Marker, User
from app.telegram_request_identity import COPILOT_EXECUTION, execution_record_id
from app.marketing_copilot.api_errors import ProviderUnavailable

REJECTED_TYPE = "copilot_admission_rejected.v1"
RECEIPT_TTL = timedelta(days=30)
MARKER_TTL = timedelta(days=365)
BATCH_SIZE = 128


async def utc_now(db):
    # Read the DB clock after acquiring the owner lock. Match the UTC-naive
    # representation used by the existing receipt column.
    return await db.scalar(select(func.timezone("UTC", func.clock_timestamp())))


async def _verified_key(db):
    raw = settings.NATIVE_OPERATION_MARKER_KEY.get_secret_value()
    if not re.fullmatch("[0-9a-fA-F]{64}", raw):
        raise ProviderUnavailable()
    key = bytes.fromhex(raw)
    expected = hmac.digest(key, b"native-marker/verifier/v1", "sha256")
    pinned = await db.get(NativeMarkerKey, 1)
    if pinned is None:
        await db.execute(insert(NativeMarkerKey).values(id=1, verifier=expected).on_conflict_do_nothing())
        pinned = await db.get(NativeMarkerKey, 1)
    if pinned is None or not hmac.compare_digest(pinned.verifier, expected):
        # A wrong key would make every existing identity appear new.
        raise ProviderUnavailable()
    return key


def _tag(key: bytes, rid: str) -> bytes:
    # rid already binds the internal user and operation namespace. It is
    # available even for legacy receipts that never stored a raw request key.
    return hmac.digest(key, b"native-marker/receipt/v1:" + rid.encode("ascii"), "sha256")


async def _active(db, owner, tag, now):
    row = await db.get(Marker, (owner, tag))
    return row is not None and row.expires_at >= now


async def require_unprotected_owner(db, owner):
    # With the flag off we lack the key to match a specific identity. Keep
    # already protected owners closed, including across Telegram lane changes.
    active = select(Marker.tag).where(Marker.owner_id == owner,
        Marker.expires_at >= func.timezone("UTC", func.clock_timestamp())).exists()
    if await db.scalar(select(active)):
        raise ProviderUnavailable()


async def _allow_admission(db, owner):
    await db.scalar(select(func.set_config("brenvio.native_owner", str(owner), True)))


async def blocks_other_lane(db, owner, request_key, *, conversation=None):
    """Preserve live Copilot -> chat delegation but fence delayed updates."""
    if not settings.NATIVE_OPERATION_MARKERS_ENABLED:
        await require_unprotected_owner(db, owner)
        return False
    now = await utc_now(db)
    key = await _verified_key(db)
    await _allow_admission(db, owner)
    if conversation is not None:
        return conversation.created_at < now - RECEIPT_TTL
    rid = execution_record_id(COPILOT_EXECUTION, owner, request_key)
    return await _active(db, owner, _tag(key, rid), now)


async def sweep(db, key, now, requested_id):
    """Transfer legacy protection atomically with bounded global cleanup.

    Skip busy owners rather than racing their admissions or erasure. The
    requested identity is always checked even if the global batch is full.
    """
    expired = select(Marker.owner_id, Marker.tag).join(User).where(Marker.expires_at < now).order_by(
        Marker.expires_at).limit(BATCH_SIZE).with_for_update(of=User, skip_locked=True)
    await db.execute(delete(Marker).where(
        tuple_(Marker.owner_id, Marker.tag).in_(expired)).execution_options(synchronize_session=False))
    due = (MarketingRun.workflow_type.in_((COPILOT_EXECUTION, REJECTED_TYPE)),
           MarketingRun.created_at < now - RECEIPT_TTL)
    batch = select(MarketingRun.run_id).join(User).where(*due).limit(
        BATCH_SIZE).with_for_update(of=User, skip_locked=True)
    rows = await db.execute(delete(MarketingRun).where(
        *due, or_(MarketingRun.run_id == requested_id, MarketingRun.run_id.in_(batch))
    ).returning(MarketingRun.user_id, MarketingRun.run_id, MarketingRun.workflow_type,
                MarketingRun.created_at).execution_options(synchronize_session=False))
    legacy = [
        dict(owner_id=uid, tag=_tag(key, rid), expires_at=created + MARKER_TTL, key_id=1)
        for uid, rid, kind, created in rows
        if kind == COPILOT_EXECUTION and created + MARKER_TTL >= now
    ]
    if legacy:
        await db.execute(insert(Marker).values(legacy).on_conflict_do_nothing())


async def prepare(db, owner, rid):
    """Return admission time, tag and whether a previous admission survives."""
    now = await utc_now(db)
    key = await _verified_key(db)
    await _allow_admission(db, owner)
    await sweep(db, key, now, rid)
    tag = _tag(key, rid)
    return now, tag, await _active(db, owner, tag, now)


async def remember(db, owner, tag, now: datetime):
    # The expiry batch can leave expired rows behind. A revision of a live
    # NEEDS_INPUT claim is also a new admission under the same identity.
    expiry = now + MARKER_TTL
    await db.execute(insert(Marker).values(
        owner_id=owner, tag=tag, expires_at=expiry, key_id=1,
    ).on_conflict_do_update(index_elements=[Marker.owner_id, Marker.tag],
                            set_={"expires_at": func.greatest(Marker.expires_at, expiry)}))


async def forget(db, owner, rid):
    tag = _tag(await _verified_key(db), rid)
    await db.execute(delete(Marker).where(Marker.owner_id == owner, Marker.tag == tag))
