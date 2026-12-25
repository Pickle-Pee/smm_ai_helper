"""Source-bound rendering for Case Mentor follow-ups."""
import hashlib
import re
import unicodedata
from dataclasses import dataclass

from pydantic import Field

from .api_contracts import StrictDTO, Text
from .mentor_contracts import MentorFocus, PublicationAction
from .mentor_grounding import MentorGroundingError, _ONE_OFF
from .mentor_metrics import analyze_metrics

_MAX_SOURCES = 24
_MAX_SOURCE_LENGTH = 1600
# A restricted display normalization. Keep the enclosing report, including
# subjects, periods, hedges, ranges and conditions, intact.
_RUBLES = re.compile(r"(?<=\d)[ \u00a0\u202f]+рублей\b", re.I)


def contains_quantity(text: str, quantity_check) -> bool:
    if any(char.isnumeric() for char in text):
        return True
    text = unicodedata.normalize("NFKC", text)
    text = "".join(char for char in text if unicodedata.category(char) != "Cf")
    return quantity_check(text) or bool(_ONE_OFF.search(text))


# These complete trailing sentences affect the answer task only. Extraction
# stops at the first other sentence, including qualifications and corrections.
FACTUAL_UPDATE = re.compile(
    r"(?:обнови(?:те)? (?:сравнение|таблицу|данные|значение|показатель)"
    r"(?: без (?:заполнения неизвестных полей|новых (?:фактов|данных)|догадок))?"
    r"|update (?:the )?(?:comparison|table|figures))\.?", re.I
)
_REPLY_DIRECTIVE = re.compile(r"ответь (?:одним предложением(?:, без пояснений)?|только таблицей|только списком)\.", re.I)


def user_statement(text):
    parts = re.split(r"(?<=\.)\s+", text)
    while len(parts) > 1 and (_REPLY_DIRECTIVE.fullmatch(parts[-1])
                              or FACTUAL_UPDATE.fullmatch(parts[-1])):
        parts.pop()
    return " ".join(parts)


class InvalidQualitativeBlock(MentorGroundingError):
    """The provider returned an empty or quantitative qualitative block."""


class InvalidReplyFormat(MentorGroundingError):
    """A complete grounded response does not fit the requested format."""


class AnswerBlock(StrictDTO):
    text: Text | None
    evidence_id: str | None


class StructuredMentorGeneration(StrictDTO):
    focus: MentorFocus
    blocks: list[AnswerBlock] = Field(min_length=1, max_length=12)


class ScopedStructuredMentorGeneration(StructuredMentorGeneration):
    actions: list[PublicationAction] = Field(max_length=24)


@dataclass(frozen=True)
class Evidence:
    evidence_id: str
    source: str
    text: str

    def render(self) -> str:
        # Quotes are attributed reports. Even a question containing a hypothetical
        # value is only cited as a question, with its original punctuation.
        punctuation = "" if self.text.endswith((".", "!", "?")) else "."
        return f"{self.source}: «{self.text}»{punctuation}"


def display_statement(value):
    return _RUBLES.sub(" ₽", " ".join(line.strip() for line in value.splitlines()))


def evidence_catalog(packet, *, quantity_check, bounded=True, current_report=None) -> dict[str, Evidence]:
    """Collect complete, bounded source blocks from the already authorized packet."""
    candidates = [("Из вашего запроса", current_report or user_statement(packet["current_question"]))]
    candidates.extend(("Вводные сохранённой стратегии", value) for value in packet["reported_inputs"])
    candidates.extend(("Из вашего предыдущего запроса", user_statement(item["user"])) for item in reversed(packet["dialogue"]))
    for report in reversed(packet["feedback"]):
        # Keep notes, results and their context together. Never splice in
        # calculations from truncated or provider-supplied data.
        if not report["truncated"]:
            statement = " / ".join(filter(None, (report["notes"], report["metrics"])))
            candidates.append(("Ваш отчёт", statement))
            analysis = analyze_metrics(report["metrics"], report["notes"])
            labels = {"cost_per_lead": "стоимость заявки", "cost_per_sale": "стоимость продажи",
                      "lead_to_sale_conversion": "конверсия заявок в продажи"}
            if analysis["calculations"]:
                results = "; ".join(f"{labels[key]} — {value}" for key, value in analysis["calculations"].items())
                candidates.append(("Расчёт по вашему отчёту", f"{statement} / {results}"))
    catalog = {}
    seen = set()
    for source, value in candidates:
        if bounded and len(catalog) == _MAX_SOURCES:
            break
        if not (value and len(value) <= _MAX_SOURCE_LENGTH and contains_quantity(value, quantity_check)):
            continue
        if any(unicodedata.category(char) in {"Cf", "Cs"} for char in value):
            continue
        # Preserve text and punctuation. Flatten line boundaries so data cannot
        # introduce a new list item, table row or unattributed paragraph.
        shown = display_statement(value)
        if (source, shown) in seen:
            continue
        seen.add((source, shown))
        identity = "\0".join((packet["run_id"], packet["current_question"], source, shown))
        identifier = "e_" + hashlib.sha256(identity.encode()).hexdigest()[:20]
        catalog[identifier] = Evidence(identifier, source, shown)
    return catalog


