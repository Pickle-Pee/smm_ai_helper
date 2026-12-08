"""Preserve explicitly named comparison subjects through table generation."""
import re
from dataclasses import dataclass

_COMPARE = re.compile(r"(?:^|[.!?]\s+)(?:сравни(?:те)?|compare)\s+([^.!?\n]+)", re.I)
_SCOPE = re.compile(r"\s+(?:для|по|чтобы|for|by|in terms of|with respect to)\s+|;|:\s", re.I)
_SEPARATOR = re.compile(r"\s*(?:,\s*(?:(?:и|and)\s+)?|\s+(?:и|and|против|vs)\s+)\s*", re.I)
_NAME = re.compile(r"[\w«»\"'() +–-]{1,60}")
_WINNER = re.compile(r"\b(?:выбери(?:те)?\s+лучш\w*|какой\s+вариант\s+лучше|pick|choose\s+the\s+best)\b", re.I)
_COLUMNS = re.compile(r"\b(?:со\s+столбцами|с\s+колонками|columns)\s*:?\s*((?:[«\"][^»\"\n|]+[»\"]\s*,?\s*)+)", re.I)
_QUOTED = re.compile(r"[«\"]([^»\"\n|]+)[»\"]")


def _text(cell):
    if not isinstance(cell, str) or not cell.strip() or "|" in cell or len(cell.splitlines()) != 1:
        return None
    return cell.strip()


@dataclass(frozen=True)
class ComparisonTable:
    subjects: tuple[str, ...]
    columns: tuple[str, ...]
    select_winner: bool
    english: bool

    @classmethod
    def from_request(cls, message):
        match = _COMPARE.search(message)
        if not match:
            return None
        scope = _SCOPE.split(match[1], maxsplit=1)[0].strip()
        subjects = tuple(subject.strip(" \"«»") for subject in _SEPARATOR.split(scope))
        if not 2 <= len(subjects) <= 8 or any(not _NAME.fullmatch(subject) for subject in subjects):
            return None
        if len(set(subject.casefold() for subject in subjects)) != len(subjects):
            return None
        explicit = _COLUMNS.search(message)
        columns = tuple(value.strip() for value in _QUOTED.findall(explicit[1])) if explicit else ()
        return cls(subjects, columns, bool(_WINNER.search(message)), match[0].strip().lower().startswith("compare "))

    @property
    def slots(self):
        return tuple(f"option_{index}" for index in range(len(self.subjects)))

    def properties(self, reply_format):
        width = len(self.columns) or reply_format.table_columns
        values = {
            "type": "array",
            "items": {"type": ["string", "null"],
                      "description": "A concrete comparison attribute of this option. Do not copy its name."},
        }
        if width:
            values.update(minItems=width - 1, maxItems=width - 1)
        options = dict.fromkeys(self.slots, values)
        properties = {
            "headers": {"type": "array", "items": {"type": "string"}},
            "options": {"type": "object", "properties": options, "required": list(options),
                        "additionalProperties": False},
        }
        if self.select_winner:
            properties["winner"] = {"anyOf": [{"type": "string", "enum": list(options)}, {"type": "null"}]}
        return properties

    def instructions(self):
        return (
            "Return a comparison record for every key in comparison_subjects. "
            "The number of visual rows and columns in last_user_message is a rendering constraint, "
            "so it never changes the required options or makes the options column labels. "
            "Return meaningful headers describing the kind of information, with the first header "
            "labeling the subject. Provide one concrete comparison attribute per remaining header "
            "for every subject. Never use an option's name as the attribute value. "
            "For qualitative advantages or tradeoffs, give useful general characteristics of each "
            "named option and apply them to the scenario conditionally. Fictional scenarios still "
            "allow qualitative comparisons. Use null for specific missing facts, such as the "
            "business's actual conversion rate. Do not invent numerical measurements. "
            "The server writes the subject names and combines subjects when the user requests fewer rows. "
            "If the schema includes winner, pick the requested best option when supported, otherwise use null. "
            + (f"The exact requested headers are {self.columns!r}." if self.columns else "")
        )

    def render(self, response, reply_format):
        unknown = "No data" if self.english else "Нет данных"
        selected = "recommended" if self.english else "рекомендация"
        headers = self.columns or tuple(_text(cell) for cell in (response.get("headers") or []))
        width = len(headers)
        if width < 2 or not all(headers):
            return ""
        raw_options = response.get("options")
        options = raw_options if isinstance(raw_options, dict) else {}
        winner = response.get("winner")
        subject_words = {tuple(re.findall(r"\w+", subject.casefold())) for subject in self.subjects}
        cells_by_subject = []
        for slot, subject in zip(self.slots, self.subjects, strict=True):
            raw = options.get(slot)
            cells = []
            for index in range(width - 1):
                cell = _text(raw[index]) if isinstance(raw, list) and index < len(raw) else None
                # Runtime evidence is prose. Carry no new measured indicators
                # into a comparison cell without a typed supporting source.
                if (cell is None or any(char.isnumeric() for char in cell)
                        or tuple(re.findall(r"\w+", cell.casefold())) in subject_words):
                    cells.append(unknown)
                else:
                    cells.append(cell)
            name = f"{subject} ({selected})" if self.select_winner and winner == slot and any(
                cell != unknown for cell in cells
            ) else subject
            cells_by_subject.append((name, *cells))
        target = reply_format.table_rows - 1 if reply_format.table_rows is not None else len(self.subjects)
        if not 1 <= target <= len(self.subjects):
            return ""
        if width == 2 and not self.columns and target < len(self.subjects):
            headers = ("Option", "Comparison") if self.english else ("Вариант", "Сравнение")
        rows = [headers]
        for index in range(target):
            group = cells_by_subject[index::target]
            if len(group) == 1:
                rows.append(group[0])
            else:
                rows.append((
                    " / ".join(row[0] for row in group),
                    *(" / ".join(f"{row[0]} — {row[col]}" for row in group) for col in range(1, width)),
                ))
        return "\n".join("|".join(row) for row in rows)
