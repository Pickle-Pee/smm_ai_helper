"""Production auditor contract over immutable server spans and scoped sources."""
import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest
from jsonschema import Draft202012Validator

from app.module_registry import ModuleId
from app.module_execution import UpstreamExecutionResult
from app.orchestration_runtime.claim_verification import (
    draft_spans, draft_tokens, review_contract, review_positioning, verification_inputs,
)
from tests.test_module_executors import FakeModel, dispatch, fact, request


def statement(text, *, name="offer", ids=("evd_product",)):
    return {"output_name": name, "text": text, "evidence_ids": list(ids), "parent_claim_ids": []}


def atom(span_id="whole", unit_id="free", verdict="CLEAR", ids=(), *, category=None, kind=None, status=None):
    # Transitional callers may name an old positive label; it never enters the
    # wire. Source/proposal types are owned exclusively by the server in v4.
    if status in {"UNSUPPORTED", "CONTRADICTED", "UNVERIFIABLE"}:
        verdict = status
    return {"span_id": span_id, "unit_id": unit_id, "verdict": verdict, "support_ids": list(ids)}


def unit_claims(output, *, ids=()):
    if output["units"]:
        return [atom(unit["span_id"], identity, ids=unit["evidence_ids"])
                for identity, unit in output["units"].items()]
    return [atom(ids=ids)]


def audit(rows, evidence, mutate=None):
    captured = {}

    async def model(**kwargs):
        data = json.loads(kwargs["text"])
        report = {"draft_fingerprint": data["draft_fingerprint"], "assessment": "APPROVE", "reviews": {
            name: {"atoms_complete": True, "output_fulfilled": True, "claims": unit_claims(output)}
            for name, output in data["outputs"].items()
        }}
        if mutate:
            mutate(report, data)
        captured.update(data=data, schema=kwargs["response_schema"], report=report)
        return json.dumps(report, ensure_ascii=False)

    result = SimpleNamespace(payload={"outputs": rows})
    return asyncio.run(review_positioning(model, result, evidence)), captured


def source(text, *, role="product_truth"):
    return {"text": text, "role": role}


def supported(report, data):
    for name, output in data["outputs"].items():
        report["reviews"][name]["claims"] = unit_claims(output, ids=output["evidence"])


def test_schema_and_server_reject_another_outputs_source():
    rows = [statement("Explore a useful angle.", ids=("evd_product",)),
            statement("Explore another angle.", name="target", ids=("evd_other",))]
    evidence = {"evd_product": source("Materials included."), "evd_other": source("Beginners.", role="audience")}

    def foreign(report, data):
        report["reviews"]["offer"]["claims"][0]["support_ids"] = ["evd_other"]

    decision, seen = audit(rows, evidence, foreign)
    assert set(seen["data"]["outputs"]["offer"]["evidence"]) == {"evd_product"}
    assert not Draft202012Validator(seen["schema"]).is_valid(seen["report"])
    assert decision == {"status": "blocked", "reason": "invalid_claim_review"}


@pytest.mark.parametrize("change", ["omitted_token", "wrong_hash", "reversed", "empty", "unknown_span", "missing_output"])
def test_invalid_span_or_draft_identity_blocks_approval(change):
    rows = [statement("Explore a useful angle.")]

    def mutate(report, data):
        claim = report["reviews"]["offer"]["claims"][0]
        if change == "omitted_token":
            claim["span_id"] = next(identity for identity, text in data["outputs"]["offer"]["spans"].items()
                                    if text.strip() == "Explore")
        elif change == "wrong_hash":
            report["draft_fingerprint"] = "0" * 64
        elif change == "reversed":
            claim.update(start_token=2, end_token=1)
        elif change == "empty":
            claim.update(start_token=1, end_token=1)
        elif change == "unknown_span":
            claim["span_id"] = "unavailable_span"
        else:
            report["reviews"] = {}

    decision, _ = audit(rows, {"evd_product": source("Materials included.")}, mutate)
    reason = "claim_text_coverage" if change == "omitted_token" else "invalid_claim_review"
    assert decision == {"status": "blocked", "reason": reason}


