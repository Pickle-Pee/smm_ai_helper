"""Recognize explicit answer-shape instructions in the current user turn."""

import re
from dataclasses import dataclass


_NUMBERS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "один": 1, "одно": 1, "одним": 1, "два": 2, "двумя": 2,
    "три": 3, "тремя": 3, "четыре": 4, "пять": 5,
}
_NUMBER = r"[1-9][0-9]?|" + "|".join(_NUMBERS)
_SENTENCE_LANGUAGE = re.compile(
    r"(?:^|(?<=[.!?;\n]))[ \t]*(?:please[,]?\s+)?"
    r"(?:(?:answer|reply|respond|explain|summarize)\s+in|in|write|give|use)"
    rf"\s+({_NUMBER})\s+(?:short\s+)?(english|russian)\s+(sentences?)\b"
)
_SENTENCE_NUMBERS = {
    **_NUMBERS, "одном": 1, "двух": 2, "трех": 3, "трёх": 3, "четырех": 4, "четырёх": 4, "пяти": 5,
}
_SENTENCES = re.compile(
    rf"\b([1-9][0-9]?|{'|'.join(_SENTENCE_NUMBERS)})\s+(?:(?:short|коротк\w*)\s+)?"
    r"(?:sentences?|предложени\w*)\b")
_QUOTED_COPY = re.compile(r'«[^»\n]*»|„[^“\n]*“|“[^”\n]*”|"[^"\n]*"')
_SENTENCE_INSTRUCTION = re.compile(
    r"(?:^|[.!?;:,\n]|\b(?:(?:ответь|отвечай|дай|напиши|объясни)(?:те)?|ответ|теперь|коротко|кратко|now|briefly|"
    r"answer|reply|respond|write|give|use|explain|describe|summarize|tell)\b(?:[^.!?;\n]*\b(?:в|in|with))?)\s*"
    r"(?:(?:в|in|with|ровно|только|only|exactly|just)\s+)*$")
_PAST_ANSWER = re.compile(r"\b(?:раньше|прежде|отвечал\w*|ответ\s+был|(?:answer|reply)\s+(?:was|contained))\b")
_NEGATED_ANSWER = re.compile(r"\b(?:не|not|don['’]t|never)\s*$")
_ITEMS = re.compile(rf"\b({_NUMBER})\s+(?:(?:short|bullet|коротк\w*|кратк\w*)\s+)?(?:points?|bullets?|items?|пункт\w*)\b")
_WORD_COUNTS = {
    **_NUMBERS, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11,
    "twelve": 12, "fifteen": 15, "twenty": 20, "шесть": 6, "семь": 7, "восемь": 8, "девять": 9,
    "десять": 10, "одиннадцать": 11, "двенадцать": 12, "пятнадцать": 15, "двадцать": 20,
    "двух": 2, "трех": 3, "трёх": 3, "четырех": 4, "четырёх": 4, "пяти": 5, "шести": 6,
    "семи": 7, "восьми": 8, "девяти": 9, "десяти": 10,
}
_WORD_COUNT = r"([1-9][0-9]{0,2}|" + "|".join(_WORD_COUNTS) + r")\s+(?:слов(?:а|о|ами|ах)?|words?)\b"
_WORDS = re.compile(r"\b(?:до|максимум(?:\s+в)?|не более(?: чем)?|не длиннее|up to|at most|no more than|under)\s+" + _WORD_COUNT)
_HEADLINES = re.compile(
    rf"^\s*(?:пожалуйста,?\s+)?(?:дай|предложи|напиши|придумай|составь)(?:те)?\s+"
    rf"({_NUMBER})\s+(?:вариант(?:а|ов)?\s+)?заголов(?:ок|ка|ков)\b"
)
_EACH_LIMIT = re.compile(r"\bкажд(?:ый|ого)\s+(?:заголовок\s+)?(?:до|не более|не длиннее)\s+" + _WORD_COUNT)
_PRICE = re.compile(r"[₽€$£]|\b(?:цен(?:а|ы|у|е|ой)?|стоимост\w*|руб(?:л[ьяейю]\w*)?|скидк\w*)\b|\d\s*р\b", re.I)
_EXACT_WORDS = re.compile(r"\b(?:ровно|exactly)\s+" + _WORD_COUNT)
_ENGLISH = re.compile(r"\b(?:по[- ]английски|на английском(?: языке)?|in english)\b")
_RUSSIAN = re.compile(r"\b(?:по[- ]русски|на русском(?: языке)?|in russian)\b")
_ACTION = re.compile(r"\b(?:one|single|один|одно)\s+(?:(?:specific|concrete|конкретн\w*|главн\w*|приоритетн\w*)\s+)?(?:action|recommendation|priority|tip|действие|совет|приоритет|шаг)\b")
_ONLY_TABLE = re.compile(r"\b(?:только\s+таблиц\w*|(?:a\s+)?table\s+only|only\s+(?:a\s+)?table)\b")
_TABLE_NUMBERS = {**_NUMBERS, "одного": 1, "одной": 1, "двух": 2, "трех": 3, "трёх": 3,
                  "четырех": 4, "четырёх": 4, "пяти": 5}
