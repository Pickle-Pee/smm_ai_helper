"""Pure owner channel preferences shared by conversation and planning."""
from dataclasses import dataclass
import re
from typing import Literal


_CHANNELS = {
    "vk": r"vk|вк|вконтакте",
    "telegram": r"telegram|телеграмм?[аеу]?|тг",
    "instagram": r"instagram|инстаграм[аеу]?",
    "youtube": r"youtube|ютуб[аеу]?",
    "whatsapp": r"whatsapp|ватсап[ае]?",
    "tiktok": r"tiktok|тикток[ае]?",
    "facebook": r"facebook|фейсбук[ае]?",
    "newsletter": r"рассылк[аиуе]|e-?mail",
    "leaflets": r"листов(?:ки|ках|ок)",
    "storefront": r"витрин[аыуе]",
}
CHANNEL_NAME = re.compile(r"\b(?:" + "|".join(f"(?P<{key}>{name})" for key, name in _CHANNELS.items()) + r")\b", re.I)
_WHEN = r"(?:(?:теперь|сейчас|отныне|далее|впредь|пока|по-прежнему|now)\s+)?"
_CHANNEL_NOUN = r"(?:наш[аи]?\s+)?(?:канал(?:ы)?|площадк[аи])(?: (?:для )?продвижения)?"
_OWNER = rf"(?:мы\s+{_WHEN})?"
_OWNER_VERB = (
    rf"{_OWNER}(?:работаем|используем|оставляем|выбираем|(?:публикуем|размещаем)(?: посты)?|продвигаемся|"
    r"давайте|(?:из каналов )?разреш[её]н[аы]?|"
    r"(?:работать|использовать|публиковать(?:ся)?|продвигаться)\s+будем|будем\s+(?:работать|использовать|публиковать(?:ся)?|продвигаться))"
)
_SINGLE = r"(?:наша?\s+)?(?:единственный канал|единственная площадка)(?: (?:для )?продвижения)?\b\s*[:—–-]?\s*"
_LIST = re.compile(
    rf"(?:^|(?<=[.!?;\n]))\s*(?P<scope>{_WHEN}(?:(?P<single>{_SINGLE})|"
    rf"(?:(?:(?:(?:доступны|разрешены)\s+)?{_CHANNEL_NOUN}|{_OWNER_VERB}|используй(?:те)?|channels|use)\b\s*[:—–-]?\s*)?"
    rf"{_WHEN}(?:только|исключительно|only)\s+)"
    r"(?P<items>[^.!?;\n]{1,240})(?:[.!;]|(?=\n)|$))(?=\s|$)", re.I,
)
_SEPARATOR = re.compile(
    r"(?:\s|,|\b(?:и|или|в|во|на|and|or|on|органическ(?:ие|ая)|бесплатн(?:ые|ая)|"
    r"(?:посты|публикаци[ия])(?=\s+(?:в|во|на)\s))\b)+", re.I,
)
# Only whole owner clauses can alter permissions. In particular a question
# or an instruction quoted inside a question does not grant access.
_DENY = re.compile(
    rf"{_WHEN}{_OWNER}(?:давайте )?(?:(?:без|отменя(?:ю|ем) разрешение на|забудь(?:те)? (?:про|о)|"
    r"(?:больше )?не (?:будем (?:работать|публиковать)|работаем|публикуем|размещаем|публикуй(?:те)?|размещай(?:те)?)(?: посты)? (?:с|во?|на)|"
    r"закрываем|не (?:надо|нужно)(?: больше)?|"
    r"уб(?:ери(?:те)?|ираем|ер[её]м)|удал(?:и(?:те)?|яем)|исключ(?:и(?:те|ть|м|ть из плана)?|аем)|отказываемся от|(?:больше )?не (?:будем )?использ(?:уй(?:те)?|уем|овать)|"
    r"(?:больше )?нельзя(?: использовать)?|запрещ(?:[её]н[аыо]?|аю|ается)(?: использовать)?|запрещ[её]нный канал|"
    r"(?:все каналы |всё |все )?кроме|исключая|without|except|exclude|do not use)\b\s*:?\s*(?P<names>.+?)(?: из (?:плана|списка))?|"
    rf"(?P<subject>.+?)\s+{_OWNER}(?:запрещ[её]н[аы]?|под запретом|(?:больше )?нельзя(?: использовать)?|"
    r"(?:больше )?не разреш[её]н[аы]?|использовать (?:больше )?нельзя|(?:больше )?не (?:наш канал|нужен)|ничего не публикуй(?:те)?|"
    r"убираем|убери(?:те)?|использовать (?:больше )?не будем|исключите|исключаем|исключ[её]н[аы]?|(?:больше )?не (?:используем|будем использовать)|не использовать|is forbidden))",
    re.I,
)


