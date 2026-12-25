import asyncio
import copy
import io
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from jsonschema import Draft202012Validator
from PIL import Image, ImageDraw

from app.config import settings
from app.images.template_renderer import TemplateRenderer
from app.services.image_orchestrator import ImageOrchestrator
from app.workflows.executors import InvalidModelOutput, MarketingExecutors
from app.workflows.presentation import delivery_parts, render_artifact
from app.workflows.schemas import CreativeResult, StartRequest
from bot.handlers.workflow import continue_workflow
from tests.workflow_fakes import FakeAnalyzer, FakeImages, FakeModel


def item(step="analysis", artifacts=None):
    return SimpleNamespace(job_id="j" * 32, run_id="a" * 32, step=step,
        snapshot={"telegram_id": 123, "competitor_url": "https://example.com", "product": "Курс фотографии",
                  "audience": "Начинающие", "goal": "Заявки", "brand": {}, "captured_at": "2026-09-08T12:00:00+00:00"},
        artifacts=artifacts or {})


@pytest.mark.parametrize("defect, wire_valid", [
    ("unknown_evidence", False), ("unknown_output", False), ("missing_evidence", False),
    ("bad_lineage", False), ("business_observation", False), ("nul", True),
])
def test_untrusted_model_references_never_become_saved_evidence(defect, wire_valid):
    async def run():
        model = FakeModel()
        async def malformed(**kwargs):
            text, usage = await model(**kwargs)
            result = json.loads(text)
            validator = Draft202012Validator(kwargs["response_format"]["schema"])
            assert validator.is_valid(result)
            claim = result["claims"][0]
            if defect == "unknown_evidence":
                claim["evidence_ids"] = ["invented"]
            elif defect == "unknown_output":
                claim["output_name"] = "observed_positioning"
            elif defect == "missing_evidence":
                claim["evidence_ids"] = []
            elif defect == "business_observation":
                claim["kind"] = "OBSERVATION"
                claim["evidence_ids"] = [f"evd_{item().run_id}_business"]
            elif defect == "nul":
                result["assumptions"] = ["bad\x00text"]
            else:
                claim["parent_claim_ids"] = ["invented"]
            assert validator.is_valid(result) == wire_valid
            return json.dumps(result), usage
        executors = MarketingExecutors(model_call=malformed, analyzer=FakeAnalyzer(), images=FakeImages())
        with pytest.raises(InvalidModelOutput) as caught:
            await executors.execute(item())
        if defect == "business_observation":
            assert str(caught.value.__cause__) == "A page observation needs page evidence"
    asyncio.run(run())


@pytest.mark.parametrize("kind, source_classes, wire_valid", [
    ("OBSERVATION", {"EXTERNAL_PRIMARY"}, True),
    ("HYPOTHESIS", {"FIRST_PARTY"}, True),
    ("OBSERVATION", {"EXTERNAL_PRIMARY", "FIRST_PARTY"}, False),
])
def test_analysis_provider_separates_page_observations_from_business_hypotheses(kind, source_classes, wire_valid):
    async def run():
        model = FakeModel()

        async def respond(**kwargs):
            text, usage = await model(**kwargs)
            result = json.loads(text)
            sources = json.loads(kwargs["messages"][1]["content"])["input"]["sources"]
            citations = [source["id"] for source in sources if source["source_class"] in source_classes]
            result["claims"][0].update(kind=kind, evidence_ids=citations)
            validator = Draft202012Validator(kwargs["response_format"]["schema"])
            assert validator.is_valid(result) == wire_valid
            return json.dumps(result), usage

        artifact = await MarketingExecutors(model_call=respond, analyzer=FakeAnalyzer()).execute(item())
        by_id = {entry["id"]: entry["source_class"] for entry in artifact["evidence"]}
        claim = artifact["result"]["claims"][0]
        assert claim["kind"] == kind
        assert {by_id[eid] for eid in claim["evidence_ids"]} == source_classes

    asyncio.run(run())


def test_confidence_and_lineage_are_inherited_and_creative_uses_snapshot(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "IMAGE_STORAGE_PATH", str(tmp_path))
    async def run():
        model, images = FakeModel(), FakeImages()
        executors = MarketingExecutors(model_call=model, analyzer=FakeAnalyzer(), images=images)
        analysis = await executors.execute(item())
        async def overconfident(**kwargs):
            text, usage = await model(**kwargs)
            data = json.loads(text)
            data["claims"][0]["confidence"] = "MEDIUM"
            return json.dumps(data), usage
        executors.model_call = overconfident
        creative = await executors.execute(item("creative", {"analysis": analysis}))
        assert creative["result"]["claims"][0]["confidence"] == "LOW"
        assert creative["result"]["claims"][0]["parent_claim_ids"] == analysis["claim_ids"]
        assert images.calls[0]["brand"]["product_description"] == item().snapshot["product"]
        assert images.calls[0]["render_overlay"] is True
        for end in (14, 61):
            invalid = copy.deepcopy(creative["result"])
            invalid["scenes"][-1]["end_seconds"] = end
            with pytest.raises(ValueError): CreativeResult.model_validate(invalid)
    asyncio.run(run())


def test_continuation_callback_uses_pressing_user(monkeypatch):
    from bot import backend
    call = AsyncMock(return_value={"run_id": "a" * 32, "status": "queued"})
    monkeypatch.setattr(backend, "request", call)
    message = SimpleNamespace(from_user=SimpleNamespace(id=999), chat=SimpleNamespace(type="private"), answer=AsyncMock())
    callback = SimpleNamespace(from_user=SimpleNamespace(id=123), message=message,
                               data="mvp:" + "a" * 32 + ":creative", answer=AsyncMock())
    asyncio.run(continue_workflow(callback))
    assert call.call_args.args == ("POST", "/workflows/" + "a" * 32 + "/continue", 123)