_TABLE_NUMBER = r"[1-9][0-9]?|" + "|".join(_TABLE_NUMBERS)
_TABLE_DIMENSIONS = re.compile(r"^\s*,?\s*(?:из|на|с|в|with|of)\s+([^.!?;\n]+)")
_TABLE_COLUMNS = re.compile(rf"\b({_TABLE_NUMBER})\s+(?:columns?|столб\w*)\b")
_TABLE_ROWS = re.compile(rf"\b({_TABLE_NUMBER})\s+(?:rows?|строк\w*)\b")
_TABLE_DATA_ROWS = re.compile(rf"\b({_TABLE_NUMBER})\s+(?:data\s+rows?|строк\w*\s+данных)\b")
_DAILY_CALENDAR = re.compile(
    rf"^\s*(?:пожалуйста,?\s+)?(?:составь|подготовь|сделай|дай)(?:те)?\s+"
    rf"(?:календарь (?:публикаций|постов|контента)|контент[ -]?план)\b"
    rf"[^.!?;\n]{{0,150}}?\bна\s+({_TABLE_NUMBER})\s+(?:день|дня|дней)\b"
)
_DATED_TABLE = re.compile(
    rf"(?:^|[.!?;\n])\s*таблица из ({_TABLE_NUMBER}) строк\w*(?: данных)?\s*:\s*"
    r"(дата(?:,\s*[\w-]+(?: +[\w-]+){0,3}){1,9})\s*(?:[.!?;\n]|$)"
)
_ONLY_LIST = re.compile(r"\b(?:только\s+(?:маркированн\w*\s+)?спис\w*|(?:a\s+)?list\s+only|only\s+(?:a\s+)?list)\b")
_DIRECT = re.compile(r"\b(?:кратко|коротко|краткое\s+резюме|короткое\s+резюме|без\s+(?:пояснений|уточнений)|briefly|brief\s+summary|short\s+summary|no\s+(?:explanations|follow-ups))\b")
_ONE_QUESTION = re.compile(
    r"\b(?:(?:одной\s+(?:короткой\s+)?фразой|одним\s+(?:коротким\s+)?предложением)\s+"
    r"в\s+(?:форме|виде)\s+вопроса|as\s+(?:one|a\s+single)\s+question)\b"
)
_NAME_ONLY = re.compile(
    r"\b(?:только\s+названи\w*\s+(?:метрик\w*|показател\w*)|"
    r"(?:only|just)\s+the\s+(?:name\s+of\s+the\s+metric|metric\s+name))\b"
)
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
_CHANGE_FORMAT = re.compile(
    r"^(?:(?:теперь|now)[,\s]+)?(?:(?:смени(?:те)?|измени(?:те)?|поменяй(?:те)?)\s+формат|"
    r"(?:change|switch)\s+(?:the\s+)?format)\b"
)
_SAME_TASK = re.compile(
    r"\b(?:по\s+той\s+же\s+задаче|на\s+ту\s+же\s+тему|предыдущ\w*\s+ответ\w*|"
    r"(?:the\s+)?same\s+(?:task|topic)|(?:the\s+)?previous\s+answer)\b"
)
_FORMAT_ONLY_FOLLOWUP = re.compile(
    r"(?:теперь[\s,]+)?(?:смени|измени|поменяй)(?:те)?\s+формат"
    r"(?:\s+по той же задаче\s*:\s*|\s*:\s*по той же задаче\s+)"
    r"(?:дай(?:те)?\s+)?один\s+совет\s+одним\s+предложением\s+до\s+[1-9][0-9]{0,2}\s+слов\.?"
)
_CHOOSE_PRIOR_OPTION = re.compile(
    r"(?:а\s+)?(?:теперь[\s,]+)?(?:назови(?:те)?|выбери(?:те)?)\s+"
    r"(?:самый\s+подходящий|лучший)\s+(?:вариант\s+)?из\s+"
    r"(?:этих|предложенных|перечисленных)\s+вариантов[.!?]?"
    r"(?:\s+ответь(?:те)?\s+одним\s+предложением(?:,\s*без\s+списка)?[.!?]?)?"
)
_WORD_TOKEN = re.compile(r"\b\w+(?:[-–]\w+)*\b")
_PLAIN_PROSE = re.compile(r"\b(?:без\s+таблиц\w*,\s*списк\w*|without\s+tables?\s+(?:or|and)\s+lists?)\b")
_LIST_ITEM = re.compile(r"^(?:[-•*]|\d{1,2}[.)])\s+(?=\S)")
_SENTENCE_END = re.compile(r"[.!?]+(?=\s|$)")
_TABLE_RULE = re.compile(r"^\|?(?:\s*:?-{2,}:?\s*\|)+\s*(?::?-{2,}:?\s*)?$")