QUOTED_COPY = re.compile(r'«[^»]*»|“[^”]*”|"[^"]*"')


def channel_names(text):
    return {match.lastgroup for match in CHANNEL_NAME.finditer(text)}


_UNRESOLVED = "Уточните допустимые каналы."
_BOTH = re.compile(
    rf"{_WHEN}(?:(?:используем|оставляем|бер[её]м|работаем в|работаем на)\s+)?"
    r"(?:оба канала|обе площадки|обоих каналах|обеих площадках)(?:\s*[:—–-]\s*(?P<items>.+))?", re.I,
)
_MORE = r"(?:(?:также|ещ[её]|дополнительно|одновременно|тоже)\s+)?(?:и\s+)?"
_ADD_VERB = (
    r"(?:добав(?:ь(?:те)?|ляем|им)|подключ(?:и(?:те)?|аем|им)|включ(?:и(?:те)?|аем|им)|"
    r"разреша(?:ю|ем)(?: добавить)?|верн(?:и(?:те)?|[её]м)|возвращаем)"
)
_ADD = re.compile(
    rf"{_WHEN}{_OWNER}{_MORE}(?:(?:в дополнение )?к\s+(?P<base>.+?)\s+)?"
    rf"{_ADD_VERB}\s+(?:к\s+(?P<after>.+?)\s+)?{_MORE}(?P<items>.+)", re.I,
)
_SUFFIX = re.compile(rf"{_WHEN}(?P<items>.+?)\s*(?:[—–-]|это)?\s*{_SINGLE}", re.I)
_EXCLUSIVE = re.compile(rf"{_WHEN}{_OWNER_VERB}\s+(?P<items>.+?)(?:,?\s+и?)\s*больше ничего", re.I)
_TRANSITION = r"(?:переходим|перейд[её]м|переключаемся)"
_SWITCH = re.compile(
    rf"{_WHEN}{_OWNER}(?:{_TRANSITION}(?:\s+(?:со?|из)\s+(?P<source>.+?))?|"
    rf"(?:со?|из)\s+(?P<front>.+?)\s+{_OWNER}{_TRANSITION}|"
    r"(?:замен(?:и(?:те)?|яем|им)|меняем)\s+(?P<old>.+?))\s+(?:только\s+)?(?:на|в|во)\s+(?P<items>.+)", re.I,
)
_USE = r"(?:будем использовать|используем|будем работать во?)\s+"
_AFTER = re.compile(rf"{_WHEN}(?:{_USE})?(?P<items>\S+)\s+вместо\s+(?P<source>\S+)", re.I)
_INSTEAD = re.compile(
    rf"{_WHEN}вместо\s+(?P<source>\S+)\s*[—–-]?\s+{_WHEN}(?:{_USE})?(?:только\s+)?(?P<items>.+)", re.I,
)
_INVERTED = re.compile(rf"{_WHEN}(?:на|во?)\s+(?P<items>.+?)\s+(?:переходим|перейд[её]м)", re.I)
_CONTRAST = re.compile(rf"{_WHEN}не\s+(?P<old>.+?),?\s+а\s+(?P<items>.+)", re.I)
_REFUSE = re.compile(rf"{_WHEN}от\s+(?P<items>.+?)\s+отказываемся", re.I)
_CLEAR = re.compile(
    rf"{_WHEN}(?:(?:отменяем|убираем|исключаем|убери(?:те)?|запрещаю)\s+все\s+(?:каналы|площадки|разрешения)|"
    r"ни одного канала|никаких (?:каналов|площадок)|все каналы (?:запрещены|исключены))", re.I,
)
_NON_OWNER = re.compile(
    r"\b(?:если|например|пример|цитата|допустим|предположим|представим|гипотеза|"
    r"раньше|ранее|в прошлом|использовали|работали|обсуждали|у конкурента|у конкурентов|for example|what if|suppose)\b", re.I,
)
_OTHER_ACTOR = re.compile(
    r"\b(?:работа(?:ет|ют)|использу(?:ет|ют)|публику(?:ет|ют)|продвига(?:ется|ются))\s+"
    r"(?:только|исключительно)\b", re.I,
)
_ALTERNATIVE = re.compile(r"\b(?:или|or)\b", re.I)
_JOIN = re.compile(r"(?:,\s*|\s+(?:и|но|а)\s+)", re.I)
_PREFIX = re.compile(r"^(?:(?:и|а|но|затем|при этом|одновременно)\s+)+", re.I)