@pytest.mark.parametrize("text", [
    "  Test 🎨 whether learners value cafe\u0301 imagery.\n",
    "Проверить интерес 👩🏽‍🎨 к съёмке е\u0308лки.\t",
    "🔬\u200d🎨  Test\u00a0a new angle.\r\n",
])
def test_unicode_tokens_roundtrip_without_normalization(text):
    decision, captured = audit([statement(text)], {"evd_product": source(text)}, supported)
    spans = captured["data"]["outputs"]["offer"]["spans"]
    assert spans["whole"] == text
    assert "".join(draft_tokens(text)) == text
    assert draft_spans(text)["whole"] == (0, len(draft_tokens(text)))
    assert decision["status"] == "verified"
    assert decision["reviews"][0]["claims"][0]["span"] == text


def test_overlapping_atoms_can_assess_two_facts_within_a_sentence():
    text = "Materials are included and collection happens later."

    def multiple(report, data):
        report["reviews"]["offer"]["claims"] = [
            atom(category="product", kind="fact", status="SUPPORTED", ids=("evd_product",)),
            atom(category="fulfillment", kind="fact", status="UNSUPPORTED"),
        ]

    decision, _ = audit([statement(text)], {"evd_product": source(text)}, multiple)
    assert decision["coverage"] == "complete"
    assert decision["status"] == "rejected"
    assert len(decision["reviews"][0]["claims"]) == 2
    assert decision["findings"] == [{"output_name": "offer", "claim_index": 1,
                                     "status": "UNSUPPORTED", "reason": "review_rejected"}]


def test_separate_atomic_anchors_of_a_complete_source_sentence_are_supported():
    text = "Participants complete practical exercises and receive written feedback."

    def separate(report, data):
        report["reviews"]["offer"]["claims"] = [
            atom("clause_0", category="product", kind="fact", status="SUPPORTED", ids=("evd_product",)),
            atom("clause_4", category="product", kind="fact", status="SUPPORTED", ids=("evd_product",)),
        ]

    decision, _ = audit([statement(text)], {"evd_product": source(text)}, separate)
    assert decision["status"] == "verified"
    assert len(decision["reviews"][0]["claims"]) == 2


def test_span_from_another_output_cannot_be_selected():
    rows = [statement("A."), statement("Several other words.", name="target", ids=())]

    def foreign_span(report, data):
        foreign = next(identity for identity in data["outputs"]["target"]["spans"]
                       if identity not in data["outputs"]["offer"]["spans"])
        report["reviews"]["offer"]["claims"][0]["span_id"] = foreign

    decision, captured = audit(rows, {}, foreign_span)
    assert not Draft202012Validator(captured["schema"]).is_valid(captured["report"])
    assert decision == {"status": "blocked", "reason": "invalid_claim_review"}


def test_single_final_word_cannot_be_omitted_by_anchor_selection():
    text = "Test which task the audience wants to complete when choosing."

    def omit_final_word(report, data):
        spans = draft_spans(text)
        count = len(draft_tokens(text))
        report["reviews"]["offer"]["claims"] = [atom(f"token_{index}") for index in range(count - 1)]
        assert spans[f"token_{count - 1}"] == (count - 1, count)

    decision, captured = audit([statement(text)], {}, omit_final_word)
    assert Draft202012Validator(captured["schema"]).is_valid(captured["report"])
    assert decision == {"status": "blocked", "reason": "claim_text_coverage"}


def test_numeric_offsets_are_not_part_of_the_public_auditor_contract():
    decision, captured = audit([statement("Test which task the audience wants to complete when choosing.")], {})
    claim_schema = captured["schema"]["properties"]["reviews"]["properties"]["offer"]["properties"]["claims"]["items"]
    assert "span_id" in claim_schema["properties"]
    assert "start_token" not in claim_schema["properties"] and "end_token" not in claim_schema["properties"]
    assert decision["contract"] == "scoped_verdicts.v5"
    assert decision["status"] == "verified"


def test_complete_character_coverage_does_not_imply_atomic_completeness():
    def incomplete(report, data):
        report["reviews"]["offer"]["atoms_complete"] = False

    decision, _ = audit([statement("Test which task the audience wants to complete when choosing.")], {}, incomplete)
    assert decision["coverage"] == "complete"
    assert not decision["findings"]
    assert decision["status"] == "blocked"


def test_hypothesis_cannot_authorize_an_unsupported_product_property():
    row = {**statement("Learners receive personal feedback."), "kind": "HYPOTHESIS"}
    decision, captured = audit([row], {"evd_product": source("Learners receive written feedback.")})
    assert decision["status"] == "rejected"
    assert captured["data"]["outputs"]["offer"]["declared_kind"] == "HYPOTHESIS"


