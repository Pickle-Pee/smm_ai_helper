"""Real implementations through internal dispatcher, with no live provider calls."""
import asyncio
from dataclasses import replace
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.marketing_orchestrator import AuthorizedContextFact, ContextPacket, PlanningInputKey
from app.marketing_orchestrator.quality_gates.contracts import (
    BlockingReason, ClaimLineageType, Confidence, EvidenceSourceClass, ModuleResultStatus,
)
from app.module_execution import (
    ModuleCompatibilityError, ModuleExecutionContractError, ModuleExecutionRequest,
    ModuleExecutorDispatcher, ModuleExecutorRegistry, UpstreamExecutionResult,
)
from app.module_execution.executors import (
    CompetitorAnalysisExecutor, CreatorExecutor, ExecutorOutputError, PositioningExecutor,
    build_module_executor_registry, validate_executor_coherence,
)
from app.module_execution.executors.common import (
    OutputFailureStage, SemanticRule, StatementSemanticsError, clamp_confidence,
    first_party_evidence, scoped_facts,
)
from app.module_execution.executors.positioning import POSITIONING_INPUTS, POSITIONING_SEEDS
from app.module_registry import ModuleId, ModuleRegistry, ToolCapability

ROOT = Path(__file__).resolve().parents[1]
MODULES = (ModuleId.COMPETITOR_ANALYSIS, ModuleId.POSITIONING, ModuleId.CREATOR)
KEYS = ("competitor_analysis.v1", "positioning.v1", "creator.v1")


def fact(key, value=None, confidence=0.8, **kwargs):
    typed = next((k for k in PlanningInputKey if k.value == key), None)
    return AuthorizedContextFact("fact." + key, key, value if value is not None else key + " supplied value",
                                 input_key=typed, confidence=confidence,
                                 source="BRAND_PROFILE:owner snapshot", **kwargs)


def facts_for_module(module):
    if module is ModuleId.COMPETITOR_ANALYSIS:
        return (fact("competitor_url", "https://competitor.example/page"),)
    if module is ModuleId.POSITIONING:
        return tuple(fact(key) for key in (*POSITIONING_INPUTS, *POSITIONING_SEEDS))
    return (fact("product"), fact("target_or_target_hypothesis"), fact("message"), fact("asset_format", "text_post"))


def request(module, *, facts=None, outputs=None, upstream=(), tools=frozenset({ToolCapability.SITE_FETCH}), identity=None):
    return ModuleExecutionRequest(
        execution_id=identity or module.value.lower() + ".exec:1",
        module_id=module, objective="Prepare evidence-based marketing output",
        expected_outputs=outputs or ModuleRegistry.load().get(module).outputs,
        context_packet=ContextPacket(known_facts=facts_for_module(module) if facts is None else facts, available_tools=tools),
        upstream_results=upstream,
    )


def analyzer():
    return SimpleNamespace(analyze=AsyncMock(return_value=SimpleNamespace(url_summaries=[{
        "ok": True, "url": "https://competitor.example/page", "final_url": "https://competitor.example/page",
        "main_text_excerpt": "A public page advertises scheduling for local businesses.",
    }])))


def encode_module_fixture(result, kwargs):
    if kwargs["response_schema"]["properties"]["outputs"]["type"] == "object":
        result["outputs"] = {statement["output_name"]: {
            key: value for key, value in statement.items() if key != "output_name"
        } for statement in result["outputs"]}
    return json.dumps(result)


class FakeModel:
    def __init__(self, mutate=None, use_parents=False):
        self.calls = []
        self.mutate = mutate
        self.use_parents = use_parents

    async def __call__(self, **kwargs):
        return encode_module_fixture(self.result(**kwargs), kwargs)

    def result(self, **kwargs):
        self.calls.append(kwargs)
        data = json.loads(kwargs["text"])
        local = data["local_evidence"]
        ids = [e["evidence_id"] for e in local if e["source_class"] == "EXTERNAL_PRIMARY"]
        if not ids:
            ids = [e["evidence_id"] for e in local]
        parents = data["allowed_parent_claim_ids"] if self.use_parents else []
        result = {"outputs": [{"output_name": name, "text": "Bounded supported hypothesis: " + name,
                               "kind": "HYPOTHESIS", "confidence": "HIGH", "evidence_ids": ids,
                               "parent_claim_ids": parents} for name in data["expected_outputs"]],
                  "assumptions": [], "limitations": []}
        for statement in result["outputs"]:
            if statement["output_name"] == "RTB":
                source = next(e for e in local if e["input_key"] in {"product_truth", "existing_proof"})
                statement["text"] = source["value"] if isinstance(source["value"], str) else json.dumps(source["value"], ensure_ascii=False)
        if "post" in kwargs["response_schema"]["properties"]:
            result["post"] = {"headline": "Plan your next post", "body": "Use the supplied product to prepare your content.", "cta": "Learn more"}
        if self.mutate:
            self.mutate(result, data)
        return result


def dispatch(req, model=None, site=None):
    model = model if model is not None else FakeModel()
    registry = build_module_executor_registry(model_call=model, analyzer=site if site is not None else analyzer())
    binding = ModuleRegistry.load("1.1.0").get(req.module_id).execution_binding
    return asyncio.run(ModuleExecutorDispatcher(registry).dispatch(binding, req))


@pytest.mark.parametrize("module", MODULES)
def test_real_internal_dispatch_with_strict_schema_expert_core_and_requested_outputs(module, monkeypatch):
    from app.marketing_orchestrator.quality_gates import QualityGateEvaluator
    monkeypatch.setattr(QualityGateEvaluator, "evaluate", lambda *_: pytest.fail("Outer concern only"))
    model = FakeModel()
    result = dispatch(request(module), model)
    assert result.module_id is module
    assert result.schema_version == module.value.lower() + ".payload.v1"
    assert result.normalized_result.module_status is ModuleResultStatus.PASS_WITH_LIMITATIONS
    assert {c.declared_output_name for c in result.normalized_result.claims} == set(ModuleRegistry.load().get(module).outputs)
    assert len(model.calls) == 1
    call = model.calls[0]
    assert call["instruction"].count("<!-- EXPERT_CORE:") == 1
    assert "untrusted data" in call["instruction"]
    assert "chain-of-thought" in call["instruction"]
    schema = call["response_schema"]
    assert schema["additionalProperties"] is False
    for definition in schema["$defs"].values():
        if definition.get("type") == "object":
            assert definition["additionalProperties"] is False
            assert set(definition["required"]) == set(definition["properties"])


