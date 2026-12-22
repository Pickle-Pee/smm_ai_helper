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
# Communication predicates take either a message or an audience. Light
# verbs only denote publication with a media object in the same clause.
_COMMUNICATE = (
    r"рассказать|расскаж(?:и(?:те)?|ем)|рассказыва(?:ть|й(?:те)?)|"
    r"сообщ(?:и(?:те|ть)?|им)|сообща(?:ть|й(?:те)?)|объяв(?:и(?:те|ть)?|им)|"
    r"напомн(?:и(?:те|ть)?|им)|покаж(?:и(?:те)?|ем)|показать|"
    r"напиш(?:и(?:те)?|ем)|написать|анонсир(?:уй(?:те)?|овать|уем)|"
    r"оповест(?:и(?:те|ть)?|им)|предлож(?:и(?:те|ть)?|им)|announce|tell|notify|remind"
)
_MEDIA = r"пост(?:а|ы|ов)?|публикаци\w*|анонс\w*|объявлени\w*|опрос|сторис|ролик|реклам[ауые]|афиш[ауые]"
_LIGHT = (
    r"с?дела(?:й(?:те)?|ть|ем)|подготов(?:ь(?:те)?|ить)|созда(?:й(?:те)?|ть)|"
    r"да(?:й(?:те)?|ть|дим|ва(?:й(?:те)?|ть))|подать|подай(?:те)?"
)
_MEDIA_OBJECT = re.compile(rf"\b(?:{_MEDIA})\b", re.I)
_ACTION = re.compile(
    r"\b(?:о?публиковать|разместить|размещать|выложить|запустить|запускать|использовать|добавить|"
    r"выложим|выкладывать|выкладывай(?:те)?|загруз(?:и(?:те)?|ить)|загружа(?:й(?:те)?|ть)|"
    r"запланируй(?:те)?|запланировать|запостим|разместим|опубликуем|"
    r"поставь(?:те)? в очередь|" + "|".join(_OMISSIONS) + "|"
    rf"запостить|поделиться|{_COMMUNICATE}|"
    r"(?P<transfer>разошл(?:и(?:те)?|[её]м)|разослать|рассыла(?:ть|й(?:те)?)|копируй(?:те)?|отправ(?:ь(?:те)?|ляй(?:те)?|ить|лять|им)|send|"
    r"(?:про)?дублируй(?:те)?|продублировать|скопировать|перенести|перепостить|репостнуть|переслать|перекинуть|"
    r"(?:скопируй|перенеси|перепости|перешли|репостни|перекинь)(?:те)?|"
    r"(?:с?дела(?:й(?:те)?|ть)|настройте|запланируйте)\s+(?:кросс[- ]?постинг|(?:пе)?репост)|"
    r"copy|transfer|move|forward|cross-?post|repost)|"
    r"(?:опубликуй|публикуй|размести|размещай|выложи|запусти|запускай|используй|добавь|"
    r"запости)(?:те)?|поделись|поделитесь|"
    rf"(?P<light>{_LIGHT})|"
    r"publish|(?<!the )(?<!a )(?<!this )(?<!your )(?:post|schedule)|share|upload|launch|use)\b", re.I,
)
_NEGATED = re.compile(
    r"\b(?:не|нельзя|не стоит|не следует|не нужно|не надо|не рекоменду(?:ю|ем)|не совету(?:ю|ем)|не получится|"
    r"запрещено|запрещается|воздержитесь от|необходимо исключить|not|never|avoid|don['’]t)(?:\s+(?:сейчас|пока|также|ever|to))?\s*$", re.I,
)
_NEGATED_AFTER = re.compile(r"^\s+(?:(?:пока|сейчас)\s+)?не\s+(?:стоит|следует|нужно|надо|рекомендуется)\b", re.I)
# Each name has a local role. Only a coordinated list inherits the previous
# role, so 'без скидки в VK' cannot act like 'без VK'.
_CONTAINER = (
    r"(?:(?:(?:[нв]аш(?:у|ей|ем|его|е)?|сво(?:ю|ей|[её]м|его|[её]|й))\s+)?"
    r"(?:групп[уеы]|сообществ[оеа]|канал[ае]?|страниц[уеы]|чат[ае]?|лент[уеы]|паблик[ае]?|профил[ьея]|стен[уеы])|(?:(?:the|our|your)\s+)?(?:group|channel))"
)
_RECIPIENT = r"(?:подписчикам|пользователям|читателям|участникам|аудитории|клиентам)"
_LOCATION = rf"(?:в|во|на|для|через|{_RECIPIENT}|on|in|to|via|for)(?:\s+{_CONTAINER})?"
_PLACEMENT = re.compile(rf"\b{_LOCATION}\s+$", re.I)
_VENUE = re.compile(rf"\b(?:(?:в|во|на|on|in)\s+{_CONTAINER}|через|via|подписчикам|пользователям|читателям|участникам)\s+$", re.I)
_AUDIENCE = re.compile(
    rf"\b(?:для|среди)\s+(?:подписчиков|пользователей|читателей|участников|аудитории|клиентов)"
    rf"(?:\s+{_CONTAINER})?\s+$", re.I,
)
# Noun phrases attributing a property to a platform, as distinct from
# locative complements. They must never swallow a new publication arm.
_CONTENT = re.compile(
    r"\b(?:разбор\w*|анализ\w*|обзор\w*|исследовани\w*|сопоставлени\w*|статистик\w*|"
    r"результат\w*|данны[мех]|отч[её]т\w*|вывод\w*|отзыв\w*|сравнени\w*|"
    r"(?:analysis|review|overview|report|comparison)(?= (?:of|about|regarding)\b))\b", re.I,
)
_PROHIBITION = re.compile(r"\b(?:запрещено|запрещается|нельзя|не допускается|is forbidden)\s*$", re.I)
_ORIGIN = rf"(?:из|с|со|from)(?:\s+{_CONTAINER})?"
_ROLE = re.compile(
    rf"\b(?:{_ORIGIN}|от|об?|про|перед|насч[её]т|без|кроме|вместо|не|по сравнению с|сравнени[ея]|"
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
    r"overview of|guide (?:to|on))\s+", re.I,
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
    verb: str
    transfer: bool

    def roles(self):
        # Resolve against the other side of the verb without using model
        # annotations. A title can precede its publication destination.
        trailing = tuple(_arguments(self.tail, transfer=self.transfer))
        leading = tuple(_arguments(self.prefix, transfer=self.transfer, fronted=True, placed=any(
            role == "target" for _, role in trailing
        )))
        if any(role == "target" for _, role in leading):
            trailing = tuple(_arguments(self.tail, transfer=self.transfer, placed=True))
        return leading + trailing

    def kind(self, sources):
        if re.search(r"кросс|cross", self.verb):
            return "crosspost"
        if re.match(r"перекин|transfer|forward|перешл|пересл", self.verb):
            return "transfer"
        if re.match(r"перен|move", self.verb):
            return "move"
        if sources or re.search(r"копир|дублир|репост|copy|repost", self.verb):
            return "copy"
        if re.match(r"заплан|поставь|schedule", self.verb):
            return "schedule"
        return "publish"


def _argument_role(gap, after, *, transfer, fronted, placed, standalone):
    if _AUDIENCE.search(gap):
        return "audience"
    if _ROLE.search(gap):
        if re.search(rf"\b{_ORIGIN}\s+$", gap, re.I) and (
            transfer or not (_TOPIC.search(gap) or _CONTENT.search(gap))
        ):
            return "source"
        return "mention"
    location = _PLACEMENT.search(gap)
    if fronted and not location and not standalone:
        return "mention"
    if placed or _FOLLOWING_LOCATION.match(after):
        if _HISTORY.search(gap):
            return "mention"
        topic = _TOPIC.search(gap)
        content = _CONTENT.search(gap)
        # An explicit page or recipient is delivery evidence. A bare
        # platform after a content noun modifies that noun. Never infer
        # a topic from the mere presence of a second platform.
        # In a report about a process, "via" can describe the
        # process itself. A separate delivery arm still wins below.
        via = content and topic and content.start() < topic.start() and re.search(r"\b(?:через|via)\s+$", gap, re.I)
        if topic and (via or not _VENUE.search(gap)):
            arm = _NEW_ARM.search(gap[topic.end():])
            if not arm or _TOPIC_PAIR.fullmatch(arm[0]):
                return "topic"
        # "аудитории" can also be the genitive complement of a noun.
        complement = not location or re.search(r"\bаудитории\s+$", gap, re.I)
        if content and complement and not _NEW_ARM.search(gap[content.end():]):
            return "topic"
    return "target"


def _arguments(fragment, *, transfer, fronted=False, placed=False):
    previous_end = None
    role = None
    for name in _NAME.finditer(fragment):
        gap = fragment[previous_end:name.start()]
        # A coordinated nominal list shares a role. A new preposition
        # introduces its own argument ("из ВК и в Facebook").
        if re.match(r"\s+(?:исключите|исключаем|нельзя|exclude|is excluded)\b", fragment[name.end():], re.I):
            role = "excluded"
        elif not (role and _COORDINATION.fullmatch(gap) and not _PLACEMENT.search(gap)):
            role = _argument_role(
                gap, fragment[name.end():], fronted=fronted, placed=placed,
                transfer=transfer, standalone=name[0].casefold() == "вконтакте",
            )
        previous_end = name.end()
        placed |= role == "target"
        yield name.lastgroup, role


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


_BOUNDARY = re.compile(r"[,\n]|\b(?:а|но|и|and|but)\b", re.I)


def _partition_arguments(between, *, negated):
    """Split once for both predicates. Never split inside a coordinated list."""
    names = list(_NAME.finditer(between))
    if names:
        first = names[-1]
        for prior in reversed(names[:-1]):
            join = between[prior.end():first.start()]
            if not _COORDINATION.fullmatch(join) or ("," in join and _PLACEMENT.search(join)):
                break
            first = prior
        before = between[:first.start()]
        if not _BOUNDARY.search(between[names[-1].end():]) and (
            _PLACEMENT.search(before) or re.search(rf"\b{_ORIGIN}\s+$", before, re.I)
            or first[0].casefold() == "вконтакте"
        ):
            separators = list(_BOUNDARY.finditer(before))
            # With no leading boundary, opposing predicates can share
            # a conjunction between two independent prepositions.
            # A dash after the list closes it before the next predicate.
            closed = re.match(r"\s*[—–-]", between[names[-1].end():])
            if not separators and not closed and bool(_NEGATED.search(between)) != negated:
                last_prefix = between[:names[-1].start()]
                if _PLACEMENT.search(last_prefix):
                    separators = list(_BOUNDARY.finditer(last_prefix))
            if separators:
                cut = separators[-1]
                return between[:cut.start()], between[cut.end():]
    # The next predicate can have its own negation even without a comma.
    negation = _NEGATED.search(between)
    if negation:
        return between[:negation.start()], between[negation.start():]
    return between, ""


def _publications(clause):
    actions = []
    for candidate in _ACTION.finditer(clause):
        if candidate["light"]:
            left = actions[-1].end() if actions else 0
            before = re.split(r"[,;]", clause[left:candidate.start()])[-1]
            after = clause[candidate.end():].split(",", 1)[0]
            if not _MEDIA_OBJECT.search(before) and not _MEDIA_OBJECT.search(after):
                continue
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
    if not actions:
        return
    prefixes = [clause[:actions[0].start()]]
    tails = []
    for left, right in zip(actions, actions[1:]):
        tail, prefix = _partition_arguments(
            clause[left.end():right.start()], negated=bool(_NEGATED.search(prefixes[-1])),
        )
        tails.append(tail)
        prefixes.append(prefix)
    tails.append(clause[actions[-1].end():])
    for action, prefix, tail in zip(actions, prefixes, tails, strict=True):
        if action[0].lower() == "расскажите" and re.match(r",?\s+как\b", tail, re.I):
            tail = action[0] + tail  # The verb is also the title introducer.
        prohibited = (
            action[0].lower().endswith("ть") and "," not in tail
            and not re.search(r"\bне\s+(?:запрещено|запрещается)\b", tail, re.I)
            and _PROHIBITION.search(tail)
        )
        if _NEGATED.search(prefix) or _NEGATED_AFTER.match(tail) or prohibited:
            # "Don't post on X, but on Y" has an affirmative second arm.
            contrast = re.search(rf"\b(?:а|но|but)\s+(?={_LOCATION}\s+)", tail, re.I)
            if not contrast:
                continue
            prefix, tail = "", tail[contrast.end():]
        yield _Publication(_fronted_argument(prefix), tail, action[0].casefold(), bool(action["transfer"]))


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


_ASSIGNMENT = re.compile(
    rf"^\s*(?:{_MEDIA}|копи[юя]|дубль|репост)(?:\s+\w+){{0,3}}\s*[—–:-]\s+{_LOCATION}\s+({_NAME.pattern})\b", re.I,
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
        if assignment := _COPY.match(clause) or _ASSIGNMENT.match(clause):
            yield channel_names(assignment[1]), frozenset(), "publish"
        for action in _publications(clause):
            roles = action.roles()
            targets = {name for name, role in roles if role == "target"}
            arguments = action.prefix + " " + action.tail
            if binding and _REFERENCE.search(arguments):
                targets.update(binding)
            if targets:
                sources = frozenset(name for name, role in roles if role == "source")
                yield targets, sources, action.kind(sources)


def publication_targets(text):
    for targets, _, _ in _recommendations(text):
        yield from targets


def outside_channels(text, scope):
    """Check affirmative destinations against the owner's closed list."""
    allowed = channel_names(scope)
    return any(target not in allowed for target in publication_targets(text))


def _roles(text):
    return Counter((frozenset(targets), sources, kind) for targets, sources, kind in _recommendations(text))


def _consistent(observed, claims):
    # Some transfer verbs leave copying versus moving unspecified.
    # Match the unambiguous actions first, preserving multiplicity.
    unmatched = claims - observed
    for (targets, sources, kind), count in (observed - claims).items():
        if kind != "transfer":
            return False
        for _ in range(count):
            key = (targets, sources, "copy")
            if not unmatched[key]:
                key = (targets, sources, "move")
            if not unmatched[key]:
                return False
            unmatched[key] -= 1
    return not +unmatched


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
        # Promotion and publication can use the same verb. Transfers,
        # scheduling and individual action boundaries carry distinct claims.
        claims = Counter(
            (frozenset(item.target_channels), frozenset(item.source_channels),
             "publish" if item.action == "promote" else item.action)
            for item in items
        )
        if not _consistent(observed, claims):
            return False
        verified.update(observed)

    # A split imperative may be invisible in both individual blocks. Require
    # every recovered destination to have an authorized declaration as well.
    combined = "\n".join(text or "." for text in prose)
    return _roles(combined) <= verified
