"""Synchronous image receipts in the Telegram image identity namespace."""
import asyncio
import hashlib
import uuid
from functools import partial

from app.models import MarketingRun
from app.services.chat_execution_service import fingerprint
from app.services.image_storage import read_image, resolve_telegram_image_path
from app.services.result_commit import fenced_result_write
from app.llm.provider_admission import native_fixture
from app.services.telegram_brand_selection import SelectionUnavailable, selected_brand_provider
from app.telegram_request_identity import IMAGE_WORKFLOW, image_workflow_id
from app.workflows.service import MarketingWorkflowService, WorkflowError, IMAGE_OUTCOME_UNKNOWN


def _verify(actor, manifest, count):
    try:
        ids = manifest["image_ids"]
        digests = manifest["digests"]
        # A damaged receipt must not authorize completion with one file
        # counted twice or with missing fields needed to rebuild the response.
        if (not isinstance(ids, list) or not isinstance(digests, list)
                or len(ids) != count or len(set(ids)) != count
                or any(not isinstance(manifest[k], str) or not manifest[k] for k in ("mode", "preset_id"))):
            raise ValueError
        for image_id, digest in zip(ids, digests, strict=True):
            path = resolve_telegram_image_path(image_id, str(actor))
            if path is None or hashlib.sha256(read_image(path)).hexdigest() != digest:
                raise ValueError
    except (OSError, KeyError, TypeError, ValueError):
        raise WorkflowError(IMAGE_OUTCOME_UNKNOWN) from None


@fenced_result_write
async def _write(db, rid, owner, token, *, manifest=None, status=None):
    async with db.begin():
        row = await db.get(MarketingRun, rid, with_for_update=True, populate_existing=True)
        if (row is None or row.user_id != owner or row.workflow_type != IMAGE_WORKFLOW
                or row.current_step != "direct_image" or row.state_json.get("token") != token):
            raise WorkflowError("request_conflict")
        if row.status == "completed":
            return
        if manifest is not None:
            row.state_json = {**row.state_json, "manifest": manifest}
        if status:
            row.status = status


async def generate(db, orchestrator, actor, payload, brand, reference):
    mark = fingerprint(payload, {"reference": reference, "brand": brand})
    key = payload.request_key
    async with db.begin():
        user = await MarketingWorkflowService._user(db, actor)
        owner = user.id
        rid = image_workflow_id(owner, key)
        row = await db.get(MarketingRun, rid)
        if row is None:
            await MarketingWorkflowService.check_image_admission(db, actor, user, key, reference)
            token = uuid.uuid4().hex
            db.add(MarketingRun(run_id=rid, user_id=owner, workflow_type=IMAGE_WORKFLOW,
                                current_step="direct_image", status="running",
                                input_json={"fingerprint": mark}, state_json={"token": token}))
        else:
            if (row.user_id != owner or row.workflow_type != IMAGE_WORKFLOW or row.current_step != "direct_image"
                    or row.input_json != {"fingerprint": mark}):
                raise WorkflowError("request_conflict")
            token = row.state_json.get("token") if isinstance(row.state_json, dict) else None
            if not isinstance(token, str) or not token:
                raise WorkflowError(IMAGE_OUTCOME_UNKNOWN)
            manifest = row.state_json.get("manifest")
            completed = row.status == "completed"

    write = partial(_write, db, rid, owner, token)
    if row is not None:
        # A lost COMMIT ACK or process death can leave a complete set on disk.
        # Neither an incomplete set nor an empty receipt grants another dispatch.
        await asyncio.to_thread(_verify, actor, manifest, max(1, min(payload.variants, 3)))
        if not completed:
            await write(status="completed")
        return manifest

    try:
        with selected_brand_provider(actor, reference), native_fixture(actor, payload, "image", reference):
            result = await orchestrator.generate(
                platform=payload.platform, use_case=payload.use_case, message=payload.message,
                brand=brand, overlay=payload.overlay, variants=payload.variants,
                user_id=str(actor), request_id=rid, before_last_save=lambda m: write(manifest=m),
            )
    except (asyncio.CancelledError, SelectionUnavailable):
        await write(status="ambiguous")
        raise
    except Exception as exc:
        await write(status="ambiguous")
        raise WorkflowError(IMAGE_OUTCOME_UNKNOWN) from exc
    await write(status="completed")
    return result