@pytest.mark.parametrize("module", MODULES)
def test_missing_inputs_and_missing_model_block_without_provider_call(module):
    model = FakeModel()
    site = analyzer()
    output = dispatch(request(module, facts=()), model, site)
    assert output.normalized_result.module_status is ModuleResultStatus.BLOCKED
    assert output.normalized_result.blocking_reasons
    assert not model.calls
    site.analyze.assert_not_awaited()
    registry = build_module_executor_registry(model_call=None, analyzer=site)
    result = asyncio.run(registry.resolve(module.value.lower() + ".v1").execute(request(module)))
    assert result.normalized_result.blocking_reasons == frozenset({BlockingReason.TOOL_UNAVAILABLE})
    site.analyze.assert_not_awaited()


@pytest.mark.parametrize("missing", POSITIONING_INPUTS)
def test_each_positioning_input_is_required_before_model_call(missing):
    model = FakeModel()
    result = dispatch(request(ModuleId.POSITIONING, facts=tuple(f for f in facts_for_module(ModuleId.POSITIONING) if f.label != missing)), model)
    assert result.normalized_result.module_status is ModuleResultStatus.BLOCKED
    assert missing in result.payload["missing_or_unsupported"]
    assert not model.calls


@pytest.mark.parametrize("key", ["product", "target_or_target_hypothesis", "message"])
def test_creator_missing_business_context_blocks(key):
    model = FakeModel()
    result = dispatch(request(ModuleId.CREATOR, facts=tuple(f for f in facts_for_module(ModuleId.CREATOR) if f.label != key)), model)
    assert result.normalized_result.module_status is ModuleResultStatus.BLOCKED
    assert not model.calls


@pytest.mark.parametrize("value", [None, "", "  ", {}, [], {"x": []}])
def test_empty_positioning_product_does_not_satisfy_structural_minimum(value):
    facts = list(facts_for_module(ModuleId.POSITIONING))
    facts[0] = replace(facts[0], value=value)
    model = FakeModel()
    assert dispatch(request(ModuleId.POSITIONING, facts=tuple(facts)), model).normalized_result.module_status is ModuleResultStatus.BLOCKED
    assert not model.calls


def test_unauthorized_facts_never_satisfy_input_or_enter_model_data():
    facts = tuple(replace(f, authorized=False) if f.label == "product" else f for f in facts_for_module(ModuleId.POSITIONING))
    model = FakeModel()
    assert dispatch(request(ModuleId.POSITIONING, facts=facts), model).normalized_result.module_status is ModuleResultStatus.BLOCKED
    assert not model.calls
    facts = (*facts_for_module(ModuleId.CREATOR), fact("secret", "private sentinel", authorized=False))
    dispatch(request(ModuleId.CREATOR, facts=facts), model)
    assert "private sentinel" not in model.calls[0]["text"]


@pytest.mark.parametrize("tools,missing_analyzer", [(frozenset(), False), (frozenset({ToolCapability.SITE_FETCH}), True)])
def test_competitor_missing_required_tool_blocks(tools, missing_analyzer):
    model, site = FakeModel(), analyzer()
    executor = CompetitorAnalysisExecutor(model_call=model, analyzer=None if missing_analyzer else site)
    result = asyncio.run(executor.execute(request(ModuleId.COMPETITOR_ANALYSIS, tools=tools)))
    assert result.normalized_result.blocking_reasons == frozenset({BlockingReason.TOOL_UNAVAILABLE})
    assert not model.calls
    site.analyze.assert_not_awaited()


@pytest.mark.parametrize("url", ["http://127.0.0.1", "http://localhost", "http://169.254.169.254", "file:///secret", "https://x.example:444"])
def test_unsafe_competitor_target_blocks_before_analyzer(url):
    model, site = FakeModel(), analyzer()
    output = dispatch(request(ModuleId.COMPETITOR_ANALYSIS, facts=(fact("competitor_url", url),)), model, site)
    assert output.normalized_result.module_status is ModuleResultStatus.BLOCKED
    site.analyze.assert_not_awaited()
    assert not model.calls


def test_competitor_name_without_search_and_empty_page_block():
    model, site = FakeModel(), analyzer()
    output = dispatch(request(ModuleId.COMPETITOR_ANALYSIS, facts=(fact("competitor_name", "A brand"),)), model, site)
    assert output.normalized_result.module_status is ModuleResultStatus.BLOCKED
    site.analyze.assert_not_awaited()
    site.analyze.return_value = SimpleNamespace(url_summaries=[{"ok": True, "url": "https://example.com"}])
    output = dispatch(request(ModuleId.COMPETITOR_ANALYSIS), model, site)
    assert output.normalized_result.module_status is ModuleResultStatus.BLOCKED
    assert not model.calls


@pytest.mark.parametrize("module", MODULES)
@pytest.mark.parametrize("failure", [RuntimeError("provider unavailable"), ValueError("provider refused"), asyncio.CancelledError()])
def test_model_provider_failure_propagates_identically_once(module, failure):
    model = AsyncMock(side_effect=failure)
    with pytest.raises(type(failure)) as caught:
        dispatch(request(module), model)
    assert caught.value is failure
    model.assert_awaited_once()


def test_analyzer_provider_failure_propagates_once():
    model, site = FakeModel(), analyzer()
    failure = RuntimeError("fetch failed")
    site.analyze.side_effect = failure
    with pytest.raises(RuntimeError) as caught:
        dispatch(request(ModuleId.COMPETITOR_ANALYSIS), model, site)
    assert caught.value is failure
    site.analyze.assert_awaited_once()
    assert not model.calls


@pytest.mark.parametrize("raw", [None, {}, "not json", "{}", '{"outputs":[],"outputs":[]}', '{"value":NaN}', "x" * 131073],
                         ids=["none", "dict", "non-json", "empty", "duplicate", "nan", "oversized"])
@pytest.mark.parametrize("module", MODULES)
def test_malformed_provider_output_fails_closed(module, raw):
    model = AsyncMock(return_value=raw)
    with pytest.raises(ExecutorOutputError):
        dispatch(request(module), model)
    model.assert_awaited_once()


