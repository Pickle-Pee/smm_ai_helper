"""Pure owner channel preferences shared by conversation and planning."""
import re


_CHANNELS = {
    "vk": r"vk|вк|вконтакте",
    "telegram": r"telegram|телеграмм?[ае]?|тг",
    "instagram": r"instagram|инстаграм[ае]?",
    "youtube": r"youtube|ютуб[ае]?",
    "whatsapp": r"whatsapp|ватсап[ае]?",
    "tiktok": r"tiktok|тикток[ае]?",
    "facebook": r"facebook|фейсбук[ае]?",
    "newsletter": r"рассылк[аиуе]|e-?mail",
    "leaflets": r"листов(?:ки|ках|ок)",
    "storefront": r"витрин[аыуе]",
}
CHANNEL_NAME = re.compile(r"\b(?:" + "|".join(f"(?P<{key}>{name})" for key, name in _CHANNELS.items()) + r")\b", re.I)
_WHEN = r"(?:(?:теперь|сейчас|отныне|далее|впредь|now)\s+)?"
_CHANNEL_NOUN = r"(?:наш[аи]?\s+)?(?:канал(?:ы)?|площадк[аи])(?: продвижения)?"
_OWNER = rf"(?:мы\s+{_WHEN})?"
_OWNER_VERB = (
    rf"{_OWNER}(?:работаем|используем|оставляем|выбираем|публикуем|продвигаемся|"
    r"будем\s+(?:работать|использовать|публиковать(?:ся)?|продвигаться))"
)
_SINGLE = r"(?:наша?\s+)?(?:единственный канал|единственная площадка)(?: продвижения)?\b\s*[:—–-]?\s*"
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
    rf"{_WHEN}{_OWNER}(?:(?:без|исключ(?:и(?:те|ть|м|ть из плана)?|аем)|отказываемся от|(?:больше )?не (?:будем )?использ(?:уй(?:те)?|уем|овать)|"
    r"нельзя использовать|запрещ(?:[её]н[аыо]?|аю|ается)(?: использовать)?|запрещ[её]нный канал|"
    r"(?:все каналы |всё |все )?кроме|исключая|without|except|exclude|do not use)\b\s*:?\s*(?P<names>.+?)(?: из плана)?|"
    rf"(?P<subject>.+?)\s+{_OWNER}(?:запрещ[её]н[аы]?|под запретом|нельзя|исключите|исключаем|исключ[её]н[аы]?|(?:больше )?не (?:используем|будем использовать)|не использовать|is forbidden))",
    re.I,
)


QUOTED_COPY = re.compile(r'«[^»]*»|“[^”]*”|"[^"]*"')


def channel_names(text):
    return {match.lastgroup for match in CHANNEL_NAME.finditer(text)}


def _exclusions(text):
    for clause in re.split(r"(?<=[.!?;\n])", text):
        match = _DENY.fullmatch(clause.strip().rstrip(".!;"))
        if match:
            names = match["names"] or match["subject"]
            if _names_only(names):
                yield clause.strip()


_UNRESOLVED = "Уточните допустимые каналы."
_BOTH = re.compile(
    r"(?:(?:теперь|сейчас)\s+)?(?:(?:используем|оставляем|бер[её]м|работаем в|работаем на)\s+)?"
    r"(?:оба канала|обе площадки|обоих каналах|обеих площадках)[.!]?", re.I,
)
_ADD = re.compile(
    rf"{_WHEN}(?:(?:также|ещ[её]|дополнительно)\s+)?(?:к\s+(?P<base>.+?)\s+)?"
    r"(?:добав(?:ь(?:те)?|ляем|им)|подключ(?:и(?:те)?|аем|им)|включ(?:и(?:те)?|аем|им)|"
    r"разрешаем|верн(?:и(?:те)?|[её]м)|возвращаем)\s+"
    r"(?:(?:ещ[её]|также|дополнительно)\s+)?(?:и\s+)?(?P<items>.+?)[.!]?", re.I,
)


def _addition(text):
    match = _ADD.fullmatch(text)
    if match and _names_only(match["items"]) and (not match["base"] or _names_only(match["base"])):
        return match
    return None


def _names_only(items):
    return bool(CHANNEL_NAME.search(items) and not _SEPARATOR.sub("", CHANNEL_NAME.sub(" ", items)))


def _owner_sentence(match):
    sentence = match[0]
    if sentence.endswith("?"):
        return sentence
    ending = sentence[-1] if sentence[-1] in ".!" else ""
    body = sentence.removesuffix(ending)
    result = []
    for clause in re.split(r",\s+", body):
        if result and _names_only(clause) and _LIST.fullmatch(result[-1]):
            # A comma may continue a list within a restriction.
            result[-1] += ", " + clause
            continue
        if result:
            clause = re.sub(r"^(?:а|но)\s+", "", clause, flags=re.I)
        if not any(_exclusions(clause)):
            choice = _LIST.fullmatch(clause)
            if not choice or not _names_only(choice["items"]):
                return sentence
        result.append(clause)
    return "; ".join(result) + ending