@dataclass(frozen=True)
class _Change:
    kind: Literal["replace", "switch", "add", "remove", "both", "clarify"]
    names: frozenset[str] = frozenset()
    base: frozenset[str] = frozenset()
    original: str = ""


_CLARIFY = _Change("clarify")


def _names_only(items):
    return bool(CHANNEL_NAME.search(items) and not _SEPARATOR.sub("", CHANNEL_NAME.sub(" ", items)))


def _choice(items, *, count=None, original=""):
    if not _names_only(items):
        return None
    names = frozenset(channel_names(items))
    if (count and len(names) != count) or _ALTERNATIVE.search(items):
        return _CLARIFY
    return _Change("replace", names, original=original)


def _clause(text):
    """Recognize a complete owner directive without consulting history."""
    if _ALTERNATIVE.search(text) and CHANNEL_NAME.search(text) and (
            _ADD.fullmatch(text) or _DENY.fullmatch(text) or _REFUSE.fullmatch(text)):
        return _CLARIFY
    if _CLEAR.fullmatch(text):
        return _CLARIFY
    if match := _BOTH.fullmatch(text):
        return _choice(match["items"], count=2) if match["items"] else _Change("both")
    if match := _LIST.fullmatch(text):
        return _choice(match["items"], count=1 if match["single"] else None, original=text)
    if match := _SUFFIX.fullmatch(text):
        return _choice(match["items"], count=1)
    if match := _EXCLUSIVE.fullmatch(text):
        return _choice(match["items"])
    if match := _INVERTED.fullmatch(text):
        return _choice(match["items"])
    if match := _REFUSE.fullmatch(text):
        if _names_only(match["items"]):
            return _Change("remove", frozenset(channel_names(match["items"])), original="Без " + match["items"])
    if match := _CONTRAST.fullmatch(text):
        if _names_only(match["old"]):
            return _choice(match["items"])
    if match := _SWITCH.fullmatch(text) or _INSTEAD.fullmatch(text) or _AFTER.fullmatch(text):
        source = match["source"] or match.groupdict().get("front") or match.groupdict().get("old")
        if not source or _names_only(source):
            choice = _choice(match["items"])
            if choice and choice.kind == "replace":
                if source and channel_names(source) & choice.names:
                    return _CLARIFY
                return _Change("switch", choice.names)
            return choice
    if match := _DENY.fullmatch(text):
        names = match["names"] or match["subject"]
        if _names_only(names):
            return _Change("remove", frozenset(channel_names(names)), original=text)
    if match := _ADD.fullmatch(text):
        base = match["base"] or match["after"]
        if _names_only(match["items"]):
            if base and base.casefold() not in ("ним", "нему", "ней") and not _names_only(base):
                return _CLARIFY
            return _Change("add", frozenset(channel_names(match["items"])), frozenset(channel_names(base or "")))
    return None