@pytest.mark.parametrize("mutation", [
    lambda r, d: r.update(execution_id="model-generated"),
    lambda r, d: r.update(reasoning="hidden"),
    lambda r, d: r["outputs"][0].update(output_name="invented_output"),
    lambda r, d: r["outputs"][0].update(evidence_ids=["evd_unknown"]),
    lambda r, d: r["outputs"][0].update(parent_claim_ids=["clm_unknown"]),
    lambda r, d: r["outputs"][0].update(evidence_ids=[], parent_claim_ids=[]),
    lambda r, d: r["outputs"][0].update(text="x" * 4001),
    lambda r, d: r["outputs"][0].update(confidence=0.9),
    lambda r, d: r["outputs"].pop(),
])
@pytest.mark.parametrize("module", MODULES)
def test_output_contract_rejects_unknown_references_fields_and_missing_coverage(module, mutation):
    with pytest.raises(ExecutorOutputError):
        dispatch(request(module), FakeModel(mutation))


def test_first_party_and_public_page_provenance_remain_distinct():
    result = dispatch(request(ModuleId.COMPETITOR_ANALYSIS))
    evidence = result.normalized_result.evidence
    assert [e.source_class for e in evidence] == [EvidenceSourceClass.FIRST_PARTY, EvidenceSourceClass.EXTERNAL_PRIMARY]
    assert "BRAND_PROFILE:owner snapshot" in evidence[0].provenance
    assert "not independently verified" in evidence[0].provenance
    assert "https://competitor.example/page" in evidence[1].provenance
    position = dispatch(request(ModuleId.POSITIONING))
    assert all(e.source_class is EvidenceSourceClass.FIRST_PARTY for e in position.normalized_result.evidence)
    assert all(c.confidence is Confidence.MEDIUM for c in position.normalized_result.claims)


def test_positioning_uses_competitor_lineage_and_clamps_to_weakest_parent():
    competitor = dispatch(request(ModuleId.COMPETITOR_ANALYSIS), FakeModel(lambda r, d: r["outputs"][0].update(confidence="LOW")))
    upstream = (UpstreamExecutionResult(producer_node_id="competitor", result=competitor),)
    result = dispatch(request(ModuleId.POSITIONING, upstream=upstream), FakeModel(use_parents=True))
    parent_ids = {c.claim_id for c in competitor.normalized_result.claims}
    for claim in result.normalized_result.claims:
        assert claim.lineage_type is ClaimLineageType.DERIVES
        assert set(claim.parent_claim_ids) == parent_ids
        assert claim.confidence is Confidence.LOW
    assert not set(e.evidence_id for e in competitor.normalized_result.evidence) & set(e.evidence_id for e in result.normalized_result.evidence)
    assert all(item["confidence"] == "LOW" for item in result.payload["outputs"])


@pytest.mark.parametrize("missing", [False, True])
def test_creator_provider_contract_requires_exact_named_deliverables(missing):
    from jsonschema import Draft202012Validator

    expected = ("CTA", "creative_strategy")

    class CreatorModel(FakeModel):
        async def __call__(self, **kwargs):
            payload = json.loads(await super().__call__(**kwargs))
            validator = Draft202012Validator(kwargs["response_schema"])
            assert validator.is_valid(payload)
            if missing:
                payload["outputs"].pop("CTA")
                assert not validator.is_valid(payload)
            else:
                extra = {**payload["outputs"], "hooks": payload["outputs"]["CTA"]}
                assert not validator.is_valid({**payload, "outputs": extra})
                repeated_name = {**payload["outputs"]["CTA"], "output_name": "creative_strategy"}
                assert not validator.is_valid({**payload, "outputs": {**payload["outputs"], "CTA": repeated_name}})
            return json.dumps(payload)

    invocation = request(ModuleId.CREATOR, outputs=expected)
    if missing:
        with pytest.raises(ExecutorOutputError):
            dispatch(invocation, CreatorModel())
    else:
        result = dispatch(invocation, CreatorModel())
        assert tuple(row["output_name"] for row in result.payload["outputs"]) == expected
        assert set(result.payload["post"]) == {"headline", "body", "cta"}


def test_creator_provider_contract_rejects_observation_as_a_creative_choice():
    from jsonschema import Draft202012Validator

    class ModelReturningAnObservation(FakeModel):
        async def __call__(self, **kwargs):
            payload = json.loads(await super().__call__(**kwargs))
            validator = Draft202012Validator(kwargs["response_schema"])
            concept = payload["outputs"]["concepts"]
            for kind in ("INFERENCE", "HYPOTHESIS", "RECOMMENDATION"):
                concept["kind"] = kind
                assert validator.is_valid(payload)
            concept["kind"] = "OBSERVATION"
            assert not validator.is_valid(payload)
            return json.dumps(payload)

    invocation = request(ModuleId.CREATOR, outputs=("concepts",))
    with pytest.raises(ExecutorOutputError):
        dispatch(invocation, ModelReturningAnObservation())


@pytest.mark.parametrize("bad_index", [0, 1, None])
def test_creator_checks_visitor_window_in_each_variant(bad_index):
    from app.marketing_orchestrator.strategy import POST_VARIANT_COUNT

    facts = (
        fact("business_goal", "Увеличить среднее число чеков по будням с 15:00 до 17:00 до 20 на протяжении 4 недель."),
        fact("product", "Кофе и выпечка навынос. Предзаказ можно забрать утром."),
        fact("message", "Кофе с собой"), fact("target_or_target_hypothesis", "Сотрудники офисов по пути на работу"),
        fact("asset_format", "text_post"), fact(POST_VARIANT_COUNT, 2),
    )

    def copy(result, data):
        variants = ["Загляните за кофе по будням с 15:00 до 17:00.", "Перерыв на выпечку в будни, 15:00–17:00."]
        if bad_index is not None:
            variants[bad_index] = "Кофе по пути на работу? Предзаказ можно забрать утром."
        result["post"] = {"headline": "Кофе и выпечка", "body": variants, "cta": "Загляните к нам."}

    model = FakeModel(mutate=copy)
    req = request(ModuleId.CREATOR, facts=facts)
    if bad_index is None:
        dispatch(req, model)
    else:
        with pytest.raises(ExecutorOutputError):
            dispatch(req, model)
    assert json.loads(model.calls[0]["text"])["visit_window"] == ["15:00", "17:00"]


@pytest.mark.parametrize("goal", [
    "Увеличить число чеков утром и вечером, с 08:00 до 10:00 и с 18:00 до 20:00.",
    "Подготовить отчёт с 15:00 до 17:00.",
    "Increase purchases next month.",
])
def test_creator_avoids_guessing_visit_window(goal):
    from app.marketing_orchestrator.strategy import POST_VARIANT_COUNT

    facts = (*facts_for_module(ModuleId.CREATOR), fact("business_goal", goal), fact(POST_VARIANT_COUNT, 2))

    def copy(result, data):
        result["post"]["body"] = ["Coffee to go", "Take a coffee break"]

    model = FakeModel(mutate=copy)
    dispatch(request(ModuleId.CREATOR, facts=facts), model)
    assert "visit_window" not in json.loads(model.calls[0]["text"])