_LIST_INSTRUCTION = re.compile(
    r"\b(?:list|give|suggest|provide|return|include|write|show|name|(?:answer|reply|respond) (?:in|with)|list (?:of|with))"
    r"\s+(?:me\s+)?(?:(?:exactly|only|just)\s+)?$"
)
_SYMBOL = r"(?:[—–-]|[₽€$£%][.,!?]?)"


def _sentence_count(text: str) -> int | None:
    # A description of earlier copy or a count of commercial offers is not
    # a request for a bounded answer. Instrumental forms can follow a topic.
    for match in _SENTENCES.finditer(text):
        prefix = text[max(0, match.start() - 150):match.start()]
        clause = re.split(r"[.!?;,\n]", prefix)[-1]
        instruction = _SENTENCE_INSTRUCTION.search(prefix)
        if instruction:
            if _NEGATED_ANSWER.search(prefix[:instruction.start()]) or _PAST_ANSWER.search(instruction[0]):
                continue
        elif not match[0].endswith(("предложением", "предложениями")) or _PAST_ANSWER.search(clause):
            continue
        if not _NEGATED_ANSWER.search(prefix):
            return _quantity(_SENTENCES, match[0], _SENTENCE_NUMBERS)
    return None


def _item_count(text: str) -> int | None:
    for match in _ITEMS.finditer(text):
        # Bare inventory counts are not a request for a list.
        if (re.search(r"\bitems?$", match[0]) and not _LIST_INSTRUCTION.search(text[:match.start()])
                and not re.search(r"\b(?:short|bullet)\s+items?$", match[0])):
            continue
        return _quantity(_ITEMS, match[0])
    return None


def _word_part(value) -> bool:
    if not isinstance(value, str) or not re.fullmatch(rf"(?:\S+|{_SYMBOL} \S+|\S+ {_SYMBOL})", value):
        return False
    return len(_WORD_TOKEN.findall(value)) == 1 or bool(re.fullmatch(_SYMBOL, value))


def _quantity(pattern: re.Pattern, text: str, numbers: dict[str, int] = _NUMBERS) -> int | None:
    match = pattern.search(text)
    if match is None:
        return None
    count = match.group(1)
    return int(count) if count.isdigit() else numbers[count]


