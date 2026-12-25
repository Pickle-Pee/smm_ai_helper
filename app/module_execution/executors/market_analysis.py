"""Supplied-source market analysis. No search provider or model prior as evidence."""
from copy import deepcopy
import re

from pydantic import ValidationError

from app.marketing_orchestrator.quality_gates.contracts import (
    BlockingReason, ClaimType, Confidence, EvidenceRecord, EvidenceSourceClass,
)
from app.model_generation_policy import ModuleOutputBudget
from app.module_registry import ModuleId, ToolCapability
from app.services.page_excerpt import complete_lines
from app.services.safe_http import UnsafeURL, validate_url

from .claim_support import assertion_support
from .common import (LocalEvidence, SemanticRule, StatementSemanticsError, blocked, facts_for,
                     first_party_evidence, parent_claims, plain, scoped_facts, stable_id)
from .intelligence_common import IntelligenceExecutor, require_supported_numbers
from .intelligence_schemas import MarketOutput, SuppliedMarketSource
from app.marketing_tools.numeric_quantity import TRANSACTION_LABELS, has_numeric_quantity
from .provider_schema import has_enum_control_character
from .support_schema import check_schema_bounds


_SOURCE_LABEL = re.compile(
    r"\b(?:источник(?:а|у|е|ом)?|source)\s+([A-Za-zА-Яа-яЁё]{1,16}[0-9]{1,6})\b"
    r"(?!\s*(?:[%‰₽$€£₸¥]|(?:руб\w*|процент\w*|доллар\w*|евро|percent\w*|RUB|USD|EUR|GBP|KZT)\b))",
    re.I,
)
_MARKET_KINDS = ("OBSERVATION", "HYPOTHESIS", "RECOMMENDATION")
_EXTERNAL_SOURCES = {EvidenceSourceClass.EXTERNAL_PRIMARY, EvidenceSourceClass.EXTERNAL_SECONDARY}
_MAX_OBSERVATION_QUOTES = 64
_MAX_OBSERVATION_SCHEMA_CHARS = 14000


def market_observation_sources(normalized_result):
    """Resolve directly cited external evidence for accepted market observations."""
    external = {item.evidence_id: item for item in normalized_result.evidence
                if item.source_class in _EXTERNAL_SOURCES}
    return {claim.declared_output_name: tuple(external[e] for e in claim.evidence_ids if e in external)
            for claim in normalized_result.claims if claim.claim_type is ClaimType.OBSERVATION
            and any(e in external for e in claim.evidence_ids)}


def has_market_quantity(text: str, cited_labels=()) -> bool:
    # A label is metadata only in an explicit reference to a cited source.
    # Never remove a schema quote ID or mask a number in the surrounding claim.
    def reference(match):
        label = match[1]
        if label in cited_labels and not re.fullmatch(r"Q\d+", label, re.I):
            return "source"
        return match[0]
    return has_numeric_quantity(TRANSACTION_LABELS.sub(" ", _SOURCE_LABEL.sub(reference, text)))


def _observation_candidates(request, evidence):
    ordered = sorted(evidence, key=lambda item: item.input_key != "market_sources")
    for item in ordered:
        if item.input_key != "market_sources" or not isinstance(item.value, str) or len(item.value) <= 4000:
            continue
        # The fetcher joins complete text lines and can truncate the last one.
        # Keep each early paragraph intact so qualifications on the same line
        # survive and long suffixes do not crowd out the start of every source.
        paragraphs = [line.strip() for line in item.value.splitlines()[:-1]]
        complete = [line for line in paragraphs if 30 <= len(line) <= 500 and line.endswith((".", "!", "?"))]
        yield from complete[:8]

    assertions = [item.value for item in ordered if isinstance(item.value, str)]
    assertions.extend(quote for parent in parent_claims(request).values()
                      for quote in assertion_support(parent.value))
    for value in assertions:
        source = value.strip()
        yield source
        # Keep trailing conditions with a quoted assertion. Allow a later
        # complete statement without requiring preceding unrelated sentences.
        for boundary in re.finditer(r"(?<=[.!?])\s+", source):
            yield source[boundary.end():]


