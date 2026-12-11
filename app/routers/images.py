from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from app.schemas import ImageGenerateRequest, ImageGenerateResponse
from app.telegram_admission import require_ready_profile
from app.security import require_actor
from app.services.image_orchestrator import ImageOrchestrator
from app.services.image_storage import read_image
from app.services.telegram_brand_selection import SelectedBrandContext, selected_brand_provider


router = APIRouter(prefix="/images", tags=["images"])
image_orchestrator = ImageOrchestrator()


@router.post("/generate", response_model=ImageGenerateResponse)
async def generate_image(
    payload: ImageGenerateRequest, actor: int = Depends(require_actor),
    brand_context: dict | SelectedBrandContext = Depends(require_ready_profile),
):
    selected = brand_context if isinstance(brand_context, SelectedBrandContext) else None
    if selected is not None:
        brand = selected.fields
    else:
        brand = {**brand_context, **(payload.brand or {})} if brand_context else payload.brand
    with selected_brand_provider(actor, selected.reference if selected else None):
        result = await image_orchestrator.generate(
            platform=payload.platform,
            use_case=payload.use_case,
            message=payload.message,
            brand=brand,
            overlay=payload.overlay,
            variants=payload.variants,
            user_id=str(actor),
            request_id=uuid.uuid4().hex,
        )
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