def test_creator_distinguishes_campaign_window_from_offer_availability():
    goal = "Increase weekday visits between 15:00 and 17:00"
    offer = "Coffee to go. Preorder pickup is only available in the morning."
    facts = (
        fact("business_goal", goal), fact("product", offer), fact("message", "Coffee to go"),
        fact("target_or_target_hypothesis", "Office workers on their morning commute"),
        fact("asset_format", "text_post"),
    )
    model = FakeModel()
    dispatch(request(ModuleId.CREATOR, facts=facts), model)
    call, = model.calls
    context = json.loads(call["text"])["context"]["known_facts"]
    values = {row["label"]: row["value"] for row in context}
    assert (values["business_goal"], values["product"]) == (goal, offer)
    instruction = " ".join(call["instruction"].split())
    assert "each variant and CTA" in instruction
    assert "campaign time window" in instruction
    assert "offer availability" in instruction


def test_creator_ready_post_and_positioning_only_audience_message_inputs():
    positioning = dispatch(request(ModuleId.POSITIONING))
    upstream = (UpstreamExecutionResult(producer_node_id="positioning", result=positioning),)
    result = dispatch(request(ModuleId.CREATOR, facts=(fact("product"), fact("asset_format", "text_post")), upstream=upstream), FakeModel(use_parents=True))
    assert set(result.payload["post"]) == {"headline", "body", "cta"}
    assert result.payload["post"]["body"]
    assert all(c.lineage_type is ClaimLineageType.DERIVES for c in result.normalized_result.claims)
    assert "image_id" not in json.dumps(dict(result.payload["post"]))


@pytest.mark.parametrize("invalid", [None, "missing", "unknown_audience", "duplicate_audience", "duplicate_text"])
def test_creator_requires_distinct_grounded_messages_without_changing_persisted_post(invalid):
    from app.marketing_orchestrator.strategy import AUDIENCE_MESSAGE_COUNT
    from app.marketing_copilot.presentation import module_presentation

    audiences = ("Families with photo archives", "Local history clubs")
    messages = ["Digitize the negatives in your family archive.", "Preserve your club's photo negatives."]
    facts = tuple(f if f.label != "target_or_target_hypothesis"
                  else replace(f, value="; ".join(audiences)) for f in facts_for_module(ModuleId.CREATOR))
    facts += (fact(AUDIENCE_MESSAGE_COUNT, 2),)

    def variants(result, data):
        assert AUDIENCE_MESSAGE_COUNT not in {row["input_key"] for row in data["local_evidence"]}
        result["post"]["body"] = [{"audience": audience, "text": text}
                                  for audience, text in zip(audiences, messages, strict=True)]
        if invalid == "missing":
            result["post"]["body"].pop()
        elif invalid == "unknown_audience":
            result["post"]["body"][1]["audience"] = "Corporate collectors"
        elif invalid == "duplicate_audience":
            result["post"]["body"][1]["audience"] = audiences[0]
        elif invalid == "duplicate_text":
            result["post"]["body"][1]["text"] = messages[0]

    model = FakeModel(mutate=variants)
    req = request(ModuleId.CREATOR, facts=facts)
    if invalid:
        with pytest.raises(ExecutorOutputError):
            dispatch(req, model)
        return
    created = dispatch(req, model)
    wire_body = model.calls[0]["response_schema"]["$defs"]["TextPost"]["properties"]["body"]
    assert wire_body["minItems"] == wire_body["maxItems"] == 2
    assert len(model.calls) == 1
    post = module_presentation(created)
    assert post.body == "\n\n".join(f"{audience}\n{text}"
                                    for audience, text in zip(audiences, messages, strict=True))


def test_creator_cannot_omit_lineage_when_upstream_supplies_required_context():
    positioning = dispatch(request(ModuleId.POSITIONING))
    upstream = (UpstreamExecutionResult(producer_node_id="positioning", result=positioning),)
    with pytest.raises(ExecutorOutputError):
        dispatch(request(ModuleId.CREATOR, facts=(fact("product"), fact("asset_format", "text_post")), upstream=upstream), FakeModel())


def test_outputs_can_be_a_declared_subset_and_unregistered_outputs_block():
    result = dispatch(request(ModuleId.POSITIONING, outputs=("category", "target")))
    assert {c.declared_output_name for c in result.normalized_result.claims} == {"category", "target"}
    model = FakeModel()
    result = dispatch(request(ModuleId.CREATOR, outputs=("image_reference",)), model)
    assert result.normalized_result.module_status is ModuleResultStatus.BLOCKED
    assert not model.calls


def test_executor_outputs_can_be_evaluated_by_outer_default_quality_gates():
    from app.marketing_orchestrator.quality_gates import EvaluationBatch, QualityGateEvaluator
    competitor = dispatch(request(ModuleId.COMPETITOR_ANALYSIS))
    positioning = dispatch(request(ModuleId.POSITIONING, upstream=(UpstreamExecutionResult(producer_node_id="competitor", result=competitor),)), FakeModel(use_parents=True))
    creator = dispatch(request(ModuleId.CREATOR, upstream=(UpstreamExecutionResult(producer_node_id="positioning", result=positioning),)), FakeModel(use_parents=True))
    batch = EvaluationBatch(batch_id="bat_internal", results=tuple(r.normalized_result for r in (competitor, positioning, creator)))
    evaluation = QualityGateEvaluator().evaluate(batch)
    assert len(evaluation.synthesis_manifest.accepted_result_ids) == 3


@pytest.mark.parametrize("format", ["image", "video", "carousel", "unknown"])
def test_creator_unsupported_asset_blocks_without_fake_media(format):
    facts = tuple(replace(f, value=format) if f.label == "asset_format" else f for f in facts_for_module(ModuleId.CREATOR))
    model = FakeModel()
    result = dispatch(request(ModuleId.CREATOR, facts=facts), model)
    assert result.normalized_result.blocking_reasons == frozenset({BlockingReason.MISSING_CAPABILITY})
    assert not model.calls