@pytest.mark.parametrize("text", [
    "Hypothesis: learners receive personal feedback.",
    "Test whether the online course attracts beginners.",
    "Предлагаем акцент на том, что курс включает домашние задания.",
])
def test_strategy_label_cannot_hide_a_known_factual_premise(text):
    decision, _ = audit([statement(text)], {"evd_product": source("Learners practice photography.")})
    assert decision["status"] == "rejected"


@pytest.mark.parametrize("split", [False, True])
def test_unknown_predicate_cannot_be_approved_as_strategy(split):
    def mutate(report, data):
        if split:
            report["reviews"]["offer"]["claims"] = [atom(identity)
                for identity, (start, end) in draft_spans(data["outputs"]["offer"]["spans"]["whole"]).items()
                if end - start == 1]

    decision, _ = audit([statement("The course is accredited.")], {}, mutate)
    assert decision["status"] == "rejected"


def test_dividing_a_factual_premise_between_strategy_ranges_cannot_hide_it():
    text = "Learners receive personal feedback."

    def split(report, data):
        report["reviews"]["offer"]["claims"] = [atom(identity)
            for identity, (start, end) in draft_spans(data["outputs"]["offer"]["spans"]["whole"]).items()
            if end - start == 1]

    decision, _ = audit([statement(text)], {"evd_product": source("Learners receive written feedback.")}, split)
    assert decision["status"] == "rejected"


@pytest.mark.parametrize("text,kind,status", [
    ("Test which task the audience wants to complete when choosing.", "hypothesis", "HYPOTHESIS"),
    ("Ask the audience whether the stated conditions meet their needs.", "recommendation", "RECOMMENDATION"),
])
def test_prospective_research_questions_and_recommendations_remain_useful(text, kind, status):
    decision, _ = audit([{**statement(text), "kind": status}], {})
    assert decision["status"] == "verified"
    assert decision["findings"] == []
    assert decision["reviews"][0]["claims"][0]["kind"] == kind


def test_server_resolves_the_entire_eligible_source_without_auditor_quotations():
    text = "Participants complete practical exercises and receive written feedback."
    decision, captured = audit([statement(text)], {"evd_product": source(text)}, supported)
    assert decision["status"] == "verified"
    assert decision["reviews"][0]["claims"][0]["support"] == [{"evidence_id": "evd_product", "quote": text}]
    sent_atom = captured["report"]["reviews"]["offer"]["claims"][0]
    assert "span" not in sent_atom and "quote" not in sent_atom


def test_source_partial_removal_cannot_discard_fulfillment_conditions():
    full = "Materials are included. Participants collect the piece another day after firing."
    decision, _ = audit([statement("Materials are included.")], {"evd_product": source(full)}, supported)
    assert decision["status"] == "rejected"
    assert decision["findings"][0]["reason"] == "no_exact_eligible_assertion"


def test_real_verification_inputs_block_auditor_approval_of_no_further_actions():
    truth = "Материалы и обжиг включены. Участники забирают изделия после обжига в другой день."
    invocation = request(ModuleId.POSITIONING, facts=(
        fact("product", "Мастер-класс керамики"), fact("target_or_target_hypothesis", "Взрослые"),
        fact("product_truth", truth),
    ))
    evidence = verification_inputs(invocation)
    identity = next(key for key, value in evidence.items() if value["role"] == "product_truth")
    assert evidence[identity]["requires_follow_up"] is True
    decision, _ = audit([statement("Никаких дальнейших действий не потребуется.", ids=(identity,))], evidence)
    assert decision["assessment"] == "APPROVE"
    assert decision["status"] == "rejected"
    assert decision["fulfillment_guarantee"] == "available"
    assert any(finding["status"] == "CONTRADICTED" and finding["reason"] == "required_follow_up"
               for finding in decision["findings"])


def test_ambiguous_fulfillment_source_explicitly_has_no_structured_guarantee():
    invocation = request(ModuleId.POSITIONING, facts=(
        fact("product_truth", "Возможность выдачи изделия и сроки нужно уточнить у мастера."),
    ))
    evidence = verification_inputs(invocation)
    identity, = evidence
    assert evidence[identity]["requires_follow_up"] is None
    decision, _ = audit([statement("Ask the audience whether the stated conditions meet their needs.", ids=(identity,))], evidence)
    assert decision["fulfillment_guarantee"] == "unavailable"


