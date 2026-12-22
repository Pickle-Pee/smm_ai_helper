# app/services/image_orchestrator.py
from __future__ import annotations

import hashlib
import io
import logging
import re
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Dict, List, Tuple, Optional

from PIL import Image

from app.agents.image_brief_agent import ImageBriefAgent
from app.config import settings
from app.images.presets import resolve_preset
from app.images.template_renderer import TemplateRenderer
from app.llm.provider_admission import check_provider_admission
from app.llm.openai_images import generate_image
from app.services.image_storage import opaque_owner_directory, resolve_telegram_image_path

logger = logging.getLogger(__name__)


def _pick_generation_size(target_w: int, target_h: int) -> str:
    if target_w == target_h:
        return "1024x1024"
    if target_w > target_h:
        return "1536x1024"
    return "1024x1536"


def _parse_size(s: str) -> Tuple[int, int]:
    w, h = s.lower().split("x")
    return int(w), int(h)


def _resize_to_target(image_bytes: bytes, target_size: str) -> bytes:
    target_w, target_h = _parse_size(target_size)
    img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    resized = img.resize((target_w, target_h), Image.LANCZOS)

    out = io.BytesIO()
    resized.save(out, format="PNG")
    return out.getvalue()


class ImageOrchestrator:
    def __init__(self) -> None:
        self.brief_agent = ImageBriefAgent()
        self.renderer = TemplateRenderer()
        self.image_index: Dict[str, Path] = {}

    def _resize_cover(self, image_bytes: bytes, target_size: Tuple[int, int]) -> bytes:
        tw, th = target_size
        img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
        w, h = img.size

        # cover scale
        scale = max(tw / w, th / h)
        nw, nh = int(w * scale), int(h * scale)
        img = img.resize((nw, nh), Image.LANCZOS)

        # center crop
        left = max((nw - tw) // 2, 0)
        top = max((nh - th) // 2, 0)
        img = img.crop((left, top, left + tw, top + th))

        out = io.BytesIO()
        img.save(out, format="PNG")
        return out.getvalue()

    def _save_image(self, image_bytes: bytes, user_id: str, *, image_id: str | None = None) -> str:
        """
        Сохраняет png на диск и возвращает image_id.
        """
        image_id = image_id or uuid.uuid4().hex
        owner = user_id.removeprefix("tg:")
        if not owner.isascii() or not owner.isdecimal():
            owner = opaque_owner_directory(user_id)
        base_path = Path(settings.IMAGE_STORAGE_PATH) / owner
        base_path.mkdir(parents=True, exist_ok=True)

        image_path = base_path / f"{image_id}.png"
        with image_path.open("xb") as stream:
            stream.write(image_bytes)

        # индекс для быстрого доступа
        self.image_index[image_id] = image_path
        return image_id

    def resolve_image_path(self, image_id: str, *, user_id: str | None = None) -> Optional[Path]:
        """
        Возвращает путь к image_id.png, если файл существует.
        """
        if not re.fullmatch(r"[0-9a-f]{32}", image_id):
            return None
        if user_id is not None:
            return resolve_telegram_image_path(image_id, user_id)
        p = self.image_index.get(image_id)
        if p and p.exists():
            return p

        base_path = Path(settings.IMAGE_STORAGE_PATH)
        # фолбэк: ищем по диску
        for path in base_path.rglob(f"{image_id}.png"):
            self.image_index[image_id] = path
            return path

        return None

    @staticmethod
    def resolve_workspace_image_path(image_id: str, *, owner: str) -> Optional[Path]:
        if not re.fullmatch(r"[0-9a-f]{32}", image_id):
            return None
        folder = opaque_owner_directory(owner)
        candidate = Path(settings.IMAGE_STORAGE_PATH) / folder / f"{image_id}.png"
        return candidate if candidate.is_file() else None

    async def _get_background(self, prompt: str, generation_size: str, *, user_id: str) -> bytes:
        await check_provider_admission()
        return await generate_image(
            prompt=prompt,
            size=generation_size,
            model=settings.DEFAULT_IMAGE_MODEL,
            quality=getattr(settings, "DEFAULT_IMAGE_QUALITY", "auto"),
            user=user_id,
        )

    async def generate(
        self,
        platform: str,
        use_case: str,
        message: str,
        brand: Dict[str, Any] | None,
        overlay: Dict[str, str] | None,
        variants: int = 1,
        user_id: str = "anonymous",
        request_id: str | None = None,
        render_overlay: bool = False,
        before_last_save: Callable[[dict], Awaitable[None]] | None = None,
        before_generation: Callable[[], Awaitable[None]] | None = None,
    ) -> Dict[str, Any]:
        await check_provider_admission()
        brief = await self.brief_agent.run(
            platform=platform,
            use_case=use_case,
            message=message,
            brand=brand,
            overlay_text=overlay,
        )

        preset_id, generation_size, target_size = resolve_preset(platform, use_case)

        mode = brief.get("mode", "simple")
        background_prompt = brief.get("background_prompt") or message
        negative_prompt = brief.get("negative_prompt") or ""
        overlay_data = brief.get("overlay") or overlay or {}
        layout = brief.get("layout") or "center"
        palette = brief.get("palette") or []
        confidence = brief.get("confidence") or "medium"
        if render_overlay:
            # Workflow-approved copy is authoritative and rendered locally in full.
            mode, overlay_data = "template", overlay or {}

        prompt = background_prompt
        if negative_prompt:
            prompt = f"{prompt}\nNegative prompt: {negative_prompt}"

        image_ids: List[str] = []
        digests = []
        max_variants = max(1, min(int(variants or 1), 3))

        if before_generation is not None:
            await before_generation()
        for _ in range(max_variants):
            if mode == "simple":
                bg = await self._get_background(prompt, generation_size, user_id=user_id)
                image_bytes = self._resize_cover(bg, target_size)

            elif mode == "template" or confidence == "low":
                # Low-confidence hybrid already displays the template fallback.
                bg = await self._get_background(prompt, generation_size, user_id=user_id)
                bg = self._resize_cover(bg, target_size)
                image_bytes = self.renderer.render(bg, overlay_data, layout, palette)

            else:
                hybrid_prompt = f"{prompt}\nText overlay: {overlay_data}"
                bg = await self._get_background(hybrid_prompt, generation_size, user_id=user_id)
                image_bytes = self._resize_cover(bg, target_size)

            if before_last_save is None:
                image_ids.append(self._save_image(image_bytes, user_id))
                continue

            # Commit the manifest before the final file can become readable.
            # No extra PNG copies. A partial set can never authorize a retry.
            image_ids.append(uuid.uuid4().hex)
            digests.append(hashlib.sha256(image_bytes).hexdigest())
            if len(image_ids) == max_variants:
                await before_last_save({"mode": mode, "preset_id": preset_id,
                                        "image_ids": image_ids, "digests": digests})
            self._save_image(image_bytes, user_id, image_id=image_ids[-1])

        logger.info(
            "image_generated",
            extra={"request_id": request_id or "-", "user_id": user_id, "image_mode": mode},
        )

        return {
            "mode": mode,
            "preset_id": preset_id,
            "size": f"{target_size[0]}x{target_size[1]}",
            "image_ids": image_ids,
        }
