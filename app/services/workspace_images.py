"""Web adapter for the fixed workflow's durable image artifacts."""
from io import BytesIO

from PIL import Image, UnidentifiedImageError
from sqlalchemy import select

from app.models import MarketingArtifact, MarketingRun, WorkspaceMessage
from app.services.image_orchestrator import ImageOrchestrator
from app.services.image_storage import read_image
from app.services.workspace_execution import SCOPE_KEY
from app.web_security import WebFailure
from app.workflows.queue import RedisWakeups
from app.workflows.service import IMAGE_OUTCOME_UNKNOWN, MarketingWorkflowService
from app.workflows.workspace_image import WORKSPACE_IMAGE, run_id, storage_scope

workflow = MarketingWorkflowService(queue=RedisWakeups())


async def admit(db, message_id, context, payload):
    if context is None:
        return None
    message = await db.get(WorkspaceMessage, message_id)
    return await workflow.enqueue_workspace_image(db, message, context, payload)


async def wake(job_id):
    await workflow.wake_workspace_image(job_id)


async def inspect(db, message):
    run = await db.get(MarketingRun, run_id(message.author_id, message.request_key))
    if run is None:
        return "expired", None
    if (run.user_id != message.author_id or run.workflow_type != WORKSPACE_IMAGE
            or run.input_json.get(SCOPE_KEY) != message.generation_context.get("scope")):
        raise WebFailure(404, "not_found")
    if run.status in {"queued", "running"}:
        return "running", run
    if run.status == "failed":
        if run.error == IMAGE_OUTCOME_UNKNOWN:
            return "ambiguous", run
        if run.error == "web_brand_changed":
            return "blocked", run
        return "failed", run
    if run.status != "completed":
        raise WebFailure(503, "temporarily_unavailable")
    return "completed", run


async def image_ids(db, run):
    artifact = await db.scalar(select(MarketingArtifact).where(
        MarketingArtifact.run_id == run.run_id, MarketingArtifact.artifact_key == "image",
        MarketingArtifact.artifact_type == "web_image_artifact.v1"))
    if artifact is None:
        raise WebFailure(503, "temporarily_unavailable")
    return artifact.payload_json


def artifact_path(message, artifact_id):
    scope = message.generation_context["scope"]
    path = ImageOrchestrator.resolve_workspace_image_path(artifact_id, owner=storage_scope(scope))
    if path is None:
        raise WebFailure(404, "not_found")
    return path


def read_artifact(path):
    """Verify and return the same bounded PNG bytes."""
    try:
        data = read_image(path)
        with Image.open(BytesIO(data), formats=["PNG"]) as image:
            image.verify()
        return data
    except FileNotFoundError:
        raise WebFailure(404, "not_found") from None
    except (UnidentifiedImageError, SyntaxError, ValueError, Image.DecompressionBombError):
        raise WebFailure(503, "result_corrupted") from None
    except OSError:
        raise WebFailure(503, "result_unreadable") from None