@dataclass(frozen=True)
class RequestedReplyFormat:
    sentences: int | None = None
    items: int | None = None
    max_words: int | None = None
    one_action: bool = False
    table_only: bool = False
    list_only: bool = False
    plain_prose: bool = False
    table_columns: int | None = None
    table_rows: int | None = None
    name_only: bool = False
    one_question: bool = False
    exact_words: bool = False
    language: str | None = None
    headline_words: int | None = None
    exclude_price: bool = False

    @classmethod
    def from_text(cls, text: str) -> "RequestedReplyFormat | None":
        text = _QUOTED_COPY.sub(" ", text.casefold())
        # Canonicalize explicit output instructions before counting sentences.
        text = _SENTENCE_LANGUAGE.sub(r"in \1 \3 in \2", text)
        table = _ONLY_TABLE.search(text)
        dimensions = _TABLE_DIMENSIONS.match(text[table.end():]) if table else None
        sizes = dimensions.group(1) if dimensions else ""
        data_rows = _quantity(_TABLE_DATA_ROWS, sizes, _TABLE_NUMBERS)
        columns = _quantity(_TABLE_COLUMNS, sizes, _TABLE_NUMBERS)
        # When a daily calendar names its columns and specifies one row
        # per day, the header is additional. Preserve ordinary table counts.
        if not table and (days := _quantity(_DAILY_CALENDAR, text, _TABLE_NUMBERS)):
            dated = _DATED_TABLE.search(text)
            if dated and _quantity(_TABLE_ROWS, dated[0], _TABLE_NUMBERS) == days:
                table = dated
                data_rows = days
                columns = len(dated[2].split(","))
        exact = _quantity(_EXACT_WORDS, text, _WORD_COUNTS)
        english, russian = bool(_ENGLISH.search(text)), bool(_RUSSIAN.search(text))
        # A headline-only list has a per-item limit, not a budget for a full post.
        headlines = _quantity(_HEADLINES, text)
        per_item = _quantity(_EACH_LIMIT, text, _WORD_COUNTS)
        if (headlines and per_item and re.search(r"\bсписком\b", text)
                and not re.search(r"\b(?:пост|объявлени|текст|описани|призыв|стратеги|cta\b)\w*", text)):
            return cls(items=headlines, list_only=True, headline_words=per_item,
                       language=None if english == russian else "English" if english else "Russian",
                       exclude_price=bool(re.search(r"\b(?:не упоминай(?:те)? цену|без цены)\b", text)))
        shape = cls(
            sentences=_sentence_count(text), items=_item_count(text),
            max_words=exact or _quantity(_WORDS, text, _WORD_COUNTS), exact_words=exact is not None,
            language=None if english == russian else "English" if english else "Russian",
            one_action=bool(_ACTION.search(text)),
            table_only=bool(table), list_only=bool(_ONLY_LIST.search(text)),
            plain_prose=bool(_PLAIN_PROSE.search(text)),
            table_columns=columns,
            table_rows=data_rows + 1 if data_rows is not None else _quantity(_TABLE_ROWS, sizes, _TABLE_NUMBERS),
            name_only=bool(_NAME_ONLY.search(text)),
            one_question=bool(_ONE_QUESTION.search(text)),
        )
        return shape if shape != cls() or _DIRECT.search(text) else None

    @classmethod
    def requests_bounded_reply(cls, text: str) -> bool:
        shape = cls.from_text(text)
        # A language preference alone does not reduce the requested scope.
        return shape is not None and (shape != cls(language=shape.language) or bool(_DIRECT.search(text.casefold())))

    @staticmethod
    def asks_for_full_strategy(text: str) -> bool:
        return bool(_FULL_STRATEGY.search(text.casefold()))

    @staticmethod
    def asks_about_a_concept(text: str) -> bool:
        return bool(_CONCEPT_QUESTION.match(text.strip().casefold()))

    @staticmethod
    def asks_to_reformat_prior_answer(text: str) -> bool:
        normalized = text.strip().casefold()
        return bool(_CHANGE_FORMAT.match(normalized) and _SAME_TASK.search(normalized))

    @staticmethod
    def is_format_only_followup(text: str) -> bool:
        return bool(_FORMAT_ONLY_FOLLOWUP.fullmatch(text.strip().casefold()))

    @staticmethod
    def chooses_from_prior_options(text: str) -> bool:
        return bool(_CHOOSE_PRIOR_OPTION.fullmatch(text.strip().casefold()))

    @classmethod
    def refers_to_prior_answer(cls, text: str) -> bool:
        return cls.asks_to_reformat_prior_answer(text) or cls.chooses_from_prior_options(text)

    @classmethod
    def is_bounded_prior_followup(cls, text: str) -> bool:
        return cls.is_format_only_followup(text) or cls.chooses_from_prior_options(text)

    @property
    def separates_action_and_points(self) -> bool:
        return self.one_action and self.items is not None and not (self.table_only or self.list_only)

    @property
    def uses_word_array(self) -> bool:
        return (self.max_words is not None
                and not (self.sentences or self.items or self.one_action or self.table_only or self.list_only
                         or self.plain_prose or self.name_only or self.one_question))

    def response_properties(self) -> dict:
        if self.uses_word_array:
            return {"words": {"type": "array", "items": {"type": "string"},
                              "minItems": self.max_words if self.exact_words else 1, "maxItems": self.max_words}}
        if not self.separates_action_and_points:
            return {"reply": {"type": "string"}}
        return {
            "action": {"type": "string"},
            "points": {"type": "array", "items": {"type": "string"},
                       "minItems": self.items, "maxItems": self.items},
        }

    def table_response_properties(self) -> dict:
        cells = {"type": "array", "items": {"type": "string"}, "minItems": self.table_columns or 2}
        if self.table_columns is not None:
            cells["maxItems"] = self.table_columns
        rows = {"type": "array", "items": cells, "minItems": self.table_rows or 2}
        if self.table_rows is not None:
            rows["maxItems"] = self.table_rows
        return {"rows": rows}

    def render_table(self, response: dict) -> str:
        rows = response.get("rows")
        if not isinstance(rows, list) or not rows:
            return ""
        if any(not isinstance(row, list) or not row
               or any(not isinstance(cell, str) or not cell.strip()
                      or "|" in cell or len(cell.splitlines()) != 1 for cell in row)
               for row in rows):
            return ""
        return "\n".join("| " + " | ".join(cell.strip() for cell in row) + " |" for row in rows)

    def render(self, response: dict) -> str:
        if self.uses_word_array:
            words = response.get("words")
            if (not isinstance(words, list) or not 1 <= len(words) <= self.max_words
                    or not all(_word_part(word) for word in words)
                    or not any(_WORD_TOKEN.search(word) for word in words)):
                return ""
            return " ".join(words)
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
            parts.append(
                "State exactly one action the user can take. When asked to choose, name the option you "
                "recommend and what to do with it. A comparison, a list of advantages, or an explanation "
                "without a recommended action does not fulfill a request for advice. If the evidence is "
                "insufficient to pick a winner, recommend one next action to resolve the uncertainty. "
                "Any requested bullets must support the same action."
            )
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
        if self.headline_words:
            parts.append(f"Write distinct headlines only, at most {self.headline_words} words each. "
                         "No introduction, commentary, body text or CTA.")
            if self.exclude_price:
                parts.append("Do not mention prices.")
        if self.max_words is not None:
            quantifier = "exactly" if self.exact_words else "at most"
            parts.append(f"Use {quantifier} {self.max_words} words in total.")
            if self.uses_word_array and structured_action:
                parts.append("Write the complete short answer as an array of words, in reading order. "
                             "Each item has one word, with punctuation attached if needed. "
                             "Group a spaced currency symbol or dash with its adjacent word or number. "
                             "The server joins the items with spaces.")
        if self.name_only:
            parts.append("Give only the requested name on one line. Omit the formula, definition and commentary.")
        if self.one_question:
            parts.append("Return exactly one question with a question mark. Preserve the subject of the item to rewrite.")
        if self.table_only:
            parts.append("Return only one plain-text pipe-delimited table, including its header and rows.")
            if self.table_columns is not None:
                parts.append(f"Use exactly {self.table_columns} columns.")
            if self.table_rows is not None:
                parts.append(f"Use exactly {self.table_rows} rows counting the header and excluding any delimiter.")
        if self.list_only:
            parts.append("Return only list items, starting each line with a dash.")
        if self.plain_prose:
            parts.append("Use plain prose without a table, list, or heading.")
        return " ".join(parts)

    def accepts(self, reply: str) -> bool:
        lines = [line.strip() for line in reply.splitlines() if line.strip()]
        try:
            units = len(reply.encode("utf-16-le")) // 2
        except UnicodeEncodeError:
            return False
        if not lines or units > 3500:
            return False
        if self.one_question and (len(lines) != 1 or _LIST_ITEM.match(lines[0])
                                  or not lines[0].endswith("?") or _SENTENCE_END.findall(lines[0]) != ["?"]):
            return False
        if self.plain_prose:
            if self.sentences == 1 and len(lines) != 1:
                return False
            if any("|" in line or line.startswith("#") or _LIST_ITEM.match(line) for line in lines):
                return False
        if self.name_only and (len(lines) != 1 or _LIST_ITEM.match(lines[0])
                               or any(char in lines[0] for char in ":;=÷×|")):
            return False
        if self.language and re.search(r"[a-zа-яё]", reply, re.I):
            latin = len(re.findall(r"[a-z]", reply, re.I))
            cyrillic = len(re.findall(r"[а-яё]", reply, re.I))
            if (self.language == "English" and cyrillic >= latin) or (self.language == "Russian" and not cyrillic):
                return False
        if self.max_words is not None:
            count = len(_WORD_TOKEN.findall(reply))
            if count > self.max_words or (self.exact_words and count != self.max_words):
                return False
        if self.sentences is not None:
            plain = re.sub(r"https?://\S+|(?m:^\s*\d+[.)]\s+)", "", reply).strip()
            if len(_SENTENCE_END.findall(plain)) + int(bool(plain) and plain[-1] not in ".!?") != self.sentences:
                return False
        if self.table_only:
            content = [line for line in lines if not _TABLE_RULE.fullmatch(line)]
            rows = [line.strip("|").split("|") for line in content]
            if len(rows) < (1 if self.table_rows == 1 else 2) or not all("|" in line for line in content):
                return False
            width = self.table_columns if self.table_columns is not None else len(rows[0])
            return ((self.table_columns == 1 or width >= 2)
                    and (self.table_rows is None or len(rows) == self.table_rows)
                    and all(len(row) == width for row in rows))
        if self.items is not None or self.list_only:
            if self.headline_words:
                titles = [_LIST_ITEM.sub("", line) for line in lines]
                words = [tuple(_WORD_TOKEN.findall(title.casefold())) for title in titles]
                if (len(set(words)) != len(lines)
                        or any(not 1 <= len(tokens) <= self.headline_words for tokens in words)
                        or (self.exclude_price and _PRICE.search(reply))
                        or (self.language == "Russian" and any(not re.search(r"[а-яё]", t, re.I) for t in titles))):
                    return False
            bullets = [bool(_LIST_ITEM.match(line)) for line in lines]
            count = sum(bullets)
            lead = self.one_action and not self.list_only
            return (count > 0 and (self.items is None or count == self.items)
                    and (bullets == [False, *([True] * count)] if lead else count == len(lines)))
        return True

    def markdown_table(self, reply: str) -> str:
        """Add a canonical Markdown header separator to an accepted pipe table."""
        rows = [line.strip() for line in reply.splitlines()
                if line.strip() and not _TABLE_RULE.fullmatch(line.strip())]
        cells = [row.strip("|").split("|") for row in rows]
        delimiter = "| " + " | ".join("---" for _ in cells[0]) + " |"
        lines = ["| " + " | ".join(cell.strip() for cell in row) + " |" for row in cells]
        return "\n".join([lines[0], delimiter, *lines[1:]])