def observation_quotes(request, evidence):
    quotes = {}
    limit = _MAX_OBSERVATION_SCHEMA_CHARS
    for quote in _observation_candidates(request, evidence):
        if 1 <= len(quote) <= min(4000, limit) and quote not in quotes:
            quotes[quote] = None
            limit -= len(quote)
            if len(quotes) == _MAX_OBSERVATION_QUOTES:
                break
    return quotes


def observation_references(quotes):
    # The strict provider grammar rejects some control characters in enum strings.
    # Preserve the source excerpt as data, and keep only opaque IDs in the schema.
    if not any(has_enum_control_character(quote) for quote in quotes):
        return {}
    return {f"Q{index:03d}": quote for index, quote in enumerate(quotes, 1)}


class MarketAnalysisExecutor(IntelligenceExecutor):
    module_id = ModuleId.MARKET_ANALYSIS
    executor_key = "market_analysis.v1"
    schema_version = "market_analysis.payload.v1"
    output_type = MarketOutput
    instruction = """Analyze only supplied market/customer evidence and approved predecessors.
No search, prior model knowledge, fabricated citations or external market facts.
Define the market before sizing. Preserve primary versus secondary source classes.
First-party facts describe the company's experience, not the entire market.
Fill relevant source-backed OBSERVATION slots before writing interpretations.
For explicitly required external research, use alternatives or category_structure
for an applicable supplier offering. When separate requested slots fit excerpts
from different sources, use those slots to cover the different sources.
Select the quote from external_market_observation_choices for the cited evidence ID.
In an OBSERVATION, text is exactly the selected quote or quote ID, as specified by
the schema. Never append a quote ID to prose or put one in a HYPOTHESIS or
RECOMMENDATION. Cite only the source that contains the selected quote.
Website statements describe what the page says. A foreign supplier's published
offering can illustrate an alternative without proving local availability, demand,
or market size. If no excerpt is relevant, leave the gap explicit.
Keep interpretation in separate outputs. Numbers may only occur in verbatim
supported statements, never invented TAM/SAM/SOM, growth, share or customer statistics.
For a statement with a quantity, its entire text must be an exact contiguous quote
from the cited local evidence value or parent assertion. Preserve the wording,
punctuation, units and sample limits. Put attribution in the support fields and
interpretation in separate qualitative statements. Keep source labels in citations.
The server calculates applicable sample shares separately. Never include calculated
percentages in the market findings. Do not
combine excerpts, convert counts into percentages or restate a quantity in words.
When no suitable quote fits the output, provide a qualitative hypothesis and state
the evidence gap without a quantity.
Without numerical sizing evidence, market_size_if_supported is an unknown hypothesis
without numbers. Category, demand, segments, JTBD, CEP, alternatives, opportunities
and white spaces beyond observations are hypotheses, with explicit research gaps.
Use the canonical requested names, including punctuation, as keys in outputs.
Return one statement per key. If several excerpts fit the same name, choose the
strongest or use a different key only when the excerpt supports it. No hidden reasoning."""
    limitation = "Source-backed analysis only; no autonomous search or market census. Unsupported market size, growth, share and behavior remain unknown."

    def __init__(self, *, model_call, analyzer=None, composer=None):
        super().__init__(model_call=model_call, composer=composer)
        self._analyzer = analyzer

    def output_budget_for(self, request) -> ModuleOutputBudget:
        return ModuleOutputBudget.MARKET_ANALYSIS

    def wire_schema_for(self, request, validation_schema, evidence):
        schema = deepcopy(validation_schema)
        definitions = schema["$defs"]
        statement = definitions.pop("MarketStatement")
        for variant in (statement, *statement["anyOf"]):
            variant["properties"].pop("output_name")
            variant["required"].remove("output_name")
        interpretations = deepcopy(statement)
        for variant in (interpretations, *interpretations["anyOf"]):
            variant["properties"]["kind"]["enum"] = ["HYPOTHESIS", "RECOMMENDATION"]
            variant["properties"]["text"]["description"] = (
                "Write a qualitative inference or action, without quote IDs in the text. "
                "For a reported cohort use a phrase like "
                "'the reported period' and leave its exact duration, counts and units in a sourced observation. "
                "Amounts and durations written out in words still require a verbatim source quote."
            )
        definitions["MarketInterpretation"] = interpretations
        allowed = [{"$ref": "#/$defs/MarketInterpretation"}]

        quotes = observation_quotes(request, evidence)
        references = observation_references(quotes)
        if quotes:
            for variant in (statement, *statement["anyOf"]):
                variant["properties"]["kind"]["enum"] = ["OBSERVATION"]
                variant["properties"]["text"] = {"$ref": "#/$defs/MarketObservationQuote"}
            definitions["MarketObservation"] = statement
            definitions["MarketObservationQuote"] = {"type": "string", "enum": list(references or quotes)}
            allowed.append({"$ref": "#/$defs/MarketObservation"})
        definitions["MarketFinding"] = {"anyOf": allowed}
        schema["properties"]["outputs"] = {
            "type": "object",
            "properties": {name: {"$ref": "#/$defs/MarketFinding"} for name in request.expected_outputs},
            "required": list(request.expected_outputs),
            "additionalProperties": False,
        }
        check_schema_bounds(schema)
        return schema

    def model_input_for(self, request, data, evidence, parents):
        quotes = observation_quotes(request, evidence)
        references = observation_references(quotes)
        wire_quotes = references or {quote: quote for quote in quotes}
        choices = {}
        for item in evidence:
            if item.record.source_class in _EXTERNAL_SOURCES and isinstance(item.value, str):
                matching = [key for key, quote in wire_quotes.items() if quote in item.value]
                if matching:
                    choices[item.record.evidence_id] = matching
        if choices:
            data = {**data, "external_market_observation_choices": choices}
        if references:
            data = {**data, "market_observation_quotes": references,
                    "market_observation_quote_rule": "In an OBSERVATION, text is only the quote ID. "
                    "Cite the evidence ID that lists that quote. Keep quote IDs out of interpretation text."}
        return data

    def decode_wire_payload(self, request, payload, evidence):
        references = observation_references(observation_quotes(request, evidence))
        outputs = [{"output_name": name, **payload["outputs"][name]} for name in request.expected_outputs]
        if references:
            for statement in outputs:
                if statement["kind"] == "OBSERVATION":
                    statement["text"] = references[statement["text"]]
        return {**payload, "outputs": outputs}

    async def execute(self, request):
        early = self.prepare(request)
        if early is not None:
            return early
        facts = scoped_facts(request)
        if not (facts_for(facts, "product_or_category") or facts_for(facts, "product")):
            return blocked(request, self.schema_version, BlockingReason.MISSING_BLOCKING_INPUT,
                           "Supply product_or_category")
        source_facts = (*facts_for(facts, "market_sources"), *facts_for(facts, "inline_market_excerpts"))
        targets = facts_for(facts, "market_source_urls")
        evidence = list(first_party_evidence(request, tuple(f for f in facts if f not in (*source_facts, *targets))))
        try:
            total_rows = 0
            for fact in source_facts:
                rows = plain(fact.value)
                if not isinstance(rows, list) or not rows or total_rows + len(rows) > 8:
                    raise ValueError("Supply one to eight source records")
                total_rows += len(rows)
                for index, row in enumerate(rows):
                    source = SuppliedMarketSource.model_validate(row)
                    evidence.append(LocalEvidence(EvidenceRecord(
                        stable_id("evd", request, "supplied", fact.fact_id, str(index)),
                        EvidenceSourceClass(source.source_class),
                        "Supplied source excerpt: " + source.source_reference),
                        source.excerpt, Confidence.MEDIUM, "market_sources"))
            urls = [url for fact in targets for url in plain(fact.value)]
            if targets and (any(not isinstance(plain(f.value), list) for f in targets)
                            or not 1 <= len(urls) <= 3 or any(type(url) is not str for url in urls)):
                raise ValueError("Supply one to three public source URLs")
            for url in urls:
                validate_url(url)
        except (ValueError, TypeError, ValidationError):
            return blocked(request, self.schema_version, BlockingReason.MISSING_BLOCKING_INPUT,
                           "Invalid supplied market source records or public URLs")
        if urls and (self._analyzer is None or ToolCapability.SITE_FETCH not in request.context_packet.available_tools):
            return blocked(request, self.schema_version, BlockingReason.TOOL_UNAVAILABLE,
                           "Supplied URLs require authorized injected safe site analysis")
        for index, url in enumerate(urls):
            data = await self._analyzer.analyze(url)
            for page_index, page in enumerate(data.url_summaries if data is not None else ()):
                if not page.get("ok"):
                    continue
                excerpt = complete_lines(page.get("main_text_excerpt", "").strip(), 8000)
                if not excerpt:
                    continue
                final_url = page.get("final_url", page.get("url", url))
                try:
                    validate_url(final_url)
                except UnsafeURL:
                    return blocked(request, self.schema_version, BlockingReason.AUTHORIZATION_REQUIRED,
                                   "Source returned a non-public URL")
                evidence.append(LocalEvidence(EvidenceRecord(
                    stable_id("evd", request, "page", str(index), str(page_index)),
                    EvidenceSourceClass.EXTERNAL_PRIMARY,
                    "Observed source page (its assertions are not independently verified): " + final_url),
                    excerpt, Confidence.MEDIUM, "market_sources"))
        research_keys = ("existing_customers", "internal_sales_data", "current_segments", "research", "customer_findings")
        if not source_facts and not any(e.input_key == "market_sources" for e in evidence) and not any(
                facts_for(facts, key) for key in research_keys) and not parent_claims(request):
            return blocked(request, self.schema_version, BlockingReason.MISSING_BLOCKING_INPUT,
                           "Supply market/customer findings, source excerpts or accepted upstream results")
        return await self.generate(request, tuple(evidence))

    def validate_statement(self, statement, local, parents):
        prefix = "Supplied source excerpt: "
        labels = {item.record.provenance[len(prefix):] for eid in statement.evidence_ids
                  if (item := local[eid]).record.source_class in _EXTERNAL_SOURCES
                  and item.record.provenance.startswith(prefix)}
        super().validate_statement(statement, local, parents,
                                   quantity_check=lambda text: has_market_quantity(text, labels))
        if statement.kind == "OBSERVATION":
            for eid in statement.evidence_ids:
                item = local[eid]
                if (item.record.source_class in _EXTERNAL_SOURCES
                        and (not isinstance(item.value, str) or statement.text not in item.value)):
                    raise StatementSemanticsError(SemanticRule.OBSERVATION_SUPPORT_REQUIRED)
        if statement.kind not in _MARKET_KINDS:
            raise StatementSemanticsError(SemanticRule.STRATEGY_KIND_INVALID)
        if statement.output_name == "market_size_if_supported":
            external = [local[e].value for e in statement.evidence_ids
                        if local[e].record.source_class in _EXTERNAL_SOURCES]
            # An unrelated external citation cannot turn the owner's own
            # customer numbers into evidence of market size.
            require_supported_numbers(statement.text, external,
                                      quantity_check=lambda text: has_market_quantity(text, labels))
            if not external and (statement.kind != "HYPOTHESIS" or any(c.isdigit() for c in statement.text)):
                raise ValueError("Market size without external numerical support must remain unknown")