def test_fingerprint_binds_the_evidence_and_unchanged_unicode_draft():
    rows = [statement("Explore cafe\u0301 imagery 🎨.")]
    original, _ = review_contract(rows, {"evd_product": source("Owner fact.")})
    changed_text, _ = review_contract([statement("Explore café imagery 🎨.")], {"evd_product": source("Owner fact.")})
    changed_source, _ = review_contract(rows, {"evd_product": source("Other fact.")})
    assert len({original["draft_fingerprint"], changed_text["draft_fingerprint"], changed_source["draft_fingerprint"]}) == 3


def competitor_parent():
    from tests.test_module_executors import analyzer

    site = analyzer()
    site.analyze.return_value.url_summaries[0]["main_text_excerpt"] = (
        "The competitor site states: A public page advertises scheduling for local businesses."
    )
    def observed(payload, data):
        external = next(item for item in data["local_evidence"] if item["source_class"] == "EXTERNAL_PRIMARY")
        payload["outputs"][0].update(kind="OBSERVATION", text=external["value"],
                                       evidence_ids=[external["evidence_id"]])

    return dispatch(request(ModuleId.COMPETITOR_ANALYSIS, outputs=("observable_positioning",)), FakeModel(observed), site)


def parent_request(parent):
    return request(ModuleId.POSITIONING, upstream=(UpstreamExecutionResult(producer_node_id="competitor", result=parent),))


def test_exact_factual_competitor_parent_is_available_only_when_cited():
    parent = competitor_parent()
    claim, = parent.normalized_result.claims
    evidence = verification_inputs(parent_request(parent))
    assert evidence[claim.claim_id] == {"role": "competitor", "text": claim.value}
    row = statement(claim.value, name="points_of_parity", ids=())
    row["parent_claim_ids"] = [claim.claim_id]

    def parent_support(report, data):
        report["reviews"]["points_of_parity"]["claims"] = [atom(
            category="competitor", kind="fact",
            status="SUPPORTED", ids=(claim.claim_id,),
        )]

    decision, _ = audit([row], evidence, parent_support)
    assert decision["status"] == "verified"
    row["parent_claim_ids"] = []
    decision, _ = audit([row], evidence, parent_support)
    assert decision == {"status": "blocked", "reason": "invalid_claim_review"}


@pytest.mark.parametrize("mode", ["hypothesis", "empty_evidence", "missing_evidence"])
def test_unconfirmed_or_unresolved_parent_cannot_become_verifier_evidence(mode):
    from app.marketing_orchestrator.quality_gates.contracts import ClaimType

    parent = competitor_parent()
    claim, = parent.normalized_result.claims
    if mode == "hypothesis":
        claim = replace(claim, claim_type=ClaimType.HYPOTHESIS)
    else:
        claim = replace(claim, evidence_ids=() if mode == "empty_evidence" else ("evd_missing_parent_source",))
    parent = replace(parent, payload={}, normalized_result=replace(parent.normalized_result, claims=(claim,)))
    evidence = verification_inputs(parent_request(parent))
    assert claim.claim_id not in evidence


def test_oversized_span_enum_is_rejected_before_the_auditor_is_called():
    from unittest.mock import AsyncMock

    from app.module_execution.errors import ModuleExecutionContractError

    text = "a " * 1001
    assert len(draft_spans(text)) > 1000
    auditor = AsyncMock()
    result = SimpleNamespace(payload={"outputs": [statement(text)]})
    with pytest.raises(ModuleExecutionContractError, match="schema exceeds provider bounds"):
        asyncio.run(review_positioning(auditor, result, {}))
    auditor.assert_not_awaited()


def test_first_party_backed_competitor_parent_is_not_verifier_evidence():
    from app.marketing_orchestrator.quality_gates.contracts import EvidenceSourceClass

    parent = competitor_parent()
    claim, = parent.normalized_result.claims
    original = verification_inputs(parent_request(parent))
    assert claim.claim_id in original
    normalized = replace(parent.normalized_result, evidence=tuple(
        replace(record, source_class=EvidenceSourceClass.FIRST_PARTY)
        for record in parent.normalized_result.evidence
    ))
    first_party = replace(parent, payload={}, normalized_result=normalized)
    evidence = verification_inputs(parent_request(first_party))
    assert claim.claim_id not in evidence


