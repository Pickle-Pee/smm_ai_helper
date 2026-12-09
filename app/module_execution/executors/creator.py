"""A ready text post and creative rationales; never generates image references."""
from copy import deepcopy
import re

from app.marketing_orchestrator.quality_gates.contracts import BlockingReason
from app.marketing_orchestrator.strategy import AUDIENCE_MESSAGE_COUNT, key, requested_audience_message_count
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
Complete each requested output key exactly once. Keep the ready text in post.
Use POSITIONING predecessor claims when supplied and cite material lineage.
When the schema uses an array for post.body, write one complete message for each
distinct audience. The audience field must quote the supplied audience name
contiguously, using its original wording. Use post.headline for the group of
messages and post.cta for a call to action applicable to each audience.
Textual scripts, visual briefs and image prompts are only concepts, not produced
media. No new discounts, scarcity, testimonials, awards, numbers, social proof or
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
        evidence = first_party_evidence(request, tuple(f for f in facts if key(f) != AUDIENCE_MESSAGE_COUNT))
        return await self.generate(request, evidence)

    def validate_statement(self, statement, local, parents):
        if statement.kind == "OBSERVATION":
            raise ValueError("Creative choices must not be presented as factual observations")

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