def explicit_channel_scope(text, *, clarify=False):
    """Keep only complete, unambiguous owner restrictions."""
    clean = QUOTED_COPY.sub("…", text)
    # Coordinate only complete owner clauses, in either order. Never split
    # a question or treat the consequent of a condition as a new decision.
    clean = re.sub(r"[^.!?;\n]+[.!?]?", _owner_sentence, clean)
    found = [m for m in _LIST.finditer(clean) if _names_only(m["items"])]
    if any(m["single"] and len(channel_names(m["items"])) != 1 for m in found):
        return _UNRESOLVED if clarify else None
    if len({frozenset(channel_names(m["items"])) for m in found}) > 1:
        return _UNRESOLVED if clarify else None
    clauses = list(_exclusions(clean))
    if found:
        match = found[-1]
        if channel_names(match["items"]) & channel_names(" ".join(clauses)):
            return _UNRESOLVED
        clauses.insert(0, match["scope"].strip())
    return "\n".join(clauses) or None


def replaces_channel_scope(change):
    return change == _UNRESOLVED or bool(_LIST.search(change))


def update_channel_scope(scope, change):
    """A fresh allow-list replaces the policy. Exclusions only narrow it."""
    if not change or not scope or replaces_channel_scope(change):
        return change or scope
    if scope == _UNRESOLVED:
        return scope
    denied = channel_names(" ".join(_exclusions(scope)))
    for clause in _exclusions(change):
        if channel_names(clause) - denied:
            scope += "\n" + clause
            denied.update(channel_names(clause))
    return scope


def allowed_channels(scope):
    denied = channel_names(" ".join(_exclusions(scope)))
    if match := _LIST.search(scope):
        return channel_names(match["items"]) - denied
    return set(_CHANNELS) - denied if denied else channel_names(scope)


def needs_channel_choice(scope):
    return bool(scope and not allowed_channels(scope))


def owner_channel_update(previous, text, *, withdrawn=False):
    """Apply the same explicit owner changes to an ordinary chat's known channels."""
    if add := _addition(text.strip()):
        names = channel_names(" ".join(previous))
        if add["base"] and not channel_names(add["base"]) <= names:
            return []
        result = list(previous)
        for match in CHANNEL_NAME.finditer(add["items"]):
            if match.lastgroup not in names:
                names.add(match.lastgroup)
                result.append(match[0])
        return result
    if withdrawn and _names_only(text.strip().rstrip(".!")):
        return [m[0] for m in CHANNEL_NAME.finditer(text)]
    change = explicit_channel_scope(text, clarify=True)
    if not change:
        return None
    if replaces_channel_scope(change):
        allowed = allowed_channels(change)
        return list(dict.fromkeys(m[0] for m in CHANNEL_NAME.finditer(change) if m.lastgroup in allowed))
    excluded = channel_names(change)
    return [name for name in previous if not channel_names(name) & excluded]


def _closed(names):
    labels = {"newsletter": "email", "leaflets": "листовки", "storefront": "витрина"}
    return "Только " + ", ".join(labels.get(name, name) for name in sorted(names)) + "."


def channel_change(text):
    text = text.strip()
    return (_BOTH.fullmatch(text) or _addition(text) or _names_only(text.rstrip(".!"))
            or explicit_channel_scope(text, clarify=True))


def resolve_channel_history(scope, questions):
    # "Both" requires two unambiguous owner choices. An intervening
    # exclusion clears the pair, even when it leaves one channel open.
    pair = set()
    for question in questions:
        text = question.strip()
        if needs_channel_choice(scope) and _names_only(text.rstrip(".!")):
            scope = _closed(channel_names(text))
            pair = set()
        elif _BOTH.fullmatch(text):
            names = allowed_channels(scope) if scope else set()
            if len(names) != 2:
                scope = _closed(pair) if len(pair) == 2 else _UNRESOLVED
            pair = set()
        elif add := _addition(text):
            names = allowed_channels(scope) if scope else set()
            if add["base"] and not channel_names(add["base"]) <= names:
                scope = _UNRESOLVED
            elif scope:
                scope = _closed(names | channel_names(add["items"]))
            pair = set()
        elif change := explicit_channel_scope(text, clarify=True):
            old = allowed_channels(scope) if scope else set()
            scope = update_channel_scope(scope, change)
            new = allowed_channels(scope)
            pair = set()
            if replaces_channel_scope(change) and len(old) == len(new) == 1 and not any(_exclusions(change)):
                pair = old | new
    return scope