_DIRECTIVE = re.compile(
    r"\b(?:только|исключительно|единственн\w*|запре\w*|исключ\w*|нельзя|не используем|"
    r"переходим|замените|отказываемся|под запретом|не (?:будем |надо |нужно )?"
    r"(?:использ\w*|публиков\w*|публику\w*|размещ\w*|работа\w*|подход\w*|разреш\w*)|"
    r"убери(?:те)?|убираем|удаляем|отменяем|закрываем)\b", re.I,
)


def _sentence(text):
    text = _PREFIX.sub("", " ".join(text.split()))
    # A trailing illustration cannot cancel a complete prohibition. Never
    # infer a grant from the prefix of a conditional or question.
    if not text.endswith("?"):
        illustration = re.search(r",\s+(?:как (?:у|в)|например|к примеру|даже если)\b", text, re.I)
        if illustration and (lead := _clause(text[:illustration.start()])):
            tail = text[illustration.end():]
            comparison = illustration[0].lstrip(", ").casefold().startswith("как ")
            if lead.kind == "remove" or (comparison and not re.search(r"\bесли\b", tail, re.I)):
                if CHANNEL_NAME.search(tail) or _DIRECTIVE.search(tail):
                    return [_CLARIFY]
                return [lead]
    if _NON_OWNER.search(text) and not re.search(r"\b(?:если|допустим|предположим)\b", text, re.I):
        text = re.split(r",\s*(?:(?:а|но)\s+)?(?=(?:теперь|сейчас|мы|нам)\b)", text, flags=re.I)[-1]
    if not text or _NON_OWNER.search(text):
        return []
    if text.endswith("?"):
        # A question about a possible change does not authorize it.
        lead, sep, tail = text.rpartition(",")
        if not sep or not re.match(r"\s*(?:что|как|куда|когда|зачем|почему)\b", tail, re.I):
            return []
        text = lead
    body = text.rstrip(".!")
    if re.fullmatch(rf"{_WHEN}{_OWNER}(?:не\s+{_USE}\S+\s+вместо\s+\S+|"
                    rf"вместо\s+\S+\s+не\s+{_USE}\S+)", body, re.I):
        return []
    if change := _clause(body):
        if change.original == body:
            return [_Change(change.kind, change.names, original=text)]
        return [change]
    # Prefer the longest complete list before a new operation. Bound the
    # search so free prose with many conjunctions cannot cause recursion.
    if not CHANNEL_NAME.search(body):
        return []
    boundaries = list(_JOIN.finditer(body))
    if len(boundaries) > 24:
        return [_CLARIFY] if _DIRECTIVE.search(body) else []
    changes = []
    start = 0
    while start <= len(boundaries):
        left = boundaries[start-1].end() if start else 0
        for end in range(len(boundaries), start-1, -1):
            right = boundaries[end].start() if end < len(boundaries) else len(body)
            part = _PREFIX.sub("", body[left:right].strip())
            if change := _clause(part):
                changes.append(change)
                start = end + 1
                break
        else:
            if _OTHER_ACTOR.search(part) or re.search(r"\bне (?:исключ|запрещ)\w*\b", part, re.I):
                start += 1
                continue
            if changes or (_DIRECTIVE.search(part) and CHANNEL_NAME.search(part)):
                return [_CLARIFY]
            start += 1
    return changes


def _changes(text):
    clean = QUOTED_COPY.sub("…", text)
    if "…" not in clean and re.match(r"\s*(?:у конкурент(?:а|ов)|пример|цитата|гипотеза)\b", clean, re.I):
        clean = re.split(r"[.,;!]\s*(?:(?:а|но)\s+)?(?=(?:теперь мы|у нас|мы|нам)\b)", clean, flags=re.I)[-1]
        if _NON_OWNER.search(clean):
            return []
    return [change for sentence in re.findall(r"[^.!?;\n]+[.!?]?", clean)
            for change in _sentence(sentence)]


