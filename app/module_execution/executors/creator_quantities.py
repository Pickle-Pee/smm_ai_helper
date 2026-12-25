"""Narrow first-party statements that may be rephrased in Creator copy.

Match entire clauses with their subject, unit and role. Never exempt a number by
itself, nor expose a budget, goal, audience or historical result as an offer.
"""
import re

from app.marketing_tools.business_quantity import item_count
from app.marketing_tools.numeric_quantity import TRANSACTION_LABELS, has_numeric_quantity, has_spelled_cardinal


_AGE_OFFER = re.compile(
    r"(?P<group>группа|секция|студия|школа)(?P<detail>(?: [а-яё-]+){0,4}) для детей "
    r"(?P<age>\d{1,2}[-–—]\d{1,2} (?:лет|года))(?:\. (?:пробный визит|знакомство|посещение|пробное занятие) по записи)?\.?"
)
_MEDIA_OFFER = re.compile(
    r"(?P<mobile>выездная )?оцифровка (?P<family>семейных )?(?P<item>фотонегатив|негатив|слайд)ов "
    r"(?P<size>\d{1,3} мм)(?P<terms> с выдачей (?:защищённой )?ссылки)?\.?"
)
_COURSE = re.compile(r"(?:(\w+)[-‐‑]?недельный )?курс\b[^.!?;\n]*\.?")
_CLASS_TIME = re.compile(
    r"занятия (?:проходят )?в ((?:[01]\d|2[0-3]):[0-5]\d) "
    r"по (?:москве|московскому времени)\.?"
)


_REGION_LIST = re.compile(r"^[А-ЯЁ][а-яё-]+(?: и [А-ЯЁ][а-яё-]+)+, ")
_COPY_UNITS = re.compile(
    r"\b([а-яё-]+) (?:статичн(?:ая|ые|ых) )?(?:карточ(?:ка|ки|ек)|подар(?:ок|ка|ков))\b", re.I
)


def has_copy_quantity(text):
    return has_numeric_quantity(TRANSACTION_LABELS.sub(" ", text)) or any(
        has_spelled_cardinal(match[1]) for match in _COPY_UNITS.finditer(text)
    )


def _media_claim(line, source):
    size = source["size"]
    noun = source["item"]
    family = source["family"] or ""
    terms = source["terms"] or ""
    subject = f"{family}{noun}ов {size}"
    # A title names the medium. A service offer must also keep the delivery terms.
    if line == f"оцифровка {subject}":
        return True
    mobile = "выездную " if source["mobile"] else ""
    if line in {f"{verb} {mobile}оцифровку {subject}{terms}" for verb in ("предлагаю", "предлагаем")}:
        return True
    if not line.endswith("?"):
        return False
    return bool(re.fullmatch(
        r"(?:в (?:домашнем архиве|архиве|материалах [а-яё-]+) |у вас )?(?:есть|хранятся) "
        + (r"(?:семейные )?" if family else "")
        + re.escape(f"{noun}ы {size}") + r"(?:, которые нужно оцифровать)?\?", line,
    ))


def _course_clause(clause, weeks, clock):
    duration = re.fullmatch(r"курс рассчитан на (\w+) (?:неделю|недели|недель)", clause)
    if duration:
        return weeks is not None and item_count(duration[1]) == weeks
    time = _CLASS_TIME.fullmatch(clause)
    return bool(time and time[1] == clock)


def grounded_offer(line, products, locations):
    """Allow paraphrases only for an unambiguous product, never from targeting."""
    if len(products) != 1:
        return False
    product, = products
    line = line.casefold().removesuffix(".")
    if age := _AGE_OFFER.fullmatch(product):
        group = age["group"][:-1] + ("ю" if age["group"].endswith("я") else "у")
        return line == f'{age["group"]}{age["detail"]} для детей {age["age"]}' or line in {
            f'ищете {group}{age["detail"]} для {child} {age["age"]}?' for child in ("ребёнка", "ребенка", "детей")
        }
    if media := _MEDIA_OFFER.fullmatch(product):
        return _media_claim(line, media)
    if course := _COURSE.fullmatch(product):
        weeks = item_count(course[1]) if course[1] else None
        # A standalone schedule or a schedule following an explicit list of regions.
        # Do not strip arbitrary prefixes such as "Отмена," or "Не проводить,".
        location = next(iter(locations)) if len(locations) == 1 else ""
        time = _CLASS_TIME.fullmatch(_REGION_LIST.sub("", location, count=1).casefold())
        return all(_course_clause(part.strip(), weeks, time[1] if time else None) for part in line.split(";"))
    return False


def brief_labels(text, instruction, cited):
    """An audience label belongs in a design brief, never in the published ad."""
    audiences = {item.value.strip().rstrip(".").casefold() for item in cited
                 if item.input_key == "target_or_target_hypothesis" and isinstance(item.value, str)}
    history = set()
    for item in cited:
        if item.input_key == "economics" and isinstance(item.value, str):
            # A complete, explicitly historical line only. Keep all cohort/time qualifiers.
            for sentence in re.split(r"(?<=[.!?])\s+", item.value.strip()):
                if re.match(r"^(?:за )?(?:предыдущ|прошл|последн)\w* [^:.!?\n]+: ", sentence, re.I):
                    history.add(sentence)
    if history:
        text = "\n".join(" " if line in history else line for line in text.split("\n"))
    if len(audiences) == 1:
        audience, = audiences
        text = re.sub(r"^Аудитория: «" + re.escape(audience) + r"»\.?$", " ", text, flags=re.I | re.M)
    if re.search(r"\bбриф на карточку\b", instruction, re.I):
        text = re.sub(r"^Формат:\s*(?:одна|1) (?:статичная )?карточка(?=[.;]|$)", " ", text, flags=re.I | re.M)
    return text
