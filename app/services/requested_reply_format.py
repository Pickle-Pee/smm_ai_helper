"""Recognize explicit answer-shape instructions in the current user turn."""

import re
from dataclasses import dataclass


_NUMBERS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "один": 1, "одно": 1, "одним": 1, "два": 2, "двумя": 2,
    "три": 3, "тремя": 3, "четыре": 4, "пять": 5,
}
_NUMBER = r"[1-9][0-9]?|" + "|".join(_NUMBERS)
_SENTENCES = re.compile(rf"\b({_NUMBER})\s+(?:(?:short|коротк\w*)\s+)?(?:sentences?|предложени\w*)\b")
_ITEMS = re.compile(rf"\b({_NUMBER})\s+(?:(?:short|bullet|коротк\w*|кратк\w*)\s+)?(?:points?|bullets?|items?|пункт\w*)\b")
_WORDS = re.compile(r"\b(?:до|не более|up to|at most|no more than|under)\s+([1-9][0-9]{0,2})\s+(?:слов\w*|words?)\b")
_ACTION = re.compile(r"\b(?:one|single|один|одно)\s+(?:(?:specific|concrete|конкретн\w*|главн\w*|приоритетн\w*)\s+)?(?:action|recommendation|priority|tip|действие|совет|приоритет|шаг)\b")
_ONLY_TABLE = re.compile(r"\b(?:только\s+таблиц\w*|(?:a\s+)?table\s+only|only\s+(?:a\s+)?table)\b")
_ONLY_LIST = re.compile(r"\b(?:только\s+спис\w*|(?:a\s+)?list\s+only|only\s+(?:a\s+)?list)\b")
_DIRECT = re.compile(r"\b(?:кратко|коротко|краткое\s+резюме|короткое\s+резюме|без\s+(?:пояснений|уточнений)|briefly|brief\s+summary|short\s+summary|no\s+(?:explanations|follow-ups))\b")
_CONCEPT_QUESTION = re.compile(
    r"^(?:что\s+такое\b|what\s+(?:is|are)\b|"
    r"объясни(?:те)?,?\s+(?:что\s+такое|зачем|как\s+работа\w*)\b|"
    r"explain\s+(?:what|why|how)\b|(?:сравни(?:те)?|compare)\s+(?:\w+\s+){0,3}(?:метрик\w*|metrics?)\b)"
)
_FULL_STRATEGY = re.compile(
    r"\b(?:(?:full|detailed|comprehensive)\s+(?:marketing\s+)?strategy|"
    r"(?:подробн\w*|полноценн\w*|разв[её]рнут\w*)\s+(?:маркетингов\w*\s+)?стратеги\w*|"
    r"(?:составь|разработай|подготовь)\s+(?:маркетингов\w*\s+)?стратеги\w*|"
    r"(?:build|develop|write|create)\s+(?:a\s+)?(?:marketing\s+)?strategy)\b"
)
_LIST_ITEM = re.compile(r"^(?:[-•*]|\d{1,2}[.)])\s+\S")
_SENTENCE_END = re.compile(r"[.!?]+(?=\s|$)")
_TABLE_RULE = re.compile(r"^\|?(?:\s*:?-{2,}:?\s*\|)+\s*(?::?-{2,}:?\s*)?$")


def _quantity(pattern: re.Pattern, text: str) -> int | None:
    match = pattern.search(text)
    if match is None:
        return None
    count = match.group(1)
    return int(count) if count.isdigit() else _NUMBERS[count]


