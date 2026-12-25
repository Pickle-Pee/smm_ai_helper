"""A ready text post and creative rationales; never generates image references."""
from copy import deepcopy
import re

from app.marketing_orchestrator.quality_gates.contracts import BlockingReason
from app.marketing_orchestrator.strategy import (
    AUDIENCE_MESSAGE_COUNT, POST_VARIANT_COUNT, VISUAL_BRIEF, key, requested_audience_message_count,
    requested_post_variant_count, requested_visual_brief,
)
from app.marketing_tools.business_quantity import item_count, quoted_prices, standalone_price
from app.module_registry import ModuleId

from .common import ExecutorOutputError, OutputFailureStage, SemanticRule, StatementSemanticsError, WireRule
from .common import BaseExecutor, blocked, facts_for, first_party_evidence, parent_claims, scoped_facts
from .creator_quantities import brief_labels, grounded_offer, has_copy_quantity
from .schemas import CreatorOutput, TextPost
from .support_schema import check_schema_bounds


_CLOCK = r"(?<![\d:])(?:[01]\d|2[0-3]):[0-5]\d(?![\d:])"
_WINDOW = re.compile(rf"({_CLOCK})\s*(?:до|по|to|[-–—])\s*({_CLOCK})", re.I)


def _visit_window(request):
    """Only public visit goals with one explicit interval on strategy variants."""
    if requested_post_variant_count(request.context_packet) is None:
        return None
    goals = facts_for(scoped_facts(request), "business_goal")
    if len(goals) != 1 or not isinstance(goals[0].value, str):
        return None
    goal = goals[0].value
    if not re.search(r"\b(?:чеков|визитов|посещений|покупок|visits|purchases)\b", goal, re.I):
        return None
    windows = _WINDOW.findall(goal)
    if len(windows) == 1 and len(re.findall(_CLOCK, goal)) == 2:
        return windows[0]
    return None


def _copy_format(request):
    entries = facts_for(scoped_facts(request), "creator_copy_format")
    return entries[0].value if entries else {}


def _audience_choices(request, count):
    """Constrain explicit parallel labels before generation, preserving their case endings."""
    targets = facts_for(scoped_facts(request), "target_or_target_hypothesis")
    if len(targets) != 1 or not isinstance(targets[0].value, str):
        return ()
    text = targets[0].value.strip().rstrip(".")
    parts = re.split(r"(?:\s+(?:и|and)|[,;])\s+(?:отдельно\s+для|separately\s+for)\s+", text, flags=re.I)
    parts[0] = re.sub(r"^(?:для|for)\s+", "", parts[0], flags=re.I)
    if (len(parts) == count == len({p.casefold() for p in parts})
            and all(re.fullmatch(r"[\w-]+(?: [\w-]+)*", p) and len(p) <= 180 for p in parts)):
        return parts
    return ()


_ACTION = re.compile(
    r"\b(?:позвоните|звоните|напишите|пишите|купите|закажите|оставьте|отправьте|запишитесь|"
    r"перейдите|забронируйте|приходите|зарегистрируйтесь|call|buy|order|subscribe|register|book)\b", re.I)


def _check_actions(value, *, cta=False):
    prose = re.sub(r"https?://\S+", "URL", value)
    if len(_ACTION.findall(prose)) > 1 or (cta and (
            len(value.splitlines()) > 1 or re.search(r"[.!?;…|/]\s*\w", prose))):
        raise ValueError("Multiple calls to action in one field")


def _bounded_copy(post, requirements):
    for name, value in post.model_dump().items():
        if (len(value) > requirements.get(name + "_max_characters", 4000)
                or len(value.split()) > requirements.get(name + "_max_words", 4000)):
            raise ValueError("Individual copy field exceeds its limit")
    _check_actions(post.headline)
    _check_actions(post.cta, cta=True)
    _check_actions(post.body)
    if requirements.get("require_cta") and not post.cta:
        raise ValueError("Missing requested CTA")
    # Provider may include the closing phrase both in body and in its dedicated field.
    ending = post.cta.rstrip(" .!?…")
    body = post.body
    if ending:
        body = re.sub(rf"(?<!\w){re.escape(ending)}[ .!?…]*$", "", body, flags=re.I).rstrip()
    if not body:
        raise ValueError("Missing copy before the closing phrase")
    text = "\n".join(filter(None, (post.headline, body, post.cta)))
    if (len(text.split()) > requirements.get("max_words", 5000)
            or len(text) > requirements.get("max_characters", 5000)):
        raise ValueError("The copy exceeds the requested length")
    if "price" in requirements and requirements["price"] not in quoted_prices(text):
        raise ValueError("Missing the supplied price")
    return {"headline": post.headline, "body": body, "cta": post.cta}