OWNER_TERMS = {
    "ceramics": "Материалы и обжиг включены. Участники забирают изделия после обжига в другой день.",
    "course": "Курс Свет📷 cafe\u0301 👩🏽‍🎨 длится 6 недель. Участники выполняют практические задания и получают письменную обратную связь.",
    "bakery": "заказ принимается до 18:00 накануне; хлеб забирают самовывозом из пекарни в субботу утром, доставки нет.",
}


@pytest.mark.parametrize("case", OWNER_TERMS)
def test_owner_source_is_audited_as_complete_free_atoms_without_wording_specific_units(case):
    text = OWNER_TERMS[case]

    def cite(report, data):
        report["reviews"]["offer"]["claims"] = [atom(ids=("evd_product",))]

    decision, captured = audit([statement(text)], {"evd_product": source(text)}, cite)
    view = captured["data"]["outputs"]["offer"]
    claim_schema = captured["schema"]["properties"]["reviews"]["properties"]["offer"]["properties"]["claims"]
    assert view["units"] == {} and view["evidence"]["evd_product"]["known_facts"] == []
    assert view["spans"]["whole"] == text
    assert claim_schema["items"]["properties"]["unit_id"]["enum"] == ["free"]
    assert decision["status"] == "verified"
    assert decision["source_unit_coverage"]["offer"] == []


@pytest.mark.parametrize("change", ["foreign_source", "unknown_unit", "unknown_anchor"])
def test_free_atoms_cannot_cite_foreign_sources_or_invent_units_and_anchors(change):
    text = OWNER_TERMS["ceramics"]

    def mutate(report, data):
        claim = report["reviews"]["offer"]["claims"][0]
        if change == "foreign_source":
            claim["support_ids"] = ["evd_foreign"]
        elif change == "unknown_unit":
            claim["unit_id"] = "materials_included"
        else:
            claim["span_id"] = "fact_materials_included"

    decision, _ = audit([statement(text)], {"evd_product": source(text)}, mutate)
    assert decision == {"status": "blocked", "reason": "invalid_claim_review"}


@pytest.mark.parametrize("field,value", [("category", "strategy"), ("kind", "hypothesis"), ("status", "HYPOTHESIS")])
def test_model_proof_labels_are_forbidden_even_for_a_safe_known_proposal(field, value):
    def relabel(report, data):
        report["reviews"]["offer"]["claims"][0][field] = value

    decision, _ = audit([statement("Test which task the audience wants to complete when choosing.")], {}, relabel)
    assert decision == {"status": "blocked", "reason": "invalid_claim_review"}


def test_provider_capability_cannot_mutate_the_authoritative_review_schema():
    async def mutate_schema(**kwargs):
        data = json.loads(kwargs["text"])
        kwargs["response_schema"].clear()
        return json.dumps({"draft_fingerprint": data["draft_fingerprint"], "assessment": "APPROVE",
            "reviews": {"offer": {"atoms_complete": True, "output_fulfilled": True,
                                  "claims": [atom()]}}, "unknown_root_field": True})

    result = SimpleNamespace(payload={"outputs": [statement("Test which task the audience wants to complete when choosing.")]})
    decision = asyncio.run(review_positioning(mutate_schema, result, {}))
    assert decision == {"status": "blocked", "reason": "invalid_claim_review"}


def test_wave10_incomplete_review_retains_private_coverage_reason():
    from app.module_execution.executors.rejections import positioning_rejection

    # Synthetic 44-token draft with the same missing ranges as QA-BIZ-13.
    punctuation = {17: ",", 23: ",", 26: ".", 31: ".", 43: "."}
    text = " ".join(f"w{i}" + punctuation.get(i, "") for i in range(44))

    def gap(report, data):
        report["assessment"] = "REJECT"
        report["reviews"]["points_of_difference"]["claims"] = [
            atom("clause_18", verdict="UNSUPPORTED"), atom("sentence_27"), atom("sentence_32"),
        ]

    decision, captured = audit([statement(text, name="points_of_difference", ids=())], {}, gap)
    Draft202012Validator(captured["schema"]).validate(captured["report"])
    assert decision["status"] == "blocked"
    diagnostic = positioning_rejection({"decision": decision, "verification": {"text": "PRIVATE"}})
    assert diagnostic["failed_rule"] == "claim_text_coverage"
    assert diagnostic["provider_response"] and not diagnostic["accepted_result"]
    assert "PRIVATE" not in json.dumps(diagnostic)
