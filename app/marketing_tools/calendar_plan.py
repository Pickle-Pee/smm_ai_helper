"""Resolve the current plan's time span independently of product and resource periods."""
from dataclasses import dataclass
import re

from .business_quantity import calendar_number


@dataclass(frozen=True)
class Calendar:
    unit: str
    count: int
    detail: str

    @property
    def weeks(self):
        return self.count if self.unit == "week" else None

    @property
    def days(self):
        return self.count * (7 if self.unit == "week" else 1)

    @property
    def rows(self):
        if self.detail in {"daily", "weekly"}:
            return (self.days + 6) // 7
        if self.unit == "month" and self.count > 1:
            return self.count
        if self.unit in {"month", "quarter"}:
            return 3
        return min(3, self.count)

    @property
    def weekly_blocks(self):
        # The previous reader numbers every row when this legacy fact exists.
        return None if self.detail == "stages" else self.rows

    def labels(self):
        if self.detail == "daily":
            return tuple(f"День {i}" for i in range(1, self.days + 1))
        if self.unit == "month":
            if self.count > 1:
                return tuple(f"Месяц {i}" for i in range(1, self.count + 1))
            return ("Начало месяца", "Середина месяца", "Конец месяца")
        if self.unit == "quarter":
            return ("Месяц 1 квартала", "Месяц 2 квартала", "Месяц 3 квартала")
        labels = []
        for i in range(self.rows):
            if self.detail == "weekly" and self.unit == "day":
                start, end = i * 7 + 1, min((i + 1) * 7, self.days)
            else:
                start, end = i * self.count // self.rows + 1, (i + 1) * self.count // self.rows
            singular, plural = ("Неделя", "Недели") if self.unit == "week" else ("День", "Дни")
            labels.append(f"{singular} {start}" if start == end else f"{plural} {start}–{end}")
        return tuple(labels)

    def stored_items(self, items):
        """Keep period captions in v1 payloads, except labels already added by the v1 reader."""
        if self.detail == "weekly" and self.unit == "week":
            return items
        if self.detail != "daily":
            lines = [f"{label}. {item}" for label, item in zip(self.labels(), items, strict=True)]
            if self.unit == "month" and self.count > 3:
                # The v1 non-weekly reader accepts three rows. Keep every
                # validated month as its own line inside a chronological row.
                width = (self.count + 2) // 3
                return ["\n".join(lines[i:i + width]) for i in range(0, self.count, width)]
            return lines
        labels = self.labels()
        return ["\n".join(f"{labels[i * 7 + j]}. {action.strip()}"
                          for j, action in enumerate(item.split(";"))) for i, item in enumerate(items)]


class UnclearCalendar(ValueError):
    """Two live alternatives or an unknown calendar boundary."""


_ANCHOR = re.compile(
    r"\b(?:план|стратеги[яю]|календар[ью]|график|дорожн\w+ карт[ау]|разложи(?:те)? работу|"
    r"срок (?:плана|стратегии|продвижения|кампании)|plan|strategy|calendar|schedule|roadmap)\b")
_PERIOD = re.compile(
    r"\b(?:(?P<adj>\d{1,3}[-‐‑]|одно|двух|трех|четырех|пяти|шести|семи|восьми|девяти|десяти|"
    r"одиннадцати|двенадцати)недельн\w+|(?:(?P<num>\d+|[а-яa-z]+)[ -]+)?"
    r"(?P<unit>недел[июья]|день|дня|дней|weeks?|days?|месяц(?:а|ев)?|months?)|(?P<long>квартал|quarter))\b")
_HISTORY = re.compile(
    r"\b(?:прошл\w*|прежн\w*|стар\w*|был\w*|раньше|ранее|пример|цитата|история|факт|"
    r"отменил\w*|бюджетн\w*|конкурент\w*|не (?:нуж\w*|состав\w*|дела\w*|предлаг\w*|готов\w*|дава\w*)|"
    r"previous|last|old|without|do not)\b")
_CHANGE = re.compile(r"\b(?:теперь|точнее|другой срок|новый план|передумал\w*|давай|вместо этого|лучше|поправка|уточняю|исправ\w*|сократ\w*|"
                     r"измени\w*|продли\w*|увелич\w*|передела\w*|замени\w*|пересмотри\w*|instead|now)\b")
_LINK = re.compile(r"\s*(?:(?:запуска|продвижения|публикаций|действий|продаж|маркетинга|работы|"
                   r"кампании|набора|по продвижению|продвижения (?:моего )?бренда|по неделям|по дням)\s+)?"
                   r"(?:(?:в|для|через)\s+(?:(?!(?:курс\w*|бюджет\w*|обучени\w*|подписк\w*|на)\b)[а-яa-z-]+\s+){1,4})?"
                   r"(?:[—:-]\s*)?(?:(?:на|сроком на|длительностью|for|over)\s+)?(?:(?:ближайшие|следующие|следующую|ближайшую|следующий|ближайший)\s+)?")
_ADJECTIVE_LINK = re.compile(r"\s+(?:(?:органическ\w*|маркетингов\w*|рекламн\w*|контент|пошагов\w*)[ -]+){0,3}")
_RANGE = re.compile(r"\b(?:от )?(?:\d+|[а-я]+)\s*(?:[–—-]|\s(?:или|либо|до)\s)(?:на )?\s*$")
_WEEKLY = re.compile(r"\b(?:недельной разбивкой|понедельн\w*|еженедельн\w*|по неделям|на каждую неделю|каждую неделю|на каждой неделе|"
                     r"week[ -]by[ -]week|weekly plan|each week)\b")
_DAILY = re.compile(r"\b(?:подневн\w*|ежедневн\w*|по дням|на каждый день|каждый день|day[ -]by[ -]day|daily plan)\b")