@dataclass(frozen=True)
class RequestedReplyFormat:
    sentences: int | None = None
    items: int | None = None
    max_words: int | None = None
    one_action: bool = False
    table_only: bool = False
    list_only: bool = False

    @classmethod
    def from_text(cls, text: str) -> "RequestedReplyFormat | None":
        text = text.casefold()
        shape = cls(
            sentences=_quantity(_SENTENCES, text), items=_quantity(_ITEMS, text),
            max_words=_quantity(_WORDS, text), one_action=bool(_ACTION.search(text)),
            table_only=bool(_ONLY_TABLE.search(text)), list_only=bool(_ONLY_LIST.search(text)),
        )
        return shape if shape != cls() or _DIRECT.search(text) else None

    @staticmethod
    def asks_for_full_strategy(text: str) -> bool:
        return bool(_FULL_STRATEGY.search(text.casefold()))

    @staticmethod
    def asks_about_a_concept(text: str) -> bool:
        return bool(_CONCEPT_QUESTION.match(text.strip().casefold()))

    @property
    def separates_action_and_points(self) -> bool:
        return self.one_action and self.items is not None and not (self.table_only or self.list_only)

    def response_properties(self) -> dict:
        if not self.separates_action_and_points:
            return {"reply": {"type": "string"}}
        return {
            "action": {"type": "string"},
            "points": {"type": "array", "items": {"type": "string"},
                       "minItems": self.items, "maxItems": self.items},
        }

    def render(self, response: dict) -> str:
        if not self.separates_action_and_points:
            reply = response.get("reply")
            return reply if isinstance(reply, str) else ""
        action, points = response.get("action"), response.get("points")
        if not isinstance(points, list) or len(points) != self.items:
            return ""
        lines = [action, *points]
        if any(not isinstance(line, str) or not line.strip() or len(line.splitlines()) != 1 for line in lines):
            return ""
        return "\n".join([action.strip(), *("- " + point.strip() for point in points)])

    def instructions(self, *, structured_action: bool = False) -> str:
        parts = []
        if self.one_action:
            parts.append("Give exactly one concrete action or priority. Any requested bullets must explain or implement that same action.")
        if self.sentences is not None:
            parts.append("Use exactly one sentence." if self.sentences == 1
                         else f"Use exactly {self.sentences} sentences.")
        if self.items is not None:
            if self.separates_action_and_points and structured_action:
                parts.append(f"Use the action field for the single action and the points array for exactly {self.items} "
                             "supporting points. Put each field on one line with no numbering, list marks, or preface; "
                             "the server adds list marks.")
            else:
                parts.append(f"Use exactly {self.items} list points with a dash at the beginning of each line.")
                if self.separates_action_and_points:
                    parts.append("Write the action in one line before the list, with no other prose.")
        if self.max_words is not None:
            parts.append(f"Use at most {self.max_words} words in total.")
        if self.table_only:
            parts.append("Return only one plain-text pipe-delimited table, including its header and rows.")
        if self.list_only:
            parts.append("Return only list items, starting each line with a dash.")
        return " ".join(parts)

    def accepts(self, reply: str) -> bool:
        lines = [line.strip() for line in reply.splitlines() if line.strip()]
        try:
            units = len(reply.encode("utf-16-le")) // 2
        except UnicodeEncodeError:
            return False
        if not lines or units > 3500:
            return False
        if self.max_words is not None and len(re.findall(r"\b\w+(?:[-–]\w+)*\b", reply)) > self.max_words:
            return False
        if self.sentences is not None:
            plain = re.sub(r"https?://\S+|(?m:^\s*\d+[.)]\s+)", "", reply).strip()
            if len(_SENTENCE_END.findall(plain)) + int(bool(plain) and plain[-1] not in ".!?") != self.sentences:
                return False
        if self.table_only:
            rows = [line.strip().strip("|").split("|") for line in lines if not _TABLE_RULE.fullmatch(line)]
            return len(rows) >= 2 and len(rows[0]) >= 2 and all(len(row) == len(rows[0]) for row in rows)
        if self.items is not None or self.list_only:
            bullets = [bool(_LIST_ITEM.match(line)) for line in lines]
            count = sum(bullets)
            lead = self.one_action and not self.list_only
            return (count > 0 and (self.items is None or count == self.items)
                    and (bullets == [False, *([True] * count)] if lead else count == len(lines)))
        return True
