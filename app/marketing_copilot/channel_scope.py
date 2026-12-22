"""Closed, explicit channel choices from owner text; no model-derived authority."""
from collections import Counter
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
    r"выложим|выкладывать|выкладывай(?:те)?|загруз(?:и(?:те)?|ить)|загружа(?:й(?:те)?|ть)|"
    r"запланируй(?:те)?|запланировать|запостим|разместим|опубликуем|анонсируем|"
    r"поставь(?:те)? в очередь|" + "|".join(_OMISSIONS) + "|"
    r"запостить|поделиться|"
    r"(?P<transfer>разошли(?:те)?|рассылай(?:те)?|отправ(?:ь(?:те)?|ляй(?:те)?|ить|лять|им)|send|"
    r"(?:про)?дублируй(?:те)?|продублировать|скопировать|перенести|перепостить|репостнуть|переслать|перекинуть|"
    r"(?:скопируй|перенеси|перепости|перешли|репостни|перекинь)(?:те)?|"
    r"(?:с?дела(?:й(?:те)?|ть)|настройте|запланируйте)\s+(?:кросс[- ]?постинг|(?:пе)?репост)|"
    r"copy|transfer|move|forward|cross-?post|repost)|расскажите(?=,?\s+как\b)|"
    r"(?:опубликуй|публикуй|размести|размещай|выложи|запусти|запускай|используй|добавь|"
    r"запости)(?:те)?|поделись|поделитесь|"
    r"(?:сдела(?:й(?:те)?|ть)|подготов(?:ь(?:те)?|ить)|созда(?:й(?:те)?|ть)|напиш(?:и(?:те)?|ем))"
    r"(?=\s+(?:\w+\s+){0,4}(?:пост(?:а|ы|ов)?|публикаци\w*|анонс|объявлени\w*|опрос|сторис|ролик)\b)|"
    r"publish|(?<!the )(?<!a )(?<!this )(?<!your )(?:post|schedule)|share|upload|launch|use)\b", re.I,
)
_NEGATED = re.compile(
    r"\b(?:не|нельзя|не стоит|не следует|не нужно|не надо|не рекоменду(?:ю|ем)|не совету(?:ю|ем)|не получится|"
    r"not|never|avoid|don['’]t)(?:\s+(?:сейчас|пока|также|ever|to))?\s*$", re.I,
)
_NEGATED_AFTER = re.compile(r"^\s+(?:(?:пока|сейчас)\s+)?не\s+(?:стоит|следует|нужно|надо|рекомендуется)\b", re.I)
# Each name has a local role. Only a coordinated list inherits the previous
# role, so 'без скидки в VK' cannot act like 'без VK'.
_CONTAINER = (
    r"(?:(?:(?:[нв]аш(?:у|ей|ем|его|е)?|сво(?:ю|ей|[её]м|его|[её]|й))\s+)?"
    r"(?:групп[уеы]|сообществ[оеа]|канал[ае]?|страниц[уеы])|(?:(?:the|our|your)\s+)?(?:group|channel))"
)
_LOCATION = rf"(?:в|во|на|для|через|подписчикам|on|in|to|via|for)(?:\s+{_CONTAINER})?"
_ORIGIN = rf"(?:из|с|со|from)(?:\s+{_CONTAINER})?"
_SOURCE = re.compile(rf"\b{_ORIGIN}\s+{_NAME.pattern}", re.I)
_ROLE = re.compile(
    rf"\b(?:{_ORIGIN}|от|об?|про|насч[её]т|без|кроме|вместо|не|по сравнению с|сравнени[ея]|"
    rf"about|without|except|instead of|compared to|comparison of|not|versus|vs)"
    rf"(?:\s+{_LOCATION})?\s*$", re.I,
)
_COORDINATION = re.compile(
    rf"\s*(?:,|,?\s*(?:и|или|а также|and|or|&))\s*(?:{_LOCATION}\s+)?", re.I,
)
_HOW_TO = r"(?:о том|про то|инструкци(?:[юяи]|ей)|памятк(?:[ауи]|ой)|расскажите),?\s+как"
_TOPIC = re.compile(
    rf"\b(?:о|об|про|about|regarding|сравнени[ея]|comparison of|{_HOW_TO}|"
    r"(?:памятк[ауи]|инструкци[юяи]|руководство)\s+по\s+(?:работе\s+с|ведению|настройке)\s+"
    r"(?:рекламы(?=\s+в\b)|групп(?:ами|ой|ы)?|сообществ(?:ами|ом|а)?|канал(?:ами|ом|ов|а)|страниц(?:ами|ей|ы)?)|"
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
    transfer: bool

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
                # "ВКонтакте" can include the preposition itself, unlike
                # bare "ВК". Do not reinterpret a source or a title.
                if name[0].casefold() != "вконтакте":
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
        if _NEGATED.search(prefix) or _NEGATED_AFTER.match(tail):
            # "Don't post on X, but on Y" has an affirmative second arm.
            contrast = re.search(rf"\b(?:а|но|but)\s+(?={_LOCATION}\s+)", tail, re.I)
            if not contrast:
                continue
            prefix, tail = "", tail[contrast.end():]
            # In "не публикуйте, а в ТГ разместите" the next verb owns
            # this destination. Do not invent a second recommendation.
            if index + 1 < len(actions) and re.fullmatch(rf"{_LOCATION}\s+{_NAME.pattern}\s*", tail, re.I):
                continue
        if _NEGATED.search(tail):
            tail = re.split(r"[,\n](?=[^,\n]*$)", tail)[0]
        if index:
            # Don't reassign a prior (possibly negated) action's arguments.
            prefix = re.split(r"[,\n]|\b(?:а|но|и|and|but)\b", prefix, flags=re.I)[-1]
        yield _Publication(_fronted_argument(prefix), tail, action.lastgroup == "transfer")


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


def _recommendations(text):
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
            yield channel_names(duplicate[1]), frozenset()
        for action in _publications(clause):
            targets = set(action.destinations())
            arguments = action.prefix + " " + action.tail
            if binding and _REFERENCE.search(arguments):
                targets.update(binding)
            if targets:
                # A publication may imply a transfer ("пост из ВК"), but
                # a story *about* moving from VK has no such source.
                sources = frozenset(
                    m.lastgroup for m in _SOURCE.finditer(arguments)
                    if action.transfer or not _TOPIC.search(arguments[:m.start()])
                )
                yield targets, sources


def publication_targets(text):
    for targets, _ in _recommendations(text):
        yield from targets


def outside_channels(text, scope):
    """Check affirmative destinations against the owner's closed list."""
    allowed = channel_names(scope)
    return any(target not in allowed for target in publication_targets(text))


def _roles(text):
    return Counter((target, sources) for targets, sources in _recommendations(text) for target in targets)


def valid_publications(prose, actions, scope):
    """Treat structured targets and independently reconstructed text as two vetoes."""
    allowed = channel_names(scope)
    declared = [[] for _ in prose]
    for item in actions:
        index = item.block_index
        if index >= len(prose) or not (text := prose[index]):
            return False
        targets = set(item.target_channels)
        sources = frozenset(item.source_channels)
        mentions = set(item.mentioned_channels)
        if not targets <= allowed or not (targets | sources | mentions) <= channel_names(text):
            return False
        if sources and item.action not in {"copy", "move", "crosspost"}:
            return False
        declared[index].append(item)

    # Count recommendations rather than merging their destinations. In
    # particular two transfers in one block may have different origins.
    verified = Counter()
    for text, items in zip(prose, declared, strict=True):
        if not text:
            continue
        observed = _roles(text)
        # Keep source validation for declared transfers even when their
        # wording is unknown. A single block can describe several origins.
        transfers = [item for item in items if item.action in {"copy", "move", "crosspost"}]
        if transfers:
            origins = {match.lastgroup for match in _SOURCE.finditer(text)}
            if {source for item in transfers for source in item.source_channels} != origins:
                return False
        if not observed:
            continue
        claims = Counter(
            (target, frozenset(item.source_channels)) for item in items for target in set(item.target_channels)
        )
        if observed != claims:
            return False
        verified.update(observed)

    # A split imperative may be invisible in both individual blocks. Require
    # every recovered destination to have an authorized declaration as well.
    combined = "\n".join(text or "." for text in prose)
    return _roles(combined) <= verified