def _closed(names):
    labels = {"newsletter": "email", "leaflets": "листовки", "storefront": "витрина"}
    return "Только " + ", ".join(labels.get(name, name) for name in sorted(names)) + "."


def allowed_channels(scope):
    if not scope or scope == _UNRESOLVED:
        return set()
    denied = set()
    for clause in re.split(r"(?<=[.!?;\n])", scope):
        if match := _DENY.fullmatch(clause.strip().rstrip(".!;")):
            names = match["names"] or match["subject"]
            if _names_only(names):
                denied.update(channel_names(names))
    if match := _LIST.search(scope):
        return channel_names(match["items"]) - denied
    return set(_CHANNELS) - denied if denied else channel_names(scope)


def needs_channel_choice(scope):
    return bool(scope and not allowed_channels(scope))


def _apply(scope, changes, pair=frozenset()):
    """Resolve the whole turn before granting access to any destination."""
    if not changes:
        return scope
    old = allowed_channels(scope)
    replacements = {op.names for op in changes if op.kind in ("replace", "switch")}
    added = set().union(*(op.names for op in changes if op.kind == "add"))
    removed = set().union(*(op.names for op in changes if op.kind == "remove"))
    if len(replacements) > 1 or any(op.kind == "clarify" for op in changes):
        return _UNRESOLVED
    if any(op.kind == "both" for op in changes):
        if len(changes) != 1:
            return _UNRESOLVED
        if len(old) == 2:
            return scope
        return _closed(pair) if len(pair) == 2 else _UNRESOLVED
    selected = next(iter(replacements), old)
    if any(not op.base <= selected for op in changes) or added & removed:
        return _UNRESOLVED
    exclusive = any(op.kind == "replace" for op in changes)
    if replacements and (selected & removed or (exclusive and added - selected)):
        return _UNRESOLVED
    if not replacements and not scope:
        # Without a prior allow-list, an exclusion is a deny-list.
        return "\n".join(op.original for op in changes if op.kind == "remove") or None
    if len(changes) == 1 and replacements and changes[0].original:
        return changes[0].original
    names = (selected | added) - removed
    return _closed(names) if names else _UNRESOLVED


def explicit_channel_scope(text, *, clarify=False):
    changes = _changes(text)
    result = _apply(None, changes)
    if result == _UNRESOLVED and not clarify:
        return None
    return result


def owner_channel_update(previous, text, *, withdrawn=False):
    changes = _changes(text)
    if not changes:
        if not withdrawn or not _names_only(text.strip().rstrip(".!")):
            return None
        changes = [_choice(text.strip().rstrip(".!"))]
    names = channel_names(" ".join(previous))
    scope = _apply(_closed(names) if names else _UNRESOLVED, changes)
    allowed = allowed_channels(scope)
    replace = any(op.kind in ("replace", "switch") for op in changes)
    result = [] if replace or needs_channel_choice(scope) else [
        name for name in previous if channel_names(name) <= allowed
    ]
    seen = channel_names(" ".join(result))
    for match in CHANNEL_NAME.finditer(text):
        if match.lastgroup in allowed - seen:
            result.append(match[0])
            seen.add(match.lastgroup)
    return result


def channel_change(text):
    return bool(_changes(text) or _names_only(text.strip().rstrip(".!")))


def resolve_channel_history(scope, questions):
    pair = set()
    for question in questions:
        changes = _changes(question)
        if not changes:
            text = question.strip().rstrip(".!")
            if not needs_channel_choice(scope) or not _names_only(text):
                continue
            changes = [_choice(text)]
        old = allowed_channels(scope)
        scope = _apply(scope, changes, pair)
        new = allowed_channels(scope)
        pair = set()
        if len(changes) == 1 and changes[0].kind in ("replace", "switch") and len(old) == len(new) == 1:
            pair = old | new
    return scope