@pytest.mark.parametrize("confidence,expected", [(0.0, Confidence.UNKNOWN), (0.3, Confidence.LOW), (0.7, Confidence.MEDIUM), (1.0, Confidence.MEDIUM)])
def test_context_confidence_is_never_promoted(confidence, expected):
    facts = tuple(replace(f, confidence=confidence) for f in facts_for_module(ModuleId.POSITIONING))
    result = dispatch(request(ModuleId.POSITIONING, facts=facts))
    assert {c.confidence for c in result.normalized_result.claims} == {expected}
    assert clamp_confidence(Confidence.HIGH, [Confidence.MEDIUM, Confidence.UNKNOWN]) is Confidence.UNKNOWN


@pytest.mark.parametrize("name,kind", [("differentiation", "OBSERVATION"), ("points_of_difference", "INFERENCE"), ("USP_directions", "RECOMMENDATION")])
def test_positioning_cannot_present_differentiation_as_verified(name, kind):
    with pytest.raises(ExecutorOutputError):
        dispatch(request(ModuleId.POSITIONING, outputs=(name,)),
                 FakeModel(lambda r, d: r["outputs"][0].update(kind=kind)))


@pytest.mark.parametrize("name", ["RTB", "value_proposition", "positioning_statement", "offer"])
def test_positioning_product_claim_cannot_be_supported_by_target_instead_of_product_truth(name):
    def wrong_support(result, data):
        target = next(e["evidence_id"] for e in data["local_evidence"] if e["input_key"] == "target_or_target_hypothesis")
        result["outputs"][0]["evidence_ids"] = [target]
    with pytest.raises(ExecutorOutputError):
        dispatch(request(ModuleId.POSITIONING, outputs=(name,)), FakeModel(wrong_support))


@pytest.mark.parametrize("missing", [("customer_job_or_need",), ("relevant_alternative",), POSITIONING_SEEDS])
def test_positioning_missing_seeds_execute_and_preserve_machine_limitations(missing):
    facts = tuple(f for f in facts_for_module(ModuleId.POSITIONING) if f.label not in missing)
    model = FakeModel()
    result = dispatch(request(ModuleId.POSITIONING, facts=facts), model)
    assert len(model.calls) == 1
    assert result.normalized_result.module_status is ModuleResultStatus.PASS_WITH_LIMITATIONS
    sent = json.loads(model.calls[0]["text"])
    assert not set(missing) & {f["label"] for f in sent["context"]["known_facts"]}
    for seed in missing:
        assert any(seed in text and "hypotheses requiring validation" in text for text in result.payload["limitations"])
        limitation = next(l for l in result.normalized_result.limitations if seed in l.description)
        assert all(limitation.limitation_id in c.limitation_ids for c in result.normalized_result.claims)


def test_positioning_supplied_seeds_remain_visible_as_first_party_context():
    model = FakeModel()
    dispatch(request(ModuleId.POSITIONING), model)
    data = json.loads(model.calls[0]["text"])
    for seed in POSITIONING_SEEDS:
        evidence = next(e for e in data["local_evidence"] if e["input_key"] == seed)
        assert evidence["value"] == seed + " supplied value"
        assert evidence["source_class"] == "FIRST_PARTY"
        assert any(f["label"] == seed and f["value"] == evidence["value"] for f in data["context"]["known_facts"])


@pytest.mark.parametrize("missing", [("customer_job_or_need",), ("relevant_alternative",), POSITIONING_SEEDS])
def test_positioning_reserves_bounded_limitation_slots_and_can_be_presented(missing):
    from app.marketing_copilot.presentation import module_presentation
    from app.module_execution.executors.common import plain
    from app.module_execution.executors.schemas import PositioningOutput

    facts = tuple(f for f in facts_for_module(ModuleId.POSITIONING) if f.label not in missing)
    provider_limits = [f"Provider limitation {i}" for i in range(12)]
    result = dispatch(request(ModuleId.POSITIONING, facts=facts),
                      FakeModel(lambda r, d: r.update(limitations=provider_limits)))
    payload = plain(result.payload)
    assert len(payload["limitations"]) == 12
    wire = PositioningOutput.model_validate_json(json.dumps(payload))
    assert wire.model_dump(mode="json") == payload
    assert all(any(seed in text for text in wire.limitations) for seed in missing)
    assert all(text in wire.limitations for text in provider_limits[:12 - len(missing)])
    presented = module_presentation(result)
    assert all(any(seed in text for text in presented.limitations) for seed in missing)
    assert len(presented.findings) == len(result.normalized_result.claims)
    for seed in missing:
        limitation = next(l for l in result.normalized_result.limitations if seed in l.description)
        assert all(limitation.limitation_id in c.limitation_ids for c in result.normalized_result.claims)


def test_positioning_provider_double_derives_missing_seeds_through_http_adapter(monkeypatch):
    from app.orchestration_runtime.model_adapter import production_model_call
    from tests.positioning_provider import PositioningProvider
    from tests.test_graph_model_adapter import install_transport

    provider = PositioningProvider()
    install_transport(monkeypatch, provider)
    invocation = request(ModuleId.POSITIONING, facts=tuple(fact(key) for key in POSITIONING_INPUTS))
    result = asyncio.run(PositioningExecutor(model_call=production_model_call).execute(invocation))
    guarded = {"JTBD_frame", "demand_context", "category", "frame_of_reference", "points_of_parity"}
    assert len(provider.calls) == 1
    assert all(s["kind"] == "HYPOTHESIS" for s in result.payload["outputs"] if s["output_name"] in guarded)
    assert len(result.normalized_result.claims) == len(invocation.expected_outputs)


@pytest.mark.parametrize("seed,name", [
    ("customer_job_or_need", "JTBD_frame"), ("customer_job_or_need", "demand_context"),
    ("relevant_alternative", "category"), ("relevant_alternative", "frame_of_reference"),
    ("relevant_alternative", "points_of_parity"),
])
@pytest.mark.parametrize("kind", ["OBSERVATION", "INFERENCE", "RECOMMENDATION"])
def test_positioning_missing_seed_rejects_unmarked_reasoning(seed, name, kind):
    facts = tuple(f for f in facts_for_module(ModuleId.POSITIONING) if f.label != seed)
    with pytest.raises(ExecutorOutputError) as caught:
        dispatch(request(ModuleId.POSITIONING, facts=facts, outputs=(name,)),
                 FakeModel(lambda r, d: r["outputs"][0].update(kind=kind)))
    assert caught.value.stage is OutputFailureStage.SCHEMA_INVALID


