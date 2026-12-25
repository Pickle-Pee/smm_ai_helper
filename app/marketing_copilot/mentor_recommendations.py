"""Reconstruct a *proposal*, never evidence, from a saved question/answer pair."""
import re
from functools import lru_cache
from typing import Annotated

from pydantic import Field, create_model

_AMOUNT = r"(?:[1-9][0-9]{0,2}(?:[ \u00a0\u202f][0-9]{3}){1,2}|[1-9][0-9]{0,8})"
_BUDGET = rf"(?:мой |общий )?бюджет\s*[:—-]?\s*({_AMOUNT})\s*(?:₽|рублей|руб\.?)"
_DISTRIBUTE = r"(?:как (?:лучше )?(?:распределить|разделить)|распредели|раздели)"
_REQUEST = re.compile(
    rf"(?:{_BUDGET}[.,!?]?\s+{_DISTRIBUTE}(?: (?:его|бюджет))?|{_DISTRIBUTE} {_BUDGET})"
    r"(?: на две части)?[?.!]?", re.I)
_PROPOSAL = re.compile(
    rf"(?:Рекомендую|Предлагаю)\s+({_AMOUNT})\s*₽?( на (?:основной тест|рекламу|контент))?"
    rf"\s+и\s+({_AMOUNT})\s*₽( на (?:проверку альтернативы|контент|рекламу)| в резерв)?[.]?", re.I)
_HALF = re.compile(
    r"(?:(?:а )?если )?(?:(?:первую часть|вторую часть) (?:сократить|уменьшить)|"
    r"(?:сократи(?:ть)?|уменьши(?:ть)?) (?:первую часть|вторую часть)) (?:вдвое|наполовину|в два раза)[?.!]?", re.I)


def _amount(value):
    return int("".join(value.split()))


def requested_budget(question):
    match = _REQUEST.fullmatch(question.strip())
    if match:
        total = _amount(match[1] or match[2])
        if total >= 100:
            return total
    return None


@lru_cache(maxsize=4)
def allocation_schema(base):
    # The model can choose a fraction or ask for missing constraints. It
    # cannot write new quantities or select a different currency or total.
    return create_model(f"Budget{base.__name__}", __base__=base,
                        test_share_percent=(Annotated[int, Field(ge=1, le=99)] | None, ...))


def _rubles(amount):
    whole = f"{int(amount):,}".replace(",", " ")
    return whole + (",50" if amount != int(amount) else "") + " ₽"


def allocation_text(total, percent):
    first = total * percent // 100
    return f"Рекомендую {_rubles(first)} на основной тест и {_rubles(total - first)} на проверку альтернативы."


def prior_proposal(question, paragraphs):
    total = requested_budget(question)
    if total is None:
        # Legacy answers may have followed a simple budget declaration.
        declaration = re.fullmatch(_BUDGET + r"[.!]?", question.strip(), re.I)
        if not declaration:
            return None
        total = _amount(declaration[1])
    matches = [match for line in paragraphs if (match := _PROPOSAL.fullmatch(line))]
    if len(matches) != 1:
        return None
    row = matches[0]
    if any(re.search(r"\d\s*(?:₽|руб|тыс)", line, re.I) for line in paragraphs if line != row[0]):
        return None
    parts = [_amount(row[1]), _amount(row[3])]
    if sum(parts) != total or (row[2] and row[2].casefold() == (row[4] or "").casefold()):
        return None
    return {"authority": "model_recommendation", "user_budget_rub": total, "parts": parts,
            "labels": [row[2] or "", row[4] or ""]}, row[0]


def restore_clarification(question):
    """Bare rollback commands specify neither the amount nor a particular revision."""
    match = re.fullmatch(
        r"(?:пожалуйста,?\s+)?(?:верни|оставь|восстанови|верните|оставьте|восстановите)\s+"
        r"(?:прежн(?:ий|юю)|предыдущ(?:ий|ую)|исходн(?:ый|ую)|стар(?:ый|ую))\s+"
        r"(бюджет|вариант|версию|план)[.!?]?", question.strip(), re.I)
    if not match:
        return None
    if match[1].casefold() == "бюджет":
        return "Какой общий бюджет вы хотите сохранить и нужно ли вернуть прежнее распределение по статьям?"
    return "Какой вариант вы имеете в виду и что вернуть — срок, канал, распределение бюджета или весь план?"


def revised_allocation(packet):
    """Only an unambiguous immediate antecedent can authorize this calculation."""
    question = packet["current_question"].strip()
    if not _HALF.fullmatch(question):
        return None
    index = int("вторую" in question.casefold())
    part = ("первую", "вторую")[index]
    previous = packet["dialogue"][-1] if packet["dialogue"] else {}
    proposal = previous.get("proposal")
    if not proposal:
        return "verification", [f"Какую сумму вы имеете в виду под выражением «{part} часть» и какой общий бюджет действует?"]
    amounts = proposal["parts"]
    freed = amounts[index] / 2
    other = 1 - index
    return "resources", [
        f"Если уменьшить {part} часть из моей рекомендации{proposal['labels'][index]} "
        f"с {_rubles(amounts[index])} до {_rubles(freed)}, другую часть{proposal['labels'][other]} "
        f"оставим без изменений — {_rubles(amounts[other])}.",
        f"Итого по плану {_rubles(sum(amounts) - freed)} из {_rubles(sum(amounts))}. "
        f"Свободный остаток — {_rubles(freed)}. Это расчёт для предложенного сценария.",
    ]
