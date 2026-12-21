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
    r"(?:^|(?<=[.!?;\n]))\s*(?P<scope>(?:теперь\s+)?"
    r"(?:(?:(?:доступны|разрешены)\s+)?(?:каналы(?: продвижения)?|используй(?:те)?)\b\s*[:—-]?\s*)?"
    r"(?:только|исключительно)\s+(?P<items>[^.!?;\n]{1,240})(?:[.!;]|(?=\n)|$))(?=\s|$)", re.I,
)
_SEPARATOR = re.compile(
    r"(?:\s|,|\b(?:и|или|в|во|на|органическ(?:ие|ая)|бесплатн(?:ые|ая)|"
    r"(?:посты|публикаци[ия])(?=\s+(?:в|во|на)\s))\b)+", re.I,
)
_ACTION = re.compile(
    r"\b(?:(?:о?публиковать|разместить|размещать|выложить|запустить|запускать|использовать|добавить)"
    r"|(?:опубликуй|публикуй|размести|размещай|выложи|запусти|запускай|используй|добавь)(?:те)?)\b", re.I,
)
_NEGATED = re.compile(r"\b(?:не|нельзя|не стоит|не нужно|не надо|не рекомендую|не получится)\s*$", re.I)


def explicit_channel_scope(text):
    """Keep the original complete clause, only for an unambiguous bounded list."""
    found = list(_LIST.finditer(text))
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


def _fronted_target(prefix, allowed):
    # The channel can precede the verb. Comparisons and refusals do not
    # authorize a channel and do not constitute a positive recommendation.
    for name in _NAME.finditer(prefix, max(0, len(prefix) - 48)):
        location = re.search(r"\b(?:в|во|на)\s+$", prefix[:name.start()], re.I)
        if (location and name.lastgroup not in allowed
                and not _NEGATED.search(prefix[:location.start()])
                and re.fullmatch(r"\s+(?:(?:тоже|также|ещ[её])\s+)?", prefix[name.end():], re.I)):
            return True
    return False


def outside_channels(text, scope):
    """Check direct positive actions, not comparisons or an explanation of exclusion."""
    allowed = {match.lastgroup for match in _NAME.finditer(scope)}
    # Commas between destinations of the same action do not end it.
    text = re.sub(r",\s*(?=(?:(?:а также|и|или)\s+)?(?:в|во|на)\s+"
                  r"(?!\s*\w+\s+(?:не|нельзя)\b))", " ", text, flags=re.I)
    for clause in re.split(r"[.!?;,\n]", text):
        for action in _ACTION.finditer(clause):
            prefix = clause[:action.start()]
            if _NEGATED.search(prefix):
                continue
            if _fronted_target(prefix, allowed):
                return True
            tail = re.split(r"\b(?:вместо|кроме|без|а не|но не|для сравнения|в сравнении)\b",
                            clause[action.end():], maxsplit=1, flags=re.I)[0]
            if any(match.lastgroup not in allowed for match in _NAME.finditer(tail)):
                return True
    return False