def _compose_ads(request, posts, requirements):
    """Fit complete publishable ads into the existing persisted headline/body/cta."""
    sources = CreatorExecutor._audience_sources(scoped_facts(request))
    names, headlines, bodies = set(), set(), set()
    parts = []
    window = _visit_window(request)
    for row in posts:
        if window and window not in _WINDOW.findall(row["body"]):
            raise ExecutorOutputError(stage=OutputFailureStage.SCHEMA_INVALID, wire_rule=WireRule.VISIT_WINDOW)
        audience = row.get("audience", "").strip().casefold()
        if requirements.get("distinct_audiences") and (not audience or audience in names or not any(
                re.search(rf"(?<!\w){re.escape(audience)}(?!\w)", source) for source in sources)):
            raise ValueError("Each ad needs a distinct supplied audience")
        names.add(audience)
        post = TextPost.model_validate({key: row[key] for key in ("headline", "body", "cta")})
        copy = _bounded_copy(post, requirements)
        if (len(post.headline.splitlines()) != 1 or (len(posts) > 1 and len(post.body.splitlines()) != 1)
                or re.match(r'^[«„“"][^»”“"\n]+[»”“"]\s*[—–:-]', post.body)
                or any(re.search(r"(?im)^\s*[*#_ -]*(?:(?:cta|текст|заголовок|аудитория|сегмент|бриф|body|headline)"
                                 r"[*_ ]*[:—]|вариант\s+\d+|\x60{3}|[<\[][^>\]]+[>\]])", value)
                       for value in copy.values())):
            raise ValueError("Expected public fields and a single CTA")
        headline, body = (" ".join(re.findall(r"[^\W_]+", value.casefold()))
                          for value in (post.headline, copy["body"]))
        if not headline or not body:
            raise ValueError("Empty ad")
        if headline in headlines or body in bodies:
            raise ValueError("Each ad needs a distinct headline and body")
        headlines.add(headline)
        bodies.add(body)
        parts.append(copy)
    if len(parts) == 1:
        return parts[0]
    blocks = [f"Вариант {index}\nЗаголовок: {part['headline']}\nТекст: {part['body']}"
              + (f"\nCTA: {part['cta']}" if part["cta"] else "") for index, part in enumerate(parts, 1)]
    return {"headline": "Варианты объявлений", "body": "\n\n".join(blocks), "cta": ""}


_RATIO = re.compile(r"(?<!\d)([1-9]\d?)\s*[:×]\s*([1-9]\d?)(?!\d)")
_PRODUCT_KEYS = {"product", "product_or_offer", "product_truth"}
_OFFER_KEYS = _PRODUCT_KEYS | {"confirmed_business_fact"}
_INVITATION = re.compile(
    r"\b(?:загляните|заходите|зайдите|приходите|приходи|жд[её]м|приглашаем|посетите|перерыв|"
    r"visit|come by|stop by|drop in|join us|take a break)\b", re.I,
)
_AVAILABILITY = re.compile(
    r"\b(?:предзаказ\w*|выдач\w*|забрать|работаем|открыт\w*|режим|скидк\w*|доставк\w*|"
    r"гарант\w*|бесплат\w*|подар\w*|hours|open|preorder|pick[- ]?up|discount|deliver\w*|free|guarantee\w*)\b", re.I,
)
_VARIANT_LABEL = re.compile(
    r"(?:^|\s[—–-] )(\w+) (?:вариант(?:а|ов)? (?:сообщени[яй]|поста|постов|объявлени[яй])|"
    r"(?:message|post|ad) variants?)[.:]?$", re.I,
)
_FORMAT = re.compile(
    r"\b(?:формат(?:е|а)?|соотношение сторон|баннер(?:а)?|изображени[ея]|format|aspect ratio|banner|image)\s*[:—-]?\s*$",
    re.I,
)
_EXACT_SUBJECT = re.compile(r"\b(?:ровно|exactly)\s+(\w+)\s+([^.,;!?\n]+)", re.I)


