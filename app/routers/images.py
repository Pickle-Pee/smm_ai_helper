from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from app.db import get_session
from app.marketing_copilot.api_errors import CopilotAPIError
from app.services import direct_images
from app.workflows.service import WorkflowError
from app.schemas import ImageGenerateRequest, ImageGenerateResponse
from app.telegram_admission import require_ready_profile
from app.security import require_actor
from app.services.image_orchestrator import ImageOrchestrator
from app.services.image_storage import read_image
from app.services.telegram_brand_selection import SelectedBrandContext, SelectionUnavailable


router = APIRouter(prefix="/images", tags=["images"])
image_orchestrator = ImageOrchestrator()


@router.post("/generate", response_model=ImageGenerateResponse)
async def generate_image(
    payload: ImageGenerateRequest, actor: int = Depends(require_actor),
    db=Depends(get_session),
    brand_context: dict | SelectedBrandContext = Depends(require_ready_profile),
):
    selected = brand_context if isinstance(brand_context, SelectedBrandContext) else None
    if selected is not None:
        brand = selected.fields
    else:
        brand = {**brand_context, **(payload.brand or {})} if brand_context else payload.brand
    try:
        result = await direct_images.generate(db, image_orchestrator, actor, payload, brand,
                                              selected.reference if selected else None)
    except CopilotAPIError as exc:
        raise HTTPException(exc.status, exc.code) from None
    except SelectionUnavailable:
        raise HTTPException(409, "web_brand_context_unavailable") from None
    except WorkflowError as exc:
        raise HTTPException(exc.status, str(exc)) from exc
    images = [{"url": f"/images/{image_id}.png"} for image_id in result["image_ids"]]
    return {
        "status": "done",
        "mode": result["mode"],
        "preset_id": result["preset_id"],
        "images": images,
    }


@router.get("/{image_id}.png")
async def get_image(image_id: str, actor: int = Depends(require_actor)):
    path = image_orchestrator.resolve_image_path(image_id, user_id=str(actor))
    if not path:
        raise HTTPException(status_code=404, detail="Image not found")
    try:
        data = await run_in_threadpool(read_image, path)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Image not found") from None
    except (ValueError, OSError):
        raise HTTPException(status_code=503, detail="Image unavailable") from None
    return Response(data, media_type="image/png", headers={"Cache-Control": "private, no-store"})