def test_large_artifact_is_delivered_without_truncation():
    async def run():
        artifact = await MarketingExecutors(model_call=FakeModel(), analyzer=FakeAnalyzer()).execute(item())
        artifact["result"]["practical_brief"] = "Тест 🚀\n" * 1500
        parts = delivery_parts(artifact)
        assert "".join(p["text"] for p in parts) == render_artifact(artifact)
        assert all(len(p["text"].encode("utf-16-le")) // 2 <= 3500 for p in parts)
        assert len(parts[-1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"].encode()) <= 64
    asyncio.run(run())


@pytest.mark.parametrize("bad", ["\x00", "\ud800"])
def test_business_input_rejects_non_postgres_text(bad):
    with pytest.raises(ValueError):
        StartRequest(request_key="test", competitor_url="https://example.com", product=bad)


@pytest.mark.parametrize("layout", ["center", "left", "bottom"])
def test_banner_preserves_copy_and_fits_cyrillic_inside_image(monkeypatch, tmp_path, layout):
    monkeypatch.setattr(settings, "IMAGE_STORAGE_PATH", str(tmp_path))
    overlay = {"headline": "Выберите практический курс фотографии и начните уверенно снимать портреты для своих первых клиентов",
               "cta": "Посмотреть подробную программу и выбрать удобное время"}
    calls = []
    original = ImageDraw.ImageDraw.text
    def record(draw, xy, text, **kwargs):
        bbox = draw.textbbox(xy, text, font=kwargs["font"])
        assert min(bbox[:2]) >= 0 and bbox[2] < 1280 and bbox[3] < 720
        calls.append(text)
        return original(draw, xy, text, **kwargs)
    monkeypatch.setattr(ImageDraw.ImageDraw, "text", record)
    async def run():
        orchestrator = ImageOrchestrator()
        orchestrator.brief_agent.run = AsyncMock(return_value={"mode": "simple", "overlay": {"headline": "Changed"},
                                                             "layout": layout, "palette": ["invalid-color"]})
        background = io.BytesIO()
        Image.new("RGB", (1200, 675), "#456789").save(background, format="PNG")
        orchestrator._get_background = AsyncMock(return_value=background.getvalue())
        result = await orchestrator.generate("telegram", "banner", "banner", {}, overlay, user_id="123", render_overlay=True)
        path = ImageOrchestrator().resolve_image_path(result["image_ids"][0], user_id="123")
        assert Image.open(path).size == (1280, 720) and result["mode"] == "template"
        assert " ".join(calls[::2]) == " ".join(overlay.values())  # Every word, no clipped/changed copy.
    asyncio.run(run())


@pytest.mark.parametrize("step,field", [
    ("analysis", "claims"), ("analysis", "observed_positioning"), ("analysis", "limitations"),
    ("creative", "headline"), ("creative", "claims"), ("creative", "scenes"),
    ("mentor", "principle"), ("mentor", "claims"), ("mentor", "assumptions"),
])
def test_fixed_workflow_rejects_invented_metrics_before_publication(step, field):
    async def run():
        model, images = FakeModel(), AsyncMock()
        async def respond(**kwargs):
            text, usage = await model(**kwargs)
            data = json.loads(text)
            if kwargs["response_format"]["name"] == "marketing_" + step:
                invented = "Гарантируем рост продаж на 87%."
                if field == "claims":
                    data[field][0]["text"] = invented
                elif field == "scenes":
                    data[field][0]["narration"] = invented
                elif isinstance(data[field], list):
                    data[field].append(invented)
                else:
                    data[field] = invented
            return json.dumps(data), usage

        images.generate.return_value = {"image_ids": ["fixture"]}
        executor = MarketingExecutors(model_call=respond, analyzer=FakeAnalyzer(), images=images)
        artifacts = {}
        for previous in ("analysis", "creative", "mentor"):
            if previous == step:
                break
            artifacts[previous] = await executor.execute(item(previous, artifacts))
        images.reset_mock()
        with pytest.raises(InvalidModelOutput):
            await executor.execute(item(step, artifacts))
        images.generate.assert_not_awaited()
        assert len(model.calls) == len(artifacts) + 1

    asyncio.run(run())


@pytest.mark.parametrize("conditional", [False, True])
def test_fixed_workflow_cannot_cite_clipped_numeric_line(conditional):
    async def run():
        model, analyzer = FakeModel(), FakeAnalyzer()
        page = (await analyzer.analyze("https://example.com")).url_summaries[0]
        quote = "Скидка до 20% при заказе товара"
        page.update(title="А" * 500, meta_description="Б" * 800, h1=["В" * 300] * 3)
        prefix = "\n".join([page["title"], page["meta_description"], *page["h1"], ""])
        tail = "\n".join(["Г" * 480] * 9 + [""])
        tail += "Д" * (7000 - len(prefix + tail + quote) - 1) + "\n"
        page["main_text_excerpt"] = tail + quote + (" только по подписке." if conditional else "")
        assert len(page["main_text_excerpt"]) <= 5000
        analyzer.analyze = AsyncMock(return_value=SimpleNamespace(url_summaries=[page]))

        async def respond(**kwargs):
            text, usage = await model(**kwargs)
            data = json.loads(text)
            data["claims"][0].update(text=quote, kind="OBSERVATION")
            return json.dumps(data), usage

        executor = MarketingExecutors(model_call=respond, analyzer=analyzer)
        if conditional:
            with pytest.raises(InvalidModelOutput):
                await executor.execute(item())
        else:
            assert (await executor.execute(item()))["result"]["claims"][0]["text"] == quote
        assert len(model.calls) == 1
    asyncio.run(run())