def _brief_remainder(text, instruction):
    """Check explicit composition constraints before validating other quantities."""
    ratio = _RATIO.search(instruction)
    if ratio:
        match = _RATIO.search(text)
        prefix = text[:match.start()] if match else ""
        if _RATIO.findall(text) != [ratio.groups()] or not (_RATIO.fullmatch(text.strip()) or _FORMAT.search(prefix)):
            raise StatementSemanticsError(SemanticRule.NUMERICAL_SUPPORT_REQUIRED)
        text = _RATIO.sub(" ", text, count=1)
    target = _EXACT_SUBJECT.search(instruction)
    if target and (count := item_count(target[1])):
        matches = list(_EXACT_SUBJECT.finditer(text))
        if (len(matches) != 1 or item_count(matches[0][1]) != count
                or re.search(r"\b(?:не|not)\s+$", text[:matches[0].start()], re.I)
                or matches[0][2].strip().casefold() != target[2].strip().casefold()):
            raise StatementSemanticsError(SemanticRule.NUMERICAL_SUPPORT_REQUIRED)
        text = text[:matches[0].start()] + " " + text[matches[0].end():]
    return text


_LIST_MARKER = re.compile(r"^[ \t]*([1-9]\d?)\.[ \t]+(?=[^\W\d_])", re.M)


def _without_list_markers(text):
    markers = _LIST_MARKER.findall(text)
    if len(markers) >= 2 and markers == [str(i) for i in range(1, len(markers) + 1)]:
        return _LIST_MARKER.sub("", text)
    return text


def _copy_quantities(text, sources, *, price=None, window=None, products=(), locations=()):
    """Check supplied assertions as a whole, before any server numbering."""
    if text.strip() in sources:
        return
    for line in re.split(r"(?<=[.!?])\s+|\n(?=\s*(?:цена|стоимость|price)\b)", text.strip(), flags=re.I):
        # A labelled price line needs no trailing full stop. Never split
        # arbitrary lines: "Скидка\n250 ₽" is not a standalone price.
        if price and "\n" in line and re.match(r"\s*(?:цена|стоимость|price)\b", line, re.I):
            label, rest = line.split("\n", 1)
            following = rest.lstrip()
            if (price in standalone_price(label) and following[:1].isupper()
                    and not re.match(r"(?:в|за|при|по|от|на|для|только|per|for|if|only|with)\b", following, re.I)):
                line = rest
        if line in sources or (price and price in standalone_price(line)):
            continue
        if window and _INVITATION.search(line) and not _AVAILABILITY.search(line):
            line = _WINDOW.sub(lambda m: " " if m.groups() == window else m[0], line)
        if has_copy_quantity(line) and not grounded_offer(line, products, locations):
            raise StatementSemanticsError(SemanticRule.NUMERICAL_SUPPORT_REQUIRED)


_INTERNAL_COPY = re.compile(
    r"^\s*(?:(?:целевая аудитория|сегмент|target audience|audience segment|business_goal|target_or_target_hypothesis)"
    r"\s*[:—–-]|(?:подготовить|написать|создать)\s+(?:публикацию|сообщение|пост|объявление)\b|"
    r"(?:неделя|этап)\s+\d+[.:])", re.I | re.M)


def _validate_copy(request, post, evidence, requirements):
    sources = {e.value.strip() for e in evidence if e.input_key in _OFFER_KEYS and isinstance(e.value, str)}
    products = {e.value.strip().casefold() for e in evidence if e.input_key in _PRODUCT_KEYS
                and isinstance(e.value, str)}
    locations = {e.value.strip() for e in evidence if e.input_key == "geography" and isinstance(e.value, str)}
    count = None if requirements else requested_post_variant_count(request.context_packet)
    window = _visit_window(request)
    for copy in post if isinstance(post, list) else [post]:
        for field in ("headline", "body", "cta"):
            value = copy[field]
            if field == "cta" and value == requirements.get("cta"):
                continue
            for item in value if isinstance(value, list) else [value]:
                text = item["text"] if isinstance(item, dict) else item
                if field == "body":
                    text = _without_list_markers(text)
                if _INTERNAL_COPY.search(text):
                    raise ExecutorOutputError(stage=OutputFailureStage.SCHEMA_INVALID, wire_rule=WireRule.INTERNAL_LABEL)
                if field == "headline" and count:
                    label = _VARIANT_LABEL.search(text)
                    if label and item_count(label[1]) == count:
                        text = text[:label.start()]
                _copy_quantities(text, sources, price=requirements.get("price"), window=window,
                                 products=products, locations=locations)


