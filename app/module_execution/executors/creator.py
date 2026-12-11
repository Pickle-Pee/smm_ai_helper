"""A ready text post and creative rationales; never generates image references."""
from copy import deepcopy
import re

from app.marketing_orchestrator.quality_gates.contracts import BlockingReason
from app.marketing_orchestrator.strategy import (
    AUDIENCE_MESSAGE_COUNT, POST_VARIANT_COUNT, key, requested_audience_message_count,
    requested_post_variant_count, requested_visual_brief,
)
from app.module_registry import ModuleId

from .common import BaseExecutor, blocked, facts_for, first_party_evidence, parent_claims, scoped_facts
from .schemas import CreatorOutput
from .support_schema import check_schema_bounds


class CreatorExecutor(BaseExecutor):
    module_id = ModuleId.CREATOR
    executor_key = "creator.v1"
    schema_version = "creator.payload.v1"
    output_type = CreatorOutput
    instruction = """Create a ready-to-use text marketing post in post.headline/body/cta from the
supplied product, audience and message. The outputs contain requested creative
choices and short rationales, not factual evidence made from the ad itself.
Classify each creative choice as an inference, hypothesis or recommendation.
Complete each requested output key exactly once. Keep the ready text in post.
Use POSITIONING predecessor claims when supplied and cite material lineage.
When post.body is an array of strings, write the requested number of distinct,
complete publishable variants. Give each variant a clear angle and preserve the
same authorized audience and full commercial limitations. Write the copy itself;
the server adds variant headings. Treat audience targeting areas and travel times
relative to the business as context for choosing the audience. Never turn those
details into a storefront location or a travel-time claim in published copy.
Include a customer-facing location only when the owner supplied it as such.
When post.body is an array of objects, write one complete message for each
distinct audience. The audience field must quote the supplied audience name
contiguously, using its original wording. Use post.headline for the group of
messages and post.cta for a call to action applicable to each audience.
When a text-only visual brief is the requested deliverable, complete visual_briefs
with the actual composition, format, subject and constraints. An instruction to
prepare a brief later is not a deliverable. Use the specified aspect ratio numerically
(e.g. 4:5). Carry supplied subjects, counts and limitations exactly. A brief is
a text concept, not produced media. No new discounts, scarcity, testimonials, awards, numbers, social proof or
guarantees. Do not promise platform-specific current compliance without evidence."""
    limitation = "Text post and creative hypotheses only; no image/video generation, platform-current compliance or performance validation."

    def wire_schema_for(self, request, validation_schema, evidence):
        wire = deepcopy(validation_schema)
        statement = wire["$defs"]["CreatorStatement"]
        for variant in (statement, *statement["anyOf"]):
            variant["properties"].pop("output_name")
            variant["required"].remove("output_name")
        wire["properties"]["outputs"] = {
            "type": "object",
            "properties": {name: {"$ref": "#/$defs/CreatorStatement"} for name in request.expected_outputs},
            "required": list(request.expected_outputs),
            "additionalProperties": False,
        }
        check_schema_bounds(wire)
        variants = requested_post_variant_count(request.context_packet)
        if variants is not None:
            wire["$defs"]["TextPost"]["properties"]["body"] = {
                "type": "array", "minItems": variants, "maxItems": variants,
                "items": {"type": "string", "minLength": 1, "maxLength": 1000},
            }
            return wire
        count = requested_audience_message_count(request.context_packet)
        if count is None:
            return wire
        wire["$defs"]["TextPost"]["properties"]["body"] = {
            "type": "array", "minItems": count, "maxItems": count,
            "items": {"type": "object", "additionalProperties": False,
                      "required": ["audience", "text"], "properties": {
                          "audience": {"type": "string", "minLength": 1, "maxLength": 180},
                          "text": {"type": "string", "minLength": 1, "maxLength": 1000},
                      }},
        }
        return wire

    @staticmethod
    def _audience_sources(facts):
        return tuple(f.value.casefold() for f in facts_for(facts, "target_or_target_hypothesis")
                     if isinstance(f.value, str))

    def decode_wire_payload(self, request, payload, evidence):
        outputs = [{"output_name": name, **payload["outputs"][name]} for name in request.expected_outputs]
        payload = {**payload, "outputs": outputs}
        brief = requested_visual_brief(request.context_packet)
        if brief is not None:
            statement = next((row["text"] for row in outputs if row["output_name"] == "visual_briefs"), None)
            if statement is None:
                raise ValueError("Missing requested visual brief")
            ratio = re.search(r"(?<!\d)([1-9]\d?)\s*[:×]\s*([1-9]\d?)(?!\d)", brief[0])
            if ratio and not re.search(rf"(?<!\d){ratio[1]}\s*[:×]\s*{ratio[2]}(?!\d)", statement):
                raise ValueError("Textual brief must preserve the requested aspect ratio")
        if requested_post_variant_count(request.context_packet) is not None:
            variants = [item.strip() for item in payload["post"]["body"]]
            normalized = {re.sub(r"\s+", " ", item.casefold()) for item in variants}
            if "" in normalized or len(normalized) != len(variants):
                raise ValueError("Post variants must be distinct and non-empty")
            body = "\n\n".join(f"Вариант {index}\n{item}" for index, item in enumerate(variants, 1))
            return {**payload, "post": {**payload["post"], "body": body}}
        if requested_audience_message_count(request.context_packet) is None:
            return payload
        sources = self._audience_sources(scoped_facts(request))
        entries = [(item["audience"].strip(), item["text"].strip()) for item in payload["post"]["body"]]
        names = [name.casefold() for name, _ in entries]
        for name in names:
            if len(name.splitlines()) != 1 or not any(
                re.search(rf"(?<!\w){re.escape(name)}(?!\w)", source) for source in sources
            ):
                raise ValueError("Audience labels must be exact excerpts of the supplied audience")
        if any(name in other for index, name in enumerate(names)
               for other in names[:index] + names[index + 1:]):
            raise ValueError("Audience labels must be distinct and non-overlapping")
        messages = {re.sub(r"\s+", " ", text.casefold()) for _, text in entries}
        if len(messages) != len(entries) or "" in messages:
            raise ValueError("Audience messages must be distinct and non-empty")
        body = "\n\n".join(f"{name}\n{text}" for name, text in entries)
        return {**payload, "post": {**payload["post"], "body": body}}

    async def execute(self, request):
        early = self.prepare(request)
        if early is not None:
            return early
        facts = scoped_facts(request)
        formats = facts_for(facts, "asset_format")
        # Explicit format prevents an image/video request being silently answered with text.
        if len(formats) != 1 or formats[0].value != "text_post":
            return blocked(request, self.schema_version, BlockingReason.MISSING_CAPABILITY,
                           "CREATOR v1 requires explicit asset_format=text_post; other assets are unsupported")
        missing = []
        if requested_audience_message_count(request.context_packet) is not None and not self._audience_sources(facts):
            missing.append("explicit audience names")
        if not (facts_for(facts, "product") or facts_for(facts, "product_or_offer")):
            missing.append("product_or_offer")
        parents = parent_claims(request)
        positioning = [c for u in request.upstream_results if u.module_id is ModuleId.POSITIONING
                       for c in u.result.normalized_result.claims if c.claim_id in parents]
        if not facts_for(facts, "target_or_target_hypothesis") and not any(c.declared_output_name == "target" for c in positioning):
            missing.append("target_or_target_hypothesis")
        if not (facts_for(facts, "message") or facts_for(facts, "product_truth")) and not any(
            c.declared_output_name in ("value_proposition", "positioning_statement", "message_hierarchy") for c in positioning
        ):
            missing.append("message/product_truth or POSITIONING message")
        if missing:
            return blocked(request, self.schema_version, BlockingReason.MISSING_BLOCKING_INPUT, ", ".join(missing))
        evidence = first_party_evidence(request, tuple(f for f in facts if key(f) not in {
            AUDIENCE_MESSAGE_COUNT, POST_VARIANT_COUNT,
        }))
        return await self.generate(request, evidence)

    def build_result(self, request, output, evidence, parents):
        facts = scoped_facts(request)
        required_upstream_outputs = []
        if not facts_for(facts, "target_or_target_hypothesis"):
            required_upstream_outputs.append({"target"})
        if not (facts_for(facts, "message") or facts_for(facts, "product_truth")):
            required_upstream_outputs.append({"value_proposition", "positioning_statement", "message_hierarchy"})
        cited = {p for statement in output.outputs for p in statement.parent_claim_ids}
        positioning_ids = {c.claim_id for upstream in request.upstream_results if upstream.module_id is ModuleId.POSITIONING
                           for c in upstream.result.normalized_result.claims}
        for outputs in required_upstream_outputs:
            if not any(p in positioning_ids and p in parents and parents[p].declared_output_name in outputs for p in cited):
                raise ValueError("Missing lineage for required upstream positioning context")
        return super().build_result(request, output, evidence, parents)