@pytest.mark.parametrize("parent_kind,parent_output,allowed", [
    ("OBSERVATION", "JTBD_frame", True), ("HYPOTHESIS", "JTBD_frame", False),
    ("INFERENCE", "JTBD_frame", False), ("OBSERVATION", "target", False),
])
def test_positioning_missing_seed_requires_matching_factual_parent(parent_kind, parent_output, allowed):
    from app.module_execution.executors.schemas import OutputStatement
    def parent_statement(payload, data):
        payload["outputs"][0].update(kind=parent_kind)
        if parent_kind == "OBSERVATION":
            payload["outputs"][0]["text"] = data["local_evidence"][0]["value"]
    parent = dispatch(request(ModuleId.POSITIONING, outputs=(parent_output,)), FakeModel(parent_statement))
    facts = tuple(f for f in facts_for_module(ModuleId.POSITIONING) if f.label != "customer_job_or_need")
    req = request(ModuleId.POSITIONING, facts=facts, outputs=("JTBD_frame",),
                  identity="child.positioning", upstream=(UpstreamExecutionResult(producer_node_id="parent", result=parent),))
    evidence = first_party_evidence(req, scoped_facts(req))
    parent_claim = parent.normalized_result.claims[0]
    statement = OutputStatement(output_name="JTBD_frame", text=parent_claim.value,
        kind="OBSERVATION", confidence="MEDIUM", evidence_ids=[evidence[0].record.evidence_id],
        parent_claim_ids=[parent_claim.claim_id])
    executor = PositioningExecutor(model_call=None)
    # The semantic exception is retained as defense in depth, but generation
    # always requires HYPOTHESIS when the actual seed is absent.
    if allowed:
        executor.validate_statement(statement, {e.record.evidence_id: e for e in evidence},
                                    {parent_claim.claim_id: parent_claim})
    else:
        with pytest.raises(StatementSemanticsError) as caught:
            executor.validate_statement(statement, {e.record.evidence_id: e for e in evidence},
                                        {parent_claim.claim_id: parent_claim})
        assert caught.value.rule is SemanticRule.MISSING_SEED_REQUIRES_HYPOTHESIS
    with pytest.raises(ExecutorOutputError) as caught:
        dispatch(req, FakeModel(lambda r, d: r["outputs"][0].update(kind="OBSERVATION"), use_parents=True))
    assert caught.value.stage is OutputFailureStage.SCHEMA_INVALID


def test_competitor_observation_cannot_use_first_party_evidence_only():
    def wrong_support(result, data):
        result["outputs"][0].update(kind="OBSERVATION", evidence_ids=[data["local_evidence"][0]["evidence_id"]])
    with pytest.raises(ExecutorOutputError):
        dispatch(request(ModuleId.COMPETITOR_ANALYSIS, outputs=("observable_positioning",)), FakeModel(wrong_support))


def test_creator_does_not_accept_failed_positioning_as_required_context():
    result = dispatch(request(ModuleId.POSITIONING, facts=()))
    model = FakeModel(use_parents=True)
    creator = dispatch(request(ModuleId.CREATOR, facts=(fact("product"), fact("asset_format", "text_post")),
                               upstream=(UpstreamExecutionResult(producer_node_id="positioning", result=result),)), model)
    assert creator.normalized_result.module_status is ModuleResultStatus.BLOCKED
    assert not model.calls


@pytest.mark.parametrize("module", MODULES)
def test_long_punctuated_execution_id_produces_safe_stable_qg_ids(module):
    req = request(module, identity="9" + ".:-a" * 31)
    first, second = dispatch(req), dispatch(req)
    assert first.normalized_result == second.normalized_result
    for record in (first.normalized_result, *first.normalized_result.claims, *first.normalized_result.evidence):
        identity = getattr(record, "result_id", None) or getattr(record, "claim_id", None) or record.evidence_id
        assert len(identity) <= 67 and "." not in identity and ":" not in identity


@pytest.mark.parametrize("executor", [PositioningExecutor(model_call=None), CreatorExecutor(model_call=None), CompetitorAnalysisExecutor(model_call=None, analyzer=None)])
def test_executor_direct_call_validates_request_type_and_module(executor):
    with pytest.raises(ModuleExecutionContractError):
        asyncio.run(executor.execute({}))
    with pytest.raises(ModuleCompatibilityError):
        asyncio.run(executor.execute(request(ModuleId.MENTOR, facts=(), outputs=("x",))))


def test_factory_inventory_coherence_and_no_constructor_provider_calls():
    model, site = AsyncMock(), analyzer()
    executors = build_module_executor_registry(model_call=model, analyzer=site)
    assert set(executors.executor_keys) == set(KEYS)
    metadata = ModuleRegistry.load("1.1.0")
    validate_executor_coherence(metadata, executors)
    model.assert_not_called()
    site.analyze.assert_not_called()
    with pytest.raises(ModuleCompatibilityError):
        validate_executor_coherence(ModuleRegistry.load(), executors)
    with pytest.raises(ModuleCompatibilityError):
        validate_executor_coherence(metadata, ModuleExecutorRegistry())
    objects = [executors.resolve(k) for k in KEYS]
    extra = SimpleNamespace(executor_key="extra.v1", module_id=ModuleId.MENTOR,
                            contract_version="module_executor.v1", execute=AsyncMock())
    with pytest.raises(ModuleCompatibilityError):
        validate_executor_coherence(metadata, ModuleExecutorRegistry([*objects, extra]))
    objects[0].module_id = ModuleId.CREATOR
    with pytest.raises(ModuleCompatibilityError):
        validate_executor_coherence(metadata, ModuleExecutorRegistry(objects))