_RECOVERY_WORD = re.compile(r"[\w]+", re.UNICODE)


def qualitative_recovery_packet(packet, *, quantity_check):
    """Keep qualitative context for a completed response that quoted a quantity."""
    def omit_values(value):
        if isinstance(value, str):
            return _RECOVERY_WORD.sub(
                lambda token: "[скрыто]" if contains_quantity(token[0], quantity_check) else token[0], value,
            )
        if isinstance(value, (tuple, list)):
            return [omit_values(item) for item in value]
        if isinstance(value, dict):
            return {key: omit_values(item) for key, item in value.items()}
        return value if isinstance(value, bool) or value is None else "[скрыто]"

    fields = ("accepted_case", "reported_inputs", "feedback", "dialogue", "channel_scope", "operating_limits")
    return {
        "current_question": packet["current_question"],
        "trust": packet["trust"],
        "qualitative_recovery": True,
        **{key: omit_values(packet[key]) for key in fields if key in packet},
    }


def response_schema(catalog, generation=StructuredMentorGeneration):
    schema = generation.model_json_schema()
    properties = schema["$defs"]["AnswerBlock"]["properties"]
    properties["text"]["description"] = "Qualitative advice only. Null when citing numeric evidence."
    for option in properties["text"]["anyOf"]:
        if option["type"] == "string":
            option["pattern"] = "^[^0-9]+$"
    properties["evidence_id"] = (
        {"anyOf": [{"type": "string", "enum": list(catalog)}, {"type": "null"}],
         "description": "Choose the current evidence ID for any relevant reported quantity."}
        if catalog else {"type": "null"}
    )
    return schema


def render_single_sentence(parts: list[str], shape) -> str | None:
    if shape.sentences != 1 or shape.table_only or shape.items or shape.list_only:
        return None
    # Keep every part and its attribution. Move only trailing periods into
    # the enclosing sentence. The format validator still checks the result.
    inline = " — ".join(re.sub(r"\.(»)?$", r"\1", part) for part in parts) + "."
    return inline if shape.accepts(inline) else None


def render_answer(generation, catalog, reply_format, *, quantity_check, coverage=None) -> list[str]:
    paragraphs = []
    used = set()
    for block in generation.blocks:
        if block.evidence_id is None:
            if block.text is None or contains_quantity(block.text, quantity_check):
                raise InvalidQualitativeBlock("structured_qualitative_block_required")
            paragraphs.append(block.text)
            continue
        record = catalog.get(block.evidence_id)
        if (block.text is not None or record is None or block.evidence_id in used or coverage is not None
                or (reply_format is not None and reply_format.table_only)):
            raise MentorGroundingError("structured_evidence_selection_invalid")
        used.add(block.evidence_id)
        value = record.render()
        if reply_format is not None and (reply_format.items or reply_format.list_only):
            value = "- " + value
        paragraphs.append(value)
    # Detect quantities split across separate qualitative blocks.
    if contains_quantity(" ".join(block.text or "" for block in generation.blocks), quantity_check):
        raise InvalidQualitativeBlock("structured_qualitative_quantity")
    if coverage is not None:
        return coverage.render(catalog, reply_format, prose=[block.text for block in generation.blocks if block.text])
    if reply_format is not None:
        single_prose = (reply_format.sentences == 1
                        and not (reply_format.table_only or reply_format.items or reply_format.list_only))
        if single_prose and len(paragraphs) > 1:
            if not reply_format.one_action or len(paragraphs) - len(used) == 1:
                inline = render_single_sentence(paragraphs, reply_format)
                if inline is not None:
                    return [inline]
            raise InvalidReplyFormat("structured_reply_format")
        if not reply_format.accepts("\n".join(paragraphs)):
            raise InvalidReplyFormat("structured_reply_format")
    return paragraphs