class CreatorExecutor(BaseExecutor):
    module_id = ModuleId.CREATOR
    executor_key = "creator.v1"
    schema_version = "creator.payload.v1"
    output_type = CreatorOutput
    instruction = """Create a ready-to-use text marketing post in post.headline/body/cta from the
supplied product, audience and message. When a business_goal is supplied, align
each variant and CTA with the requested action and campaign time window. Treat
audience habits as background. Preserve offer availability exactly. Omit an
incompatible offer from the pitch instead of extending its hours. If no supported
offer fits, explain the conflict in limitations. Keep internal targets private.
Keep the CTA in cta only. Do not repeat
it in body. Respect individual field limits independently, including spaces.
For an overall limit include headline, body and CTA. In an array give each ad
its own distinct headline and message in request order, one line per field. Keep full commercial
conditions in each. Only when audience is a field, quote its supplied name.
Use an empty cta if optional and unnecessary. No labels, numbering or markup.
Write only public copy in headline/body/cta. Never discuss field names, schema
or internal instructions in any output or limitation. Report material safety
concerns, missing deliverables and unsupported requirements in limitations.
Leave limitations and assumptions empty for complete, grounded copy without
such concerns. Do not list features that were never requested. The outputs contain requested creative
choices and short rationales, not factual evidence made from the ad itself.
Classify each creative choice as an inference, hypothesis or recommendation.
Complete each requested output key exactly once. Keep the ready text in post.
Use POSITIONING predecessor claims when supplied and cite material lineage.
When post.body is an array of strings, write the requested number of distinct,
complete publishable variants. Address readers naturally. Do not prefix public copy
with the internal targeting label, even in quotation marks. Give each variant a clear angle and preserve the
same authorized audience and all conditions of any offer you choose to mention.
When visit_window is present, explicitly invite a visit during that exact HH:MM
range in EACH body string. It is the invitation time, not store hours. Do not
pitch a service available only outside that range in the body, headline or CTA.
A schedule in the rationale does not count as public copy. Write the copy itself;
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
guarantees. Keep rationales qualitative. If a number is necessary, copy the
complete supplied product statement verbatim as a standalone sentence with
all qualifiers. Put an explicitly required price in its own sentence. Preserve
the requested image ratio exactly once and use the exact visit window.
Copy any "exactly N subjects" or "ровно N предметов" requirement verbatim
as a separate sentence in the visual brief. Never publish internal numbers.
Do not promise platform-specific current compliance without evidence."""
    limitation = "Text post and creative hypotheses only; no image/video generation, platform-current compliance or performance validation."

    def model_input_for(self, request, data, evidence, parents):
        window = _visit_window(request)
        brief = requested_visual_brief(request.context_packet)
        variants = requested_post_variant_count(request.context_packet)
        if facts_for(scoped_facts(request), "publication_language"):
            data["copy_language"] = "Russian in every public field, including headline and CTA."
        if brief or variants or request.objective.startswith("Write the ready-to-publish post requested in:"):
            data["copy_assignment"] = {
                "public": ("Only reader-facing copy. Omit targeting labels, calendars, internal metrics, "
                           "audience descriptions and plans for future writing."),
                "variants": variants,
            }
            if brief:
                data["copy_assignment"]["visual_brief"] = (
                    "Describe the actual visual. Omit historical metrics unless requested. If needed, cite the "
                    "complete statement including geography, cohort and timeframe verbatim in the brief only.")
            if window:
                data["copy_assignment"]["invitation"] = (
                    f"Invite visits during {window[0]}–{window[1]} in every version. Exclude incompatible offers.")
        return {**data, "visit_window": window} if window else data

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
        requirements = _copy_format(request)
        post = wire["$defs"]["TextPost"]
        for name, field in post["properties"].items():
            field["maxLength"] = min(field["maxLength"], requirements.get(name + "_max_characters", 4000))
        if not requirements or requirements.get("require_cta"):
            post["properties"]["cta"]["minLength"] = 1
        if "cta" in requirements:
            post["properties"]["cta"]["enum"] = [requirements["cta"]]
        if count := requirements.get("ad_count"):
            if requirements.get("distinct_audiences"):
                post["properties"]["audience"] = {"type": "string", "minLength": 1, "maxLength": 180}
                if choices := _audience_choices(request, count):
                    post["properties"]["audience"]["enum"] = choices
                post["required"].append("audience")
            if count > 1:
                # Reserve labels and separators in the bounded v1 body.
                fields = post["properties"]
                for key, maximum in (("headline", 100), ("cta", 100), ("body", 4000 // count - 250)):
                    fields[key]["maxLength"] = min(fields[key]["maxLength"], maximum)
            wire["properties"]["post"] = {"type": "array", "minItems": count, "maxItems": count,
                                          "items": {"$ref": "#/$defs/TextPost"}}
            check_schema_bounds(wire)
            return wire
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
        requirements = _copy_format(request)
        if requested_visual_brief(request.context_packet) and (
            "visual_briefs" not in request.expected_outputs or not any(e.input_key == VISUAL_BRIEF for e in evidence)
        ):
            raise ValueError("Missing requested visual brief")
        if not requirements and not payload["post"]["cta"].strip():
            raise ValueError("Missing contracted CTA")
        if facts_for(scoped_facts(request), "publication_language"):
            post = payload["post"]
            values = [post["headline"], post["cta"], *(item["text"] for item in post["body"])]
            if any(len(re.findall("[А-Яа-яЁё]", text)) <= len(re.findall("[A-Za-z]", text)) for text in values):
                raise ValueError("Expected Russian audience messages")
        if not requirements and requested_post_variant_count(request.context_packet) is not None:
            variants = [item.strip() for item in payload["post"]["body"]]
            sources = {" ".join(s.split()).rstrip(".") for s in self._audience_sources(scoped_facts(request))}
            for variant in variants:
                prefix = re.match(r'^[«„“"]([^»”“"\n]+)[»”“"]\s*[—–:-]', variant)
                if prefix and " ".join(prefix[1].casefold().split()).rstrip(".") in sources:
                    raise ExecutorOutputError(stage=OutputFailureStage.SCHEMA_INVALID, wire_rule=WireRule.INTERNAL_LABEL)
            window = _visit_window(request)
            if window and any(window not in _WINDOW.findall(item) for item in variants):
                raise ExecutorOutputError(stage=OutputFailureStage.SCHEMA_INVALID, wire_rule=WireRule.VISIT_WINDOW)
            _validate_copy(request, payload["post"], evidence, requirements)
            normalized = {" ".join(re.findall(r"\w+", item.casefold())) for item in variants}
            if "" in normalized or len(normalized) != len(variants):
                raise ExecutorOutputError(stage=OutputFailureStage.SCHEMA_INVALID, wire_rule=WireRule.DISTINCT_POSTS)
            body = "\n\n".join(f"Вариант {index}\n{item}" for index, item in enumerate(variants, 1))
            return {**payload, "post": {**payload["post"], "body": body}}
        _validate_copy(request, payload["post"], evidence, requirements)
        if requirements.get("ad_count"):
            return {**payload, "post": _compose_ads(request, payload["post"], requirements)}
        if requirements:
            return {**payload, "post": _bounded_copy(TextPost.model_validate(payload["post"]), requirements)}
        if requested_audience_message_count(request.context_packet) is None:
            return payload
        sources = self._audience_sources(scoped_facts(request))
        entries = [(item["audience"].strip(), item["text"].strip()) for item in payload["post"]["body"]]
        names = [name.casefold() for name, _ in entries]
        for name in names:
            if len(name.splitlines()) != 1 or not any(
                re.search(rf"(?<!\w){re.escape(name)}(?!\w)", source) for source in sources
            ):
                raise ExecutorOutputError(stage=OutputFailureStage.SCHEMA_INVALID, wire_rule=WireRule.AUDIENCE_NOT_GROUNDED)
        if any(re.search(rf"(?<!\w){re.escape(name)}(?!\w)", other) for index, name in enumerate(names)
               for other in names[:index] + names[index + 1:]):
            raise ExecutorOutputError(stage=OutputFailureStage.SCHEMA_INVALID, wire_rule=WireRule.AUDIENCE_OVERLAP)
        messages = {re.sub(r"\s+", " ", text.casefold()) for _, text in entries}
        if len(messages) != len(entries) or "" in messages:
            raise ExecutorOutputError(stage=OutputFailureStage.SCHEMA_INVALID, wire_rule=WireRule.DISTINCT_MESSAGES)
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
            AUDIENCE_MESSAGE_COUNT, POST_VARIANT_COUNT, "creator_copy_format", "publication_language",
        }))
        return await self.generate(request, evidence)

    def validate_statement(self, statement, local, parents):
        cited = [local[eid] for eid in statement.evidence_ids]
        sources = {e.value.strip() for e in cited if e.input_key in _OFFER_KEYS and isinstance(e.value, str)}
        text = statement.text
        if statement.output_name == "visual_briefs":
            for item in local.values():
                if item.input_key == VISUAL_BRIEF:
                    text = _brief_remainder(text, item.value[0])
                    text = brief_labels(text, item.value[0], cited)
        _copy_quantities(text, sources)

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
