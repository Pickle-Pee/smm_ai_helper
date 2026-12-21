"""Closed, explicit channel choices from owner text; no model-derived authority."""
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
_NAME = re.compile(r"\b(?:" + "|".join(f"(?P<{key}>{name})" for key, name in _CHANNELS.items()) + r")\b", re.I)
_LIST = re.compile(
    r"(?:^|(?<=[.!?;\n]))\s*(?P<scope>(?:(?:теперь|now)\s+)?"
    r"(?:(?:(?:доступны|разрешены)\s+)?(?:каналы(?: продвижения)?|используй(?:те)?|channels|use)\b\s*[:—-]?\s*)?"
    r"(?:только|исключительно|only)\s+(?P<items>[^.!?;\n]{1,240})(?:[.!;]|(?=\n)|$))(?=\s|$)", re.I,
)
_SEPARATOR = re.compile(
    r"(?:\s|,|\b(?:и|или|в|во|на|and|or|on|органическ(?:ие|ая)|бесплатн(?:ые|ая)|"
    r"(?:посты|публикаци[ия])(?=\s+(?:в|во|на)\s))\b)+", re.I,
)
_ACTION = re.compile(
    r"\b(?:о?публиковать|разместить|размещать|выложить|запустить|запускать|использовать|добавить|"
    r"продублировать|запостить|поделиться|"
    r"(?:опубликуй|публикуй|размести|размещай|выложи|запусти|запускай|используй|добавь|"
    r"запости|продублируй)(?:те)?|поделись|поделитесь|"
    r"(?:сдела(?:й(?:те)?|ть)|подготов(?:ь(?:те)?|ить)|созда(?:й(?:те)?|ть)|напиш(?:и(?:те)?|ем))"
    r"(?=\s+(?:\w+\s+){0,4}(?:пост(?:а|ы|ов)?|публикаци\w*|анонс|объявлени\w*|опрос|сторис|ролик)\b)|"
    r"publish|(?<!the )(?<!a )(?<!this )(?<!your )post|share|repost|upload|launch|use|cross-post)\b", re.I,
)
_NEGATED = re.compile(
    r"\b(?:не|нельзя|не стоит|не нужно|не надо|не рекоменду(?:ю|ем)|не совету(?:ю|ем)|не получится|"
    r"not|never|avoid|don['’]t)(?:\s+(?:сейчас|пока|также|ever|to))?\s*$", re.I,
)
# Each name has a local role. Only a coordinated list inherits the previous
# role, so 'без скидки в VK' cannot act like 'без VK'.
_LOCATION = r"(?:в|во|на|для|через|on|in|to|via|for)"
_ROLE = re.compile(
    rf"\b(?:из|с|от|об?|про|насч[её]т|без|кроме|вместо|не|по сравнению с|сравнени[ея]|"
    rf"from|about|without|except|instead of|compared to|comparison of|not|versus|vs)"
    rf"(?:\s+{_LOCATION})?\s*$", re.I,
)
_COORDINATION = re.compile(
    rf"\s*(?:,|,?\s*(?:и|или|а также|and|or|&))\s*(?:{_LOCATION}\s+)?", re.I,
)
_FRONTED = re.compile(
    r"[\s,]*(?:(?:тоже|также|ещ[её]|завтра|сегодня|сначала|tomorrow|also|today)\s+)*", re.I,
)
_HISTORY = re.compile(
    r"\b(?:раньше|ранее|прежде|previously|used to|о запуске|о переходе)\s+(?:\w+\s+)?(?:в|на|on|to)\s+$", re.I,
)
_QUOTED_COPY = re.compile(r'«[^»]*»|“[^”]*”|"[^"]*"')


def explicit_channel_scope(text):
    """Keep the original complete clause, only for an unambiguous bounded list."""
    found = list(_LIST.finditer(_QUOTED_COPY.sub("…", text)))
    if len(found) != 1:
        return None
    match, = found
    items = match["items"]
    if _NAME.search(items) and not _SEPARATOR.sub("", _NAME.sub(" ", items)):
        return match["scope"].strip()
    return None


def current_channel_scope(packet):
    scope = packet.get("channel_scope")
    for question in [*(turn["user"] for turn in packet["dialogue"]), packet["current_question"]]:
        scope = explicit_channel_scope(question) or scope
    return scope


def _targets(fragment, *, fronted):
    """Resolve the destination list on either side of one action."""
    group = []
    previous_end = None
    mentioned = False
    has_destination = False
    for name in _NAME.finditer(fragment):
        before = fragment[:name.start()]
        after = fragment[name.end():]
        gap = fragment[previous_end:name.start()] if previous_end is not None else before
        coordinated = previous_end is not None and _COORDINATION.fullmatch(gap)
        if not coordinated:
            if not fronted:
                yield from group
            group = []
            mentioned = _ROLE.search(before) or (has_destination and _HISTORY.search(before))
            if fronted and not re.search(rf"\b{_LOCATION}\s+$", before, re.I):
                mentioned = True
        previous_end = name.end()
        if mentioned or re.match(r"\s+(?:исключите|исключаем|нельзя|exclude|is excluded)\b", after, re.I):
            continue
        group.append(name.lastgroup)
        has_destination = True
    if not fronted or (previous_end is not None and _FRONTED.fullmatch(fragment[previous_end:])):
        yield from group


def outside_channels(text, scope):
    """Check affirmative destinations against the owner's closed list."""
    allowed = {match.lastgroup for match in _NAME.finditer(scope)}
    # Keep actions and quoted channel names visible to the destination check.
    def copy(match):
        if _ACTION.search(match[0]) or _NAME.fullmatch(match[0][1:-1].strip()):
            return match[0][1:-1]
        return " "

    for clause in re.split(r"[.!?;]", _QUOTED_COPY.sub(copy, text)):
        actions = list(_ACTION.finditer(clause))
        for index, action in enumerate(actions):
            left = actions[index - 1].end() if index else 0
            right = actions[index + 1].start() if index + 1 < len(actions) else len(clause)
            prefix = clause[left:action.start()]
            tail = clause[action.end():right]
            if _NEGATED.search(prefix):
                # "Don't post on X, but on Y" has an affirmative second arm.
                contrast = re.search(rf"\b(?:а|но|but)\s+(?={_LOCATION}\s+)", tail, re.I)
                if not contrast:
                    continue
                prefix, tail = "", tail[contrast.end():]
            # A fronted target of a subsequent refusal belongs to that
            # refusal even if the previous action is affirmative.
            if _NEGATED.search(tail):
                tail = re.split(r"[,\n](?=[^,\n]*$)", tail)[0]
            for fragment, fronted in ((prefix, True), (tail, False)):
                if any(target not in allowed for target in _targets(fragment, fronted=fronted)):
                    return True
    return False
