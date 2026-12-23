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
_WHEN = r"(?:(?:теперь|сейчас|отныне|далее|впредь|now)\s+)?"
_CHANNEL_NOUN = r"(?:наш[аи]?\s+)?(?:канал(?:ы)?|площадк[аи])(?: продвижения)?"
_OWNER_VERB = (
    r"(?:мы\s+)?(?:работаем|используем|оставляем|выбираем|публикуем|продвигаемся|"
    r"будем\s+(?:работать|использовать|публиковать(?:ся)?|продвигаться))"
)
_LIST = re.compile(
    rf"(?:^|(?<=[.!?;\n]))\s*(?P<scope>{_WHEN}(?:"
    rf"(?:(?:(?:доступны|разрешены)\s+)?{_CHANNEL_NOUN}|{_OWNER_VERB}|используй(?:те)?|channels|use)\b\s*[:—–-]?\s*)?"
    rf"{_WHEN}(?:только|исключительно|only)\s+(?P<items>[^.!?;\n]{{1,240}})(?:[.!;]|(?=\n)|$))(?=\s|$)", re.I,
)
_SINGLE = re.compile(
    rf"{_WHEN}(?:наш[а]?\s+)?(?:единственный канал|единственная площадка)(?: продвижения)?"
    r"\s*[:—–-]?\s*(.+?)[.!]?", re.I,
)
_SEPARATOR = re.compile(
    r"(?:\s|,|\b(?:и|или|в|во|на|and|or|on|органическ(?:ие|ая)|бесплатн(?:ые|ая)|"
    r"(?:посты|публикаци[ия])(?=\s+(?:в|во|на)\s))\b)+", re.I,
)
# Only whole owner clauses can alter permissions. In particular a question
# or an instruction quoted inside a question does not grant access.
_DENY = re.compile(
    r"(?:(?:теперь|сейчас|отныне|now)\s+)?(?:(?:без|исключ(?:и(?:те|ть|м|ть из плана)?|аем)|отказываемся от|(?:больше )?не (?:будем )?использ(?:уй(?:те)?|уем|овать)|"
    r"нельзя использовать|запрещ(?:[её]н[аыо]?|аю|ается)(?: использовать)?|запрещ[её]нный канал|"
    r"(?:все каналы |всё |все )?кроме|исключая|without|except|exclude|do not use)\b\s*:?\s*(?P<names>.+?)(?: из плана)?|"
    r"(?P<subject>.+?)\s+(?:запрещ[её]н[аы]?|под запретом|нельзя|исключите|исключаем|исключ[её]н[аы]?|(?:больше )?не (?:используем|будем использовать)|не использовать|is forbidden))",
    re.I,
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
# Outreach can have a non-media object. Keep object-dependent predicates
# separate from invitations and promotion, which imply contact themselves.
_OUTREACH = (
    r"пригла(?:с(?:и(?:те|ть)?|им)|ша(?:й(?:те)?|ть|ем))|зов(?:и(?:те)?|ём)|позов(?:и(?:те)?|ём)|"
    r"направ(?:ь(?:те)?|ить|ляйте)|перенаправ(?:ь(?:те)?|ить)|привле(?:к(?:и(?:те)?|ать|айте|аем)|чь)|продвига(?:й(?:те)?|ть|ем)|"
    r"рекламир(?:уй(?:те)?|овать|уем)|invite|promote|advertise|attract"
)
_ACQUIRE = (
    r"соб(?:ер(?:и(?:те)?|[её]м)|рать|ира(?:й(?:те)?|ть|ем))|при(?:м(?:и(?:те)?|ем)|нять|нима(?:й(?:те)?|ть|ем))|"
    r"набира(?:й(?:те)?|ть)|прив(?:еди(?:те)?|ести|оди(?:те)?)|"
    r"запиши(?:те)?|запис(?:ыва(?:й(?:те)?|ть)|ать)|получ(?:и(?:те|ть)?|а(?:й(?:те)?|ть))|набер(?:и(?:те)?|[её]м)|"
    r"вед(?:и(?:те)?|ём)|вести|collect|gather|generate"
)
_SETUP = r"остав(?:ь(?:те)?|ить)|настро(?:й(?:те)?|ить)|организ(?:уй(?:те)?|овать)|откр(?:ой(?:те)?|ыть)"
_RESEARCH = re.compile(r"\b(?:статистик\w*|данны[ех]|сведени\w*|информаци\w*|метрик\w*|отч[её]т\w*)\b", re.I)
_CONVERSION = re.compile(
    r"\b(?:заяв(?:к\w*|ок)|заказ\w*|лид(?:ы|ов|а)?|запис[ьи]|регистраци\w*|обращени\w*|контакт\w*|"
    r"брон(?:и|ь)|подпис(?:к\w*|чик\w*)|клиент\w*|покупател\w*|участник\w*|аудитори\w*|трафик\w*|"
    r"предзаказ\w*|отклик\w*|leads?|orders?|applications?|signups?)\b", re.I,
)
_MEDIA_OBJECT = re.compile(rf"\b(?:{_MEDIA}|таргетинг\w*|форм[ауые]|лендинг\w*)\b", re.I)
_MANAGED = re.compile(r"\b(?:групп[уы]|сообщество|канал|страницу|паблик)\b", re.I)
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
    rf"(?P<light>{_LIGHT})|(?P<outreach>{_OUTREACH})|(?P<setup>{_SETUP})|(?P<acquire>{_ACQUIRE})|"
    r"publish|(?<!the )(?<!a )(?<!this )(?<!your )(?:post|schedule)|share|upload|launch|use)\b", re.I,
)
_NEGATED = re.compile(
    r"\b(?:не|нельзя|не стоит|не следует|не нужно|не надо|не рекоменду(?:ю|ем)|не совету(?:ю|ем)|не получится|"
    r"запрещено|запрещается|(?:воздержитесь|откажитесь|отказаться|откажемся|отказываемся) от"
    r"(?: (?:идеи|плана|предложения|попытки|намерения))?|не пытайтесь|не планируйте|не будем|"
    r"необходимо исключить|not|never|avoid|don['’]t)(?:\s+(?:сейчас|пока|также|ever|to))?\s*$", re.I,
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
_HOW_CLAUSE = re.compile(rf"\b{_HOW_TO}\b", re.I)
_GUIDE = re.compile(
    rf"\b(?:{_HOW_TO}|(?:памятк\w+|инструкци\w+|руководств\w+|гайд\w*|(?:видео)?урок\w*)\s+по)\s+", re.I,
)
# A process can take its own locative complement inside an analysis.
_PROCESS = re.compile(
    r"\b(?:продвижени\w*|размещени\w*|продаж\w*|реклам[ыае]|модераци\w*|привлечени\w*|"
    r"работ[ыае]|публикаци\w*|настройк\w*|охват\w*|конверси\w*|переход\w*)\s+(?:в|во|на)\s+(?:\w+\s+)?$", re.I,
)
_TOPIC = re.compile(
    rf"\b(?:о|об|про|about|regarding|сравнени[ея]|comparison of|{_HOW_TO}|"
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
    return bool(_NAME.search(items) and not _SEPARATOR.sub("", _NAME.sub(" ", items)))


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
        if single := _SINGLE.fullmatch(clause.strip()):
            if not _names_only(single[1]):
                return sentence
            clause = "Только " + single[1]
        elif not any(_exclusions(clause)):
            choice = _LIST.fullmatch(clause)
            if not choice or not _names_only(choice["items"]):
                return sentence
        result.append(clause)
    return "; ".join(result) + ending


def explicit_channel_scope(text, *, clarify=False):
    """Keep only complete, unambiguous owner restrictions."""
    clean = _QUOTED_COPY.sub("…", text)
    # Coordinate only complete owner clauses, in either order. Never split
    # a question or treat the consequent of a condition as a new decision.
    clean = re.sub(r"[^.!?;\n]+[.!?]?", _owner_sentence, clean)
    found = [m for m in _LIST.finditer(clean) if _names_only(m["items"])]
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


def _allowed_channels(scope):
    denied = channel_names(" ".join(_exclusions(scope)))
    if match := _LIST.search(scope):
        return channel_names(match["items"]) - denied
    return set(_CHANNELS) - denied if denied else channel_names(scope)


def needs_channel_choice(scope):
    return bool(scope and not _allowed_channels(scope))


def owner_channel_update(previous, text, *, withdrawn=False):
    """Apply the same explicit owner changes to an ordinary chat's known channels."""
    if add := _addition(text.strip()):
        names = channel_names(" ".join(previous))
        if add["base"] and not channel_names(add["base"]) <= names:
            return []
        result = list(previous)
        for match in _NAME.finditer(add["items"]):
            if match.lastgroup not in names:
                names.add(match.lastgroup)
                result.append(match[0])
        return result
    if withdrawn and _names_only(text.strip().rstrip(".!")):
        return [m[0] for m in _NAME.finditer(text)]
    change = explicit_channel_scope(text, clarify=True)
    if not change:
        return None
    if replaces_channel_scope(change):
        allowed = _allowed_channels(change)
        return list(dict.fromkeys(m[0] for m in _NAME.finditer(change) if m.lastgroup in allowed))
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
            names = _allowed_channels(scope) if scope else set()
            if len(names) != 2:
                scope = _closed(pair) if len(pair) == 2 else _UNRESOLVED
            pair = set()
        elif add := _addition(text):
            names = _allowed_channels(scope) if scope else set()
            if add["base"] and not channel_names(add["base"]) <= names:
                scope = _UNRESOLVED
            elif scope:
                scope = _closed(names | channel_names(add["items"]))
            pair = set()
        elif change := explicit_channel_scope(text, clarify=True):
            old = _allowed_channels(scope) if scope else set()
            scope = update_channel_scope(scope, change)
            new = _allowed_channels(scope)
            pair = set()
            if replaces_channel_scope(change) and len(old) == len(new) == 1 and not any(_exclusions(change)):
                pair = old | new
    return scope


def current_channel_scope(packet):
    return resolve_channel_history(packet.get("channel_scope"), [
        *(turn["user"] for turn in packet["dialogue"]), packet["current_question"],
    ])


@dataclass(frozen=True)
class _Publication:
    """One affirmative action with its fronted and trailing arguments."""

    prefix: str
    tail: str
    verb: str
    transfer: bool
    outreach: bool

    def roles(self):
        # Resolve against the other side of the verb without using model
        # annotations. A title can precede its publication destination.
        trailing = tuple(_arguments(self.tail, transfer=self.transfer))
        leading = tuple(_arguments(self.prefix, transfer=self.transfer, fronted=True, placed=any(
            role == "target" for _, role in trailing
        )))
        if any(role == "target" for _, role in leading):
            trailing = tuple(_arguments(self.tail, transfer=self.transfer, placed=True))
        roles = leading + trailing
        # Recruiting from a channel uses it to reach customers. The same
        # preposition on a transfer marks the origin of existing content.
        if self.outreach:
            return tuple((name, "target" if role == "source" else role) for name, role in roles)
        return roles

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
    if fronted and not gap.strip() and re.fullmatch(r"\s*[:—–-]\s*", after):
        return "target"
    if fronted and not location and not standalone:
        return "mention"
    if placed or _FOLLOWING_LOCATION.match(after):
        if _HISTORY.search(gap):
            return "mention"
        # Resolve the object of the outer predicate before considering a
        # venue inside a dependent how-to clause. Coordination ends that object.
        guide = _GUIDE.search(gap)
        if guide and _HOW_CLAUSE.match(guide[0]) and re.search(
            r"\bи\s+\w+(?:ть|чь|ти)\b[^,;:—–]*$", gap[guide.end():], re.I,
        ):
            return "topic"
        if guide and not _NEW_ARM.search(gap[guide.end():]) and (
            not _VENUE.search(gap) or _HOW_CLAUSE.match(guide[0]) or _PROCESS.search(gap)
        ):
            return "topic"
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
        comparison = re.search(r"\b(?:отличи\w*|различи\w*)\s+[^,;]+?\s+от\s+[^,;]+?\s+(?:в|на)\s+$", gap, re.I)
        if content and (complement or _PROCESS.search(gap) or comparison) and not _NEW_ARM.search(gap[content.end():]):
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
    candidates = list(_ACTION.finditer(clause))
    for index, candidate in enumerate(candidates):
        if candidate[0].lower().endswith(("ть", "чь", "ти")) and re.search(
            r"\b(?:удалось|получилось|смогли|раньше приходилось|пробовали|(?:помешало|помогло|мешало|мешали|позволило)(?:\s+(?:вам|нам|им))?(?:\s+(?:раньше|тогда|в прошлый раз))?)\s+$", clause[:candidate.start()], re.I,
        ):
            continue
        if candidate["light"] or candidate["acquire"] or candidate["setup"]:
            left = actions[-1].end() if actions else 0
            before = re.split(r"[,;]", clause[left:candidate.start()])[-1]
            right = candidates[index + 1].start() if index + 1 < len(candidates) else len(clause)
            after = clause[candidate.end():right].split(",", 1)[0]
            # Head objects like "statistics on leads" describe research.
            # Don't borrow an object from a neighbouring instruction.
            objects = (re.split(r"\b(?:и|а|но|and|but)\b", before, flags=re.I)[-1], after)
            media = not candidate["acquire"] and any(_MEDIA_OBJECT.search(x) for x in objects)
            leads = not candidate["light"] and any(
                (obj := _CONVERSION.search(x)) and not _RESEARCH.search(x[:obj.start()]) for x in objects
            )
            managed = re.match(r"(?:вед|вест|созда|откр)", candidate[0], re.I) and any(
                _MANAGED.search(x) for x in objects
            )
            referral = candidate["light"] and re.search(r"\bссылк\w*\s+(?:на|для)\s+", after, re.I) and (
                _CONVERSION.search(after)
            )
            if not (media or leads or managed or referral):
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
            how = _HOW_CLAUSE.search(actions[-1][0] + between)
            if re.search(r"\babout how to\s+$", between, re.I) or (
                how and candidate[0].lower().endswith(("ть", "чь", "ти"))
                and not re.search(r"[,;:—–]|\b(?:а|но|затем|далее)\b", how.string[how.end():], re.I)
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
        if (not prefix and _NEGATED.search(prefixes[-1]) and left[0].lower().endswith(("ть", "чь", "ти"))
                and right[0].lower().endswith(("ть", "чь", "ти")) and re.search(r"\b(?:и|или)\s*$", tail, re.I)):
            prefix = "не "  # coordinated infinitives under the same negative modal
        tails.append(tail)
        prefixes.append(prefix)
    tails.append(clause[actions[-1].end():])
    for action, prefix, tail in zip(actions, prefixes, tails, strict=True):
        if action[0].lower() == "расскажите" and re.match(r",?\s+как\b", tail, re.I):
            tail = action[0] + tail  # The verb is also the title introducer.
        prohibited = (
            action[0].lower().endswith(("ть", "чь", "ти")) and "," not in tail
            and not re.search(r"\bне\s+(?:запрещено|запрещается)\b", tail, re.I)
            and (_PROHIBITION.search(tail) or re.search(r"\bне (?:стоит|следует|нужно|надо)\s*$", tail, re.I))
        )
        if _NEGATED.search(prefix) or _NEGATED_AFTER.match(tail) or prohibited or _ATTRIBUTION.search(prefix):
            # "Don't post on X, but on Y" has an affirmative second arm.
            contrast = re.search(rf"\b(?:а|но|but)\s+(?={_LOCATION}\s+)", tail, re.I)
            if not contrast:
                continue
            prefix, tail = "", tail[contrast.end():]
        yield _Publication(
            _fronted_argument(prefix), tail, action[0].casefold(), bool(action["transfer"]),
            bool(action["outreach"] or action["acquire"]),
        )


# Nominal assignment and anaphora can be in separate blocks. Retain the
# assignment as a binding, never as a change to the owner's permissions.
_CAMPAIGN = rf"(?:сбора?|при[её]ма?|привлечени[ея]|набора?|поиска?)\s+{_CONVERSION.pattern}"
_SLOT = (
    rf"(?:канал (?:для )?(?:публикации|размещения|{_CAMPAIGN})|место публикации|площадка(?: для публикации)?|"
    r"publication channel|destination)"
)
_BINDING = re.compile(
    rf"^\s*(?:(?:ваш(?:а)?\s+)?{_SLOT}\s*[:—–-]\s*|"
    r"(?:для (?:публикации|размещения)|как (?:канал|площадку))\s+"
    r"(?:выберите|используйте|укажите)\s+)(.+)", re.I,
)
_REVERSE_BINDING = re.compile(rf"^\s*({_NAME.pattern})\s*[:—–-]\s*{_SLOT}\b", re.I)
_REFERENCE = re.compile(r"\b(?:там|туда|на н[её]м|на ней|there)\b", re.I)
_CHOICE = re.compile(
    rf"^\s*для\s+{_CAMPAIGN}\s+(?:[—–:-]|выберите|укажите)\s+(?:{_LOCATION}\s+)?({_NAME.pattern})\s*$", re.I,
)
_RECOMMENDED = re.compile(
    rf"^\s*(?:рекоменду(?:ю|ем)|совету(?:ю|ем)|выберите)\s+({_NAME.pattern})\s+для\s+{_CAMPAIGN}\s*$", re.I,
)
_COPY = re.compile(
    rf"^\s*(?:а\s+)?(?:{_LOCATION}\s+)?({_NAME.pattern})\s*[—–:-]\s*"
    rf"(?:{_CAMPAIGN}|копи[юя]|дубль|репост|анонс|пост|copy)\b", re.I,
)


_ASSIGNMENT = re.compile(
    rf"^\s*(?:{_MEDIA}|{_CAMPAIGN}|копи[юя]|дубль|репост)(?:\s+\w+){{0,3}}\s*[—–:-]\s+{_LOCATION}\s+({_NAME.pattern})\b", re.I,
)


def channel_names(text):
    return {match.lastgroup for match in _NAME.finditer(text)}


def _recommendations(text):
    """Independently recover affirmative destinations, including split advice."""
    def copy(match):
        if _ATTRIBUTION.search(text[:match.start()]):
            return " "
        label = match[0][1:-1].strip()
        if _ACTION.search(label) or _NAME.fullmatch(label) or (
            _NAME.search(label) and re.fullmatch(_CONTAINER, _NAME.sub("", label).strip(), re.I)
        ):
            return match[0][1:-1]
        return " "

    binding = set()
    for clause in re.split(r"[.!?;]", _QUOTED_COPY.sub(copy, text)):
        for line in clause.splitlines():
            if assignment := _BINDING.match(line) or _REVERSE_BINDING.match(line):
                binding = channel_names(assignment[1])
        assignment = _COPY.match(clause) or _ASSIGNMENT.match(clause) or _CHOICE.match(clause) or _RECOMMENDED.match(clause)
        if assignment:
            yield (frozenset(channel_names(assignment[1])), frozenset(), "publish"), set()
        for action in _publications(clause):
            roles = action.roles()
            targets = {name for name, role in roles if role == "target"}
            arguments = action.prefix + " " + action.tail
            if binding and _REFERENCE.search(arguments):
                targets.update(binding)
            if targets:
                sources = frozenset(name for name, role in roles if role == "source")
                yield (frozenset(targets), sources, action.kind(sources)), channel_names(arguments)


def publication_targets(text):
    for (targets, _, _), _ in _recommendations(text):
        yield from targets


def outside_channels(text, scope):
    """Check affirmative destinations against the owner's closed list."""
    allowed = _allowed_channels(scope)
    return any(target not in allowed for target in publication_targets(text))


def _consistent(observed, claims):
    """Match one claim to each recommendation, independent of wire order."""
    if len(observed) != len(claims):
        return False
    # A name only in a quote, comparison or negative may be mentioned at
    # block level. A name from another action cannot supply a missing topic.
    local_names = set().union(*(names for _, names in observed))
    options = []
    for (targets, sources, kind), names in observed:
        kinds = {"copy", "move"} if kind == "transfer" else (
            {"publish", "promote"} if kind == "publish" else {kind}
        )
        options.append([
            i for i, item in enumerate(claims)
            if item.action in kinds and set(item.target_channels) == targets
            and set(item.source_channels) == sources
            and set(item.mentioned_channels) & local_names <= names
        ])

    # At most 24 claims. Reassign an ambiguous transfer when another
    # action needs its exact declaration. Never consume a claim twice.
    owner = {}

    def match(index, seen):
        for i in options[index]:
            if i not in seen:
                seen.add(i)
                if i not in owner or match(owner[i], seen):
                    owner[i] = index
                    return True
        return False

    return all(match(index, set()) for index in range(len(options)))


def valid_publications(prose, actions, scope):
    """Treat structured targets and independently reconstructed text as two vetoes."""
    allowed = _allowed_channels(scope)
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
        if targets & sources or mentions & (targets | sources):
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
        observed = list(_recommendations(text))
        if not _consistent(observed, items):
            return False
        verified.update(key for key, _ in observed)

    # A split imperative may be invisible in both individual blocks. Require
    # every recovered destination to have an authorized declaration as well.
    combined = "\n".join(text or "." for text in prose)
    return Counter(key for key, _ in _recommendations(combined)) <= verified