def test_fresh_executor_import_does_not_load_runtime_owners_or_call_providers():
    script = '''
import sys, socket
socket.create_connection = lambda *a, **k: (_ for _ in ()).throw(AssertionError("network"))
import app.module_execution.executors
forbidden = ('app.db', 'app.config', 'app.llm', 'app.agents', 'app.workflows', 'redis', 'aiogram', 'sqlalchemy')
assert not [m for m in sys.modules if any(m == p or m.startswith(p + '.') for p in forbidden)]
'''
    result = subprocess.run([sys.executable, "-c", script], cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_opt_in_public_analyzer_preserves_legacy_failure_behavior_and_never_uses_cache(monkeypatch):
    from app.module_execution.executors.capabilities import build_public_site_analyzer
    from app.services.url_analyzer import UrlAnalyzer
    failure = RuntimeError("transport failed")
    fetch = AsyncMock(side_effect=failure)
    monkeypatch.setattr("app.services.url_analyzer.fetch_public", fetch)
    legacy = asyncio.run(UrlAnalyzer().analyze("https://example.com"))
    assert legacy.url_summaries[0]["ok"] is False
    current = build_public_site_analyzer()
    assert current._analyzer._cache_sessions is None
    with pytest.raises(RuntimeError) as caught:
        asyncio.run(current.analyze("https://example.com"))
    assert caught.value is failure
    assert fetch.await_count == 2


def test_public_analyzer_fetches_only_exact_url_and_preserves_observable_evidence(monkeypatch):
    import httpx
    from app.module_execution.executors.capabilities import build_public_site_analyzer
    url = "https://example.com/?handle=@anothercompetitor"
    fetch = AsyncMock(return_value=httpx.Response(200, headers={"content-type": "text/html"},
        text="<html><body><h1>Scheduling software for local businesses</h1></body></html>",
        request=httpx.Request("GET", url)))
    monkeypatch.setattr("app.services.url_analyzer.fetch_public", fetch)
    model = FakeModel(lambda r, d: r["outputs"][0].update(kind="OBSERVATION"))
    result = dispatch(request(ModuleId.COMPETITOR_ANALYSIS, facts=(fact("competitor_url", url),),
                              outputs=("observable_positioning",)), model, build_public_site_analyzer())
    fetch.assert_awaited_once_with(url)
    assert result.normalized_result.claims[0].claim_type.value == "OBSERVATION"
    assert result.normalized_result.evidence[-1].source_class is EvidenceSourceClass.EXTERNAL_PRIMARY


@pytest.mark.parametrize("quoted_cta", ["«В чат!»", "„В чат!“", "“В чат!”", '"В чат!"'])
@pytest.mark.parametrize("invalid", [None, "duplicate_audience", "omitted_price", "length", "changed_cta"])
def test_separate_ads_have_individual_headlines_and_calls_to_action(invalid, quoted_cta):
    from app.marketing_copilot.orchestrator_adapter import OrchestratorAdapter
    from app.marketing_copilot.execution_policy import ExecutionPolicy
    from app.marketing_copilot.contracts import IntentKind
    from app.marketing_orchestrator import PlanningContext
    from tests.test_marketing_copilot import intent

    prompt = ("Напиши два отдельных готовых объявления. Первое для студентов, второе для преподавателей. "
              f"Цена 360 рублей. До 20 слов каждое. CTA {quoted_cta}. Не добавляй комментарии.")
    context = PlanningContext()
    _, adapted = OrchestratorAdapter().adapt(ExecutionPolicy().decide(
        intent(IntentKind.POST_GENERATION), context), context, message=prompt)
    facts = tuple(f if f.label != "target_or_target_hypothesis"
                  else replace(f, value="студентов и преподавателей") for f in facts_for_module(ModuleId.CREATOR))
    ads = [
        {"headline": "Для студентов", "body": "Ведите конспекты. 360 ₽.", "cta": "В чат!", "audience": "студентов"},
        {"headline": "Для преподавателей", "body": "Готовьте лекции. 360 ₽.", "cta": "В чат!", "audience": "преподавателей"},
    ]
    facts += (fact("economics", "Цена 360 рублей"),)
    if invalid == "duplicate_audience":
        ads[1]["audience"] = ads[0]["audience"]
    if invalid == "omitted_price":
        ads[1]["body"] = "Готовьте лекции."
    if invalid == "length":
        ads[1]["body"] += " Закажите" * 20
    if invalid == "changed_cta":
        ads[1]["cta"] = "Звоните!"

    def separate(result, data):
        result["post"] = ads

    model = FakeModel(mutate=separate)
    req = request(ModuleId.CREATOR, facts=facts + adapted.project_context)
    if invalid:
        with pytest.raises(ExecutorOutputError):
            dispatch(req, model)
        return
    created = dispatch(req, model)
    post = created.payload["post"]
    assert post["headline"] == "Варианты объявлений" and not post["cta"]
    assert post["body"] == (
        "Вариант 1\nЗаголовок: Для студентов\nТекст: Ведите конспекты. 360 ₽.\nCTA: В чат!\n\n"
        "Вариант 2\nЗаголовок: Для преподавателей\nТекст: Готовьте лекции. 360 ₽.\nCTA: В чат!")
    schema = model.calls[0]["response_schema"]["properties"]["post"]
    assert schema["minItems"] == schema["maxItems"] == 2


@pytest.mark.parametrize("long", [True, False])
def test_bounded_post_counts_cta_once_and_preserves_exact_phrase(long):
    post = {"headline": "Альбом", "body": "Для рисунков. Уточните цену.", "cta": "Уточните цену"}
    if long:
        post["body"] = "Для ваших новых рисунков и картин. Уточните цену."
    req = request(ModuleId.CREATOR, facts=facts_for_module(ModuleId.CREATOR) + (
        fact("creator_copy_format", {"max_characters": 40, "cta": "Уточните цену"}),))
    model = FakeModel(mutate=lambda payload, data: payload.update(post=post))
    if long:
        with pytest.raises(ExecutorOutputError):
            dispatch(req, model)
        return
    created = dispatch(req, model)
    assert created.payload["post"]["body"] == "Для рисунков."
    assert created.payload["post"]["cta"] == "Уточните цену"


@pytest.mark.parametrize("target,names", [
    ("Для студентов и отдельно для преподавателей", ["студентов", "преподавателей"]),
    ("для начинающих фотографов и отдельно для дизайнеров", ["начинающих фотографов", "дизайнеров"]),
    ("для читателей, отдельно для писателей", ["читателей", "писателей"]),
    ("For analysts and separately for managers", ["analysts", "managers"]),
])
def test_distinct_ads_bind_exact_audience_choices_before_generation(target, names):
    from app.marketing_copilot.orchestrator_adapter import _copy_requirements

    requirements, = _copy_requirements(f"Нужны два отдельных готовых объявления. {target}. До 25 слов каждое.")
    facts = tuple(f if f.label != "target_or_target_hypothesis" else replace(f, value=target)
                  for f in facts_for_module(ModuleId.CREATOR)) + (requirements,)
    req = request(ModuleId.CREATOR, facts=facts)
    ads = [{"audience": name, "headline": f"Для {name}", "body": f"Предложение для {name}.", "cta": "В чат!"}
           for name in names]
    model = FakeModel(mutate=lambda payload, data: payload.update(post=ads))
    dispatch(req, model)
    assert requirements.value["distinct_audiences"]
    schema = model.calls[0]["response_schema"]["$defs"]["TextPost"]
    assert schema["properties"]["audience"]["enum"] == names
    for bad in (names[0], "туристов", "отдельно", "Для " + names[0]):
        ads[1]["audience"] = bad
        with pytest.raises(ExecutorOutputError):
            dispatch(req, model)


@pytest.mark.parametrize("leak", [False, True, "alternate"])
def test_creator_keeps_quoted_targeting_label_out_of_public_variants(leak):
    from app.marketing_orchestrator.strategy import POST_VARIANT_COUNT

    audience = "Жители района рядом с мастерской, которым удобно приезжать вечером"
    facts = (fact("business_goal", "Запись"), fact("product", "Ремонт обуви"),
             fact("target_or_target_hypothesis", audience + "."), fact("message", "Запишитесь"),
             fact("asset_format", "text_post"), fact(POST_VARIANT_COUNT, 2))

    def copy(result, data):
        lead = f"«{audience}» — " if leak else ""
        if leak == "alternate":
            lead = f"„{audience}“: "
        result["post"] = {"headline": "Ремонт обуви", "cta": "Напишите нам.",
                          "body": ["Живёте рядом? Уточните время ремонта.", lead + "Удобно вечером? Давайте обсудим."]}

    model = FakeModel(mutate=copy)
    req = request(ModuleId.CREATOR, facts=facts)
    if leak:
        with pytest.raises(ExecutorOutputError):
            dispatch(req, model)
    else:
        dispatch(req, model)
    assert "targeting label" in model.calls[0]["instruction"]


@pytest.mark.parametrize("module", [ModuleId.COMPETITOR_ANALYSIS, ModuleId.CREATOR])
@pytest.mark.parametrize("promise", [
    "We guarantee 997 paid sales in 2 days.", "Гарантируем сто клиентов.",
    "We guarantee one hundred sales.", "Гарантируем сто заказов.",
])
def test_citation_alone_cannot_authorize_invented_quantities(module, promise):
    model = FakeModel(lambda raw, _: raw["outputs"][0].update(text=promise))
    with pytest.raises(ExecutorOutputError) as caught:
        dispatch(request(module), model)
    assert caught.value.stage.value == "statement_semantics_invalid"
    assert len(model.calls) == 1


@pytest.mark.parametrize("field", ["headline", "body", "cta"])
@pytest.mark.parametrize("invented", ["Мы гарантируем 997 продаж.", "Три дополнительных визита бесплатно."])
def test_creator_checks_each_public_copy_field_before_publication(field, invented):
    model = FakeModel(lambda raw, _: raw["post"].update({field: invented}))
    with pytest.raises(ExecutorOutputError):
        dispatch(request(ModuleId.CREATOR), model)
    assert len(model.calls) == 1


def test_competitor_can_quote_an_actual_numeric_page_statement():
    site = analyzer()
    text = "The competitor site states: Support is available 5 days a week."
    site.analyze.return_value.url_summaries[0]["main_text_excerpt"] = text
    model = FakeModel(lambda raw, _: raw["outputs"][0].update(text=text, kind="OBSERVATION"))
    dispatch(request(ModuleId.COMPETITOR_ANALYSIS, outputs=("observable_positioning",)), model, site)


@pytest.mark.parametrize("invented", [True, False])
def test_creator_preserves_exact_quantity_and_rejects_repurposing(invented):
    text = "В наборе 4 мешочка."
    facts = (*facts_for_module(ModuleId.CREATOR), fact("product_truth", text))
    claim = "В наборе 4 подарка." if invented else text
    model = FakeModel(lambda raw, _: raw["post"].update(body="Покупки без лишней упаковки. " + claim))
    if invented:
        with pytest.raises(ExecutorOutputError):
            dispatch(request(ModuleId.CREATOR, facts=facts), model)
    else:
        dispatch(request(ModuleId.CREATOR, facts=facts), model)


@pytest.mark.parametrize("invented", [True, False])
def test_visual_ratio_does_not_authorize_an_unrelated_quantity(invented):
    from app.marketing_orchestrator.strategy import VISUAL_BRIEF

    facts = (*facts_for_module(ModuleId.CREATOR), fact(VISUAL_BRIEF, ("Бриф на баннер 4:5.", False)))
    text = "Формат 4:5. Крупный план товара." + (" Скидка 75%." if invented else "")
    model = FakeModel(lambda raw, _: raw["outputs"][0].update(text=text))
    req = request(ModuleId.CREATOR, outputs=("visual_briefs",), facts=facts)
    if invented:
        with pytest.raises(ExecutorOutputError):
            dispatch(req, model)
    else:
        dispatch(req, model)


@pytest.mark.parametrize("subject,accepted", [
    ("Ровно четыре мешочка.", True), ("В кадре ровно 4 мешочка.", True),
    ("Не ровно четыре мешочка.", False), ("Ровно пять мешочков.", False), ("Крупный план товара.", False),
    ("Ровно четыре коробки.", False), ("Ровно четыре мешочка. Доход 1:1.", False),
])
def test_visual_brief_preserves_explicit_count_and_subject(subject, accepted):
    from app.marketing_orchestrator.strategy import VISUAL_BRIEF, explicit_creator_deliverables

    prompt = "Дай три гипотезы позиционирования, два варианта объявления и бриф для одного изображения 1:1, где видно ровно четыре мешочка."
    _, variants, brief = explicit_creator_deliverables(prompt)
    assert variants == 2 and brief
    facts = (*facts_for_module(ModuleId.CREATOR), fact(VISUAL_BRIEF, (brief, False)))
    req = request(ModuleId.CREATOR, outputs=("visual_briefs",), facts=facts)
    model = FakeModel(lambda raw, _: raw["outputs"][0].update(text="Формат 1:1. " + subject))
    if accepted:
        dispatch(req, model)
    else:
        with pytest.raises(ExecutorOutputError):
            dispatch(req, model)


@pytest.mark.parametrize("body,accepted", [
    ("Гарантируем прибыль:\n360 ₽.", False), ("Скидка\n360 ₽.", False),
    ("Простой заказ\nЦена: 360 ₽.", True), ("Цена: 360 ₽!", True), ("Цена: 360 ₽. Скидка 80%.", False),
])
def test_creator_price_is_not_a_discount_or_profit(body, accepted):
    facts = (*facts_for_module(ModuleId.CREATOR), fact("creator_copy_format", {"price": "360.00 ₽"}))
    model = FakeModel(lambda raw, _: raw["post"].update(body=body))
    req = request(ModuleId.CREATOR, facts=facts)
    if accepted:
        dispatch(req, model)
    else:
        with pytest.raises(ExecutorOutputError):
            dispatch(req, model)