def _periods(clause):
    # A preceding preposition is not part of a singular duration.
    for match in _PERIOD.finditer(clause):
        start = match.start()
        if adj := match["adj"]:
            number = calendar_number(adj.rstrip("-‐‑"))
            unit = "week"
        elif match["long"]:
            number = 1
            unit = "quarter"
        else:
            number = calendar_number(match["num"] or "")
            if number is None and match["unit"] in {"неделю", "неделя", "день", "месяц", "week", "day", "month"}:
                number, start = 1, match.start("unit")
            if match["unit"].startswith(("месяц", "month")):
                unit = "month"
            else:
                unit = "week" if match["unit"].startswith(("нед", "week")) else "day"
        if number is not None:
            yield start, match.end(), (unit, int(number)), bool(match["adj"])


def resolve_calendar(message: str) -> Calendar | None:
    text = re.sub(r'«[^»]*»|"[^"\n]*"|“[^”]*”', " ", message.casefold().replace("ё", "е"))
    text = re.sub(r"\b(точнее|лучше|поправка|теперь|уточняю),\s*", r"\1 ", text)
    text = re.sub(r",\s*(?=либо\b|или\b)", " ", text)
    periods = set()
    conflict = False
    clarification = False
    detail = "stages"
    negated = False
    for clause in re.split(r"[.!?;,\n]+", text):
        clause = " ".join(clause.split())
        if not clause:
            continue
        if clause == "уточнение пользователя:":
            clarification = True
            continue
        anchors = list(_ANCHOR.finditer(clause))
        contrast = negated and clause.startswith("а на ")
        negated = bool(re.search(r"\bне на\b", clause))
        if (anchors or re.search(r"\b(?:разб\w+|распиш\w*|измерять|покаж\w*|детализ\w*|каждой неделе|"
                                 r"по дням|по неделям|each week)\b", clause)) and not _HISTORY.search(clause):
            for pattern, mode in ((_WEEKLY, "weekly"), (_DAILY, "daily")):
                if match := pattern.search(clause):
                    if mode == "daily" and re.search(r"\bизмерять\s*$", clause[:match.start()]):
                        continue
                    if re.search(r"\b(?:без|не)\s+(?:разбивки\s+)?$", clause[:match.start()]):
                        continue
                    if re.match(r"\s+(?:бюджет|отчет|курс|заняти|урок)", clause[match.end():]):
                        continue
                    if not re.search(r"\b(?:час\w*|курс\w*|заняти\w*|урок\w*|бюджет\w*)\s*$", clause[:match.start()]):
                        detail = mode
        reply = clarification
        clarification = False
        if (anchors or _CHANGE.search(clause) or reply) and re.search(
                r"\bна полтор[аы] (?:недели|месяца|дня)\b", clause) and not re.search(
                r"\b(?:курс|бюджет)\w* на полтор", clause):
            conflict = True
        last = None
        for start, end, value, adjective in _periods(clause):
            left, right = clause[:start], clause[end:]
            if re.match(r"\s+(?:обучения|курса|подписки|назад|(?:уже )?готов\w*|отменен\w*|провалил\w*)\b", right):
                continue
            if re.search(r"\b(?:не на|вместо|а не на|бюджет на)\s*$", left):
                continue
            anchor = next((a for a in reversed(anchors) if a.end() <= start), None)
            link = clause[anchor.end():start] if anchor else left
            revision = _CHANGE.search(left)
            bare_reply = reply and re.fullmatch(r"(?:на )?", left)
            revised = bool(contrast or bare_reply or (reply and anchor and not _HISTORY.search(left)) or (revision and not re.search(
                r"\b(?:курс\w*|бюджет\w*|обучени\w*|подписк\w*|оплат\w*|истори\w*|расход\w*|частот\w*|цель)\b",
                left[revision.end():])))
            if last is not None and re.fullmatch(r"\s*(?:или|либо|or|и|/)\s*(?:на )?", clause[last:start]):
                periods.add(value)
                continue
            if adjective:
                anchor = next((a for a in anchors if a.start() >= end), None)
                attached = anchor and _ADJECTIVE_LINK.fullmatch(clause[end:anchor.start()])
            else:
                attached = anchor and _LINK.fullmatch(link)
                if not anchor and re.fullmatch(r"(?:(?:составь|подготовь|дай)(?:те)? )?на ", left):
                    attached = re.match(r"\s+(?:(?:нужен|нужна|составьте|составь) )?", right)
                    attached = attached and _ANCHOR.match(right, attached.end())
                if anchor and re.fullmatch(r"\s+для курса на ", link):
                    conflict = True
            correction = re.search(r"(?:\bа )?(?:на|до|нуж(?:но|ен|на|ны)|for|срок\s*[:—-]?)\s*$", left)
            if not attached and not (revised and (correction or bare_reply)):
                if anchor and _RANGE.search(link) and not re.search(r"\b(?:курс|бюджет)\w*\b", link):
                    conflict = True
                continue
            if not revised and _HISTORY.search(left):
                continue
            if revised:
                periods.clear()
                conflict = False
            periods.add(value)
            last = end
    if conflict or len(periods) > 1:
        raise UnclearCalendar("Уточните, на какой один срок составить план продвижения.")
    if not periods:
        return None
    unit, count = periods.pop()
    if unit in {"month", "quarter"} and detail != "stages":
        raise UnclearCalendar("Укажите точную длительность в днях или неделях для такой разбивки.")
    if unit == "month" and not 1 <= count <= 12:
        raise UnclearCalendar("Укажите срок плана от 1 до 12 месяцев.")
    if unit == "day" and not 1 <= count <= 84:
        raise UnclearCalendar("Укажите срок плана от 1 до 84 дней.")
    return Calendar(unit, count, detail)
