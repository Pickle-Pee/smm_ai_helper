"""Closed, explicit channel choices from owner text; no model-derived authority."""
from dataclasses import dataclass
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
# Limit spelling tolerance to a single internal omission in a long imperative.
_IMPERATIVES = ("разместите", "опубликуйте", "выложите", "запланируйте", "продублируйте")
_OMISSIONS = sorted({word[:i] + word[i+1:] for word in _IMPERATIVES for i in range(1, len(word)-2)})
_ACTION = re.compile(
    r"\b(?:о?публиковать|разместить|размещать|выложить|запустить|запускать|использовать|добавить|"
    r"запланируй(?:те)?|запланировать|запостим|разместим|опубликуем|"
    r"поставь(?:те)? в очередь|" + "|".join(_OMISSIONS) + "|"
    r"продублировать|запостить|поделиться|скопировать|перенести|перепостить|репостнуть|переслать|"
    r"(?:скопируй|перенеси|перепости|перешли|репостни)(?:те)?|"
    r"(?:сделайте|настройте|запланируйте)\s+(?:кросс[- ]?постинг|репост)|"
    r"copy|transfer|move|forward|crosspost|расскажите(?=,?\s+как\b)|"
    r"(?:опубликуй|публикуй|размести|размещай|выложи|запусти|запускай|используй|добавь|"
    r"запости|дублируй|продублируй)(?:те)?|поделись|поделитесь|"
    r"(?:сдела(?:й(?:те)?|ть)|подготов(?:ь(?:те)?|ить)|созда(?:й(?:те)?|ть)|напиш(?:и(?:те)?|ем))"
    r"(?=\s+(?:\w+\s+){0,4}(?:пост(?:а|ы|ов)?|публикаци\w*|анонс|объявлени\w*|опрос|сторис|ролик)\b)|"
    r"publish|(?<!the )(?<!a )(?<!this )(?<!your )(?:post|schedule)|share|repost|upload|launch|use|cross-post)\b", re.I,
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
_HOW_TO = r"(?:о том|про то|инструкци(?:[юяи]|ей)|памятк(?:[ауи]|ой)|расскажите),?\s+как"
_TOPIC = re.compile(
    rf"\b(?:о|об|про|about|regarding|сравнени[ея]|comparison of|{_HOW_TO}|"
    r"обзор(?:ом|а)?(?=\s+\w+\s)|overview of|guide (?:to|on))\s+", re.I,
)
_NEW_ARM = re.compile(
    rf"(?:[;:—–]|\b(?:дубль|копи[яю]|дубликат|плюс|copy|duplicate|plus)\b|(?:,(?!\s+как\b)|\b(?:и|или|а|но|также|and|or|but|also))\s+"
    rf"(?:(?:\w+\s+)*(?:[—–-]\s*)?{_LOCATION}\s+)?$)", re.I,
)
_TOPIC_PAIR = re.compile(
    rf"и\s+\w+(?:ах|ях|ении|ании)\s+{_LOCATION}\s+$", re.I,
)
_FOLLOWING_LOCATION = re.compile(rf"^\s+{_LOCATION}\s+(?={_NAME.pattern})", re.I)
_ATTRIBUTION = re.compile(
    r"\b(?:раньше|ранее|прежде|previously|earlier)\s+(?:\w+\s+){0,2}"
    r"(?:советовали|рекомендовали|писали|suggested|recommended)\s*:?\s*$", re.I,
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


@dataclass(frozen=True)
class _Publication:
    """One affirmative action with its fronted and trailing arguments."""

    prefix: str
    tail: str

    def destinations(self):
        # A leading destination can govern content that follows the verb.
        # Carry that role across the verb but never into a different action.
        trailing = any(_destinations(self.tail))
        leading = tuple(_destinations(self.prefix, fronted=True, has_destination=trailing))
        yield from leading
        yield from _destinations(self.tail, has_destination=bool(leading))


def _destinations(fragment, *, fronted=False, has_destination=False):
    previous_end = None
    mentioned = False
    for name in _NAME.finditer(fragment):
        before = fragment[:name.start()]
        after = fragment[name.end():]
        gap = fragment[previous_end:name.start()]
        coordinated = previous_end is not None and _COORDINATION.fullmatch(gap)
        if not coordinated:
            # "post about X on VK" alone is ambiguous. Only a separate,
            # explicit destination licenses an embedded topic location.
            topic = _TOPIC.search(gap)
            embedded = False
            if topic and (has_destination or _FOLLOWING_LOCATION.match(after)):
                content = gap[topic.end():]
                arm = _NEW_ARM.search(content)
                # A coordinated topic in the Russian prepositional case
                # ("о рекламе и продажах") is still part of the title.
                embedded = not arm or _TOPIC_PAIR.fullmatch(arm[0])
            mentioned = _ROLE.search(before) or embedded or (has_destination and _HISTORY.search(before))
            if fronted and not re.search(rf"\b{_LOCATION}\s+$", before, re.I):
                mentioned = True
        previous_end = name.end()
        if mentioned or re.match(r"\s+(?:исключите|исключаем|нельзя|exclude|is excluded)\b", after, re.I):
            continue
        has_destination = True
        yield name.lastgroup


def _fronted_argument(prefix):
    # A complete assertion before the comma is not governed by the
    # imperative. Keep coordinated lists ending in a platform together.
    parts = prefix.split(",")
    for i in range(len(parts) - 2, -1, -1):
        names = list(_NAME.finditer(parts[i]))
        if names and parts[i][names[-1].end():].strip() and re.search(
            r"\b(?:у конкурента|был[аио]?|раньше|прежде|was|were|previously)\b", parts[i], re.I,
        ):
            return ",".join(parts[i + 1:])
    return prefix


def _publications(clause):
    actions = []
    for candidate in _ACTION.finditer(clause):
        if actions and candidate[0].lower() in {"post", "schedule"}:
            # "Publish a Telegram post" contains a nominal object, not
            # another imperative. Preserve the platform on the first action.
            between = clause[actions[-1].end():candidate.start()]
            if _NAME.search(between) and re.fullmatch(
                r"\s*(?:(?:a|the|your|this)\s+)?", _NAME.sub("", between), re.I,
            ):
                continue
        if actions:
            between = clause[actions[-1].end():candidate.start()]
            # Infinitives in how-to titles belong to the outer topic.
            if re.search(r"\babout how to\s+$", between, re.I) or (
                candidate[0].lower().endswith("ть")
                and re.search(rf"\b{_HOW_TO}\s+$", actions[-1][0] + between, re.I)
            ):
                continue
        actions.append(candidate)
    for index, action in enumerate(actions):
        left = actions[index - 1].end() if index else 0
        right = actions[index + 1].start() if index + 1 < len(actions) else len(clause)
        prefix = clause[left:action.start()]
        tail = clause[action.end():right]
        if action[0].lower() == "расскажите":
            tail = action[0] + tail  # The verb is also the title introducer.
        if _NEGATED.search(prefix):
            # "Don't post on X, but on Y" has an affirmative second arm.
            contrast = re.search(rf"\b(?:а|но|but)\s+(?={_LOCATION}\s+)", tail, re.I)
            if not contrast:
                continue
            prefix, tail = "", tail[contrast.end():]
        if _NEGATED.search(tail):
            tail = re.split(r"[,\n](?=[^,\n]*$)", tail)[0]
        if index:
            # Don't reassign a prior (possibly negated) action's arguments.
            prefix = re.split(r"[,\n]|\b(?:а|но|и|and|but)\b", prefix, flags=re.I)[-1]
        yield _Publication(_fronted_argument(prefix), tail)


# Nominal assignment and anaphora can be in separate blocks. Retain the
# assignment as a binding, never as a change to the owner's permissions.
_SLOT = (
    r"(?:канал (?:для )?(?:публикации|размещения)|место публикации|площадка(?: для публикации)?|"
    r"publication channel|destination)"
)
_BINDING = re.compile(
    rf"^\s*(?:(?:ваш(?:а)?\s+)?{_SLOT}\s*[:—–-]\s*|"
    r"(?:для (?:публикации|размещения)|как (?:канал|площадку))\s+"
    r"(?:выберите|используйте|укажите)\s+)(.+)", re.I,
)
_REVERSE_BINDING = re.compile(rf"^\s*({_NAME.pattern})\s*[:—–-]\s*{_SLOT}\b", re.I)
_REFERENCE = re.compile(r"\b(?:там|туда|на н[её]м|на ней|there)\b", re.I)
_COPY = re.compile(
    rf"^\s*(?:а\s+)?{_LOCATION}\s+({_NAME.pattern})\s*[—–:-]\s*(?:копи[юя]|дубль|репост|анонс|пост|copy)\b", re.I,
)


def channel_names(text):
    return {match.lastgroup for match in _NAME.finditer(text)}


def publication_targets(text):
    """Independently recover affirmative destinations, including split advice."""
    def copy(match):
        if _ATTRIBUTION.search(text[:match.start()]):
            return " "
        if _ACTION.search(match[0]) or _NAME.fullmatch(match[0][1:-1].strip()):
            return match[0][1:-1]
        return " "

    binding = set()
    for clause in re.split(r"[.!?;]", _QUOTED_COPY.sub(copy, text)):
        for line in clause.splitlines():
            if assignment := _BINDING.match(line) or _REVERSE_BINDING.match(line):
                binding = channel_names(assignment[1])
        if duplicate := _COPY.match(clause):
            yield from channel_names(duplicate[1])
        for action in _publications(clause):
            if binding and _REFERENCE.search(action.prefix + " " + action.tail):
                yield from binding
            yield from action.destinations()


def outside_channels(text, scope):
    """Check affirmative destinations against the owner's closed list."""
    allowed = channel_names(scope)
    return any(target not in allowed for target in publication_targets(text))


_SOURCE = re.compile(rf"\b(?:из|с|со|from)\s+{_NAME.pattern}", re.I)


def valid_publications(prose, actions, scope):
    """Treat structured targets and independently reconstructed text as two vetoes."""
    if outside_channels("\n".join(text or "." for text in prose), scope):
        return False

    allowed = channel_names(scope)
    declared = [set() for _ in prose]
    for item in actions:
        index = item.block_index
        if index >= len(prose) or not (text := prose[index]):
            return False
        targets = set(item.target_channels)
        sources = set(item.source_channels)
        mentions = set(item.mentioned_channels)
        if not targets <= allowed or not (targets | sources | mentions) <= channel_names(text):
            return False
        if item.action in {"copy", "move", "crosspost"}:
            origins = {match.lastgroup for match in _SOURCE.finditer(text)}
            if sources != origins:
                return False
        elif sources:
            return False
        declared[index].update(targets)

    # A model cannot omit a detected recommendation, mislabel a destination
    # as a topic, or attribute it to another block. Conversely a recommendation
    # in novel phrasing still has to pass the structured authorization above.
    for text, targets in zip(prose, declared, strict=True):
        if text and (observed := set(publication_targets(text))) and observed != targets:
            return False
    return True
