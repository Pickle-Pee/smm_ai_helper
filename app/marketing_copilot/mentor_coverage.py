"""Resolve explicit numeric lookups against complete owner reports."""
import re
from dataclasses import dataclass

from .mentor_grounding import MentorGroundingError
from .mentor_structured import (
    _MAX_SOURCES, FACTUAL_UPDATE, contains_quantity, display_statement, evidence_catalog, render_single_sentence, user_statement,
)

_METRICS = {
    "бюджет": r"\b(?:бюджет\w*|budget)\b",
    "минимальная партия": r"\b(?:минимальн\w* (?:парт\w*|объ[её]м\w*|заказ\w*)|(?:бер[её]т|принимает) заказы от|minimum order)\b",
    "цена": r"\b(?:цен[аыуеой]\w*|стоит|price)\b",
    "вместимость": r"\b(?:вместимост\w*|вмещает|помещается|capacity)\b",
    "период": r"\b(?:период\w*|продолжительност\w*|длительност\w*|duration)\b",
    "стоимость заявки": r"\b(?:стоимост\w* заяв\w*|cost per lead)\b",
    "стоимость продажи": r"\b(?:стоимост\w* продаж\w*|cost per sale)\b",
    "конверсия": r"\b(?:конверси\w*|conversion)\b",
    "количество": r"\b(?:количеств\w*|count)\b",
}
_LOOKUP = re.compile(
    r"^(?:пожалуйста[, ]+)?(?:как[оаиуе]\w*|сколько|на какой|за какой|"
    r"укажи\w*|назови\w*|сравни\w*|покажи\w*|what|how many|how much|compare|state)\b", re.I
)
_DECISION = re.compile(
    r"\b(?:не соглас\w*|возраж\w*|взамен|варианты|теперь нужен|выбрать|оставить|изменить|пересмотр\w*|скорректир\w*|посоветуй\w*|"
    r"рекоменду\w*|распределить|сократить|почему|объясни\w*|обоснуй\w*|что делать|"
    r"recommend\w*|choose|options?|explain|why|adjust)\b", re.I)


def requires_advice(question):
    return bool(_DECISION.search(question) or re.search(
        r"\b(?:сравни\w*|поменять|новой аудиторией|измени\w*|переделай\w*|обнови\w*|замени\w*|продолжи\w*|revise|update)\b", question, re.I))


_COMPARE = re.compile(r"^(?:сравни\w*|compare)\b", re.I)
_HYPOTHETICAL = re.compile(
    r"\b(?:допустим|предположим|гипотетически|если бы|suppose|hypothetically|what if|could be)\b", re.I
)
_INSTRUCTIONS = re.compile(
    r"(?:[.!?]\s+|,\s*)(?:ответь\w*|формат|выведи\w*|дай\w* (?:один|одно)|answer|format)\b", re.I
)
_UPDATE = re.compile(r"\.\s+(?:обнови\w*|пересмотри\w*|update|revise)\b", re.I)
_REPORT = re.compile(r"\b(?:сообща\w*|предлага\w*|принима\w*|бер[её]\w*|ука[зж]\w*|reported|offers?|accepts?)\b", re.I)
_REPORTED_CONTRAST = re.compile(
    r"[,;]\s+(?:а|тогда как|while|whereas)\s+[^.!?]+\b"
    r"(?:извест\w* только|неизвест\w*|нет (?:сведени\w*|данных)|only known|unknown)\b", re.I
)
_CLAUSES = re.compile(r";|\s+/\s+|(?<=[.!?])\s+")
_MISSING = re.compile(r"\b(?:неизвест\w*|не (?:указа|сообщ|подтверж)\w*|нет данных|unknown|not (?:stated|provided|known))\b", re.I)
_PREVIOUS = re.compile(r"\b(?:предыдущ\w* сообщени\w*|prior message)\b", re.I)
_ADVICE_AFTER_REPORT = re.compile(r"(?<=[.!])\s+(?=(?:что|как|какие|which|what|how)\b)", re.I)
_ADVICE_END = re.compile(r"\?(?:\s*$|\s+(?:ответь\w*|выведи\w*|answer|format)\b)", re.I)
_OTHER_SOURCE = re.compile(
    r"\b(?:профил\w*|документ\w*|отч[её]т\w*|profile|documents?|reports?)\b"
    r"|(?:\b(?:и|или|and|or)\s+|,\s*)(?:как[оаиуе]\w*|сколько|укажи\w*|назови\w*|what|how (?:many|much))\b",
    re.I,
)
_SCENARIO_INPUT = re.compile(r"\b(?:представь\w*|например|допустим|предполож\w*|imagine|suppose|for example)\b", re.I)
_SAVED = re.compile(r"\b(?:сохран[её]н\w* стратеги\w*|saved strategy)\b", re.I)
_IGNORED = re.compile(
    r"\b(?:как[оаиуе]\w*|сколько|укажи\w*|назови\w*|сравни\w*|покажи\w*|извест\w*|"
    r"сохран[её]н\w*|предыдущ\w*|сообщени\w*|стратеги\w*|профил\w*|указа\w*|"
    r"конкрет\w*|подтвержд\w*|коротко|кратко|бизнес|контекст\w*|"
    r"what|which|how|many|much|compare|state|was|were|known|from|prior|message)\b", re.I
)
_FORMAT_LIMIT = "Полное свидетельство с условиями не помещается в запрошенный формат."
_AMBIGUOUS = "Уточните, какой источник или период использовать."


def _terms(text):
    return {word[:4] for word in re.findall(r"[^\W\d_]{3,}", _IGNORED.sub("", text.casefold()))}


def _contains_report(text):
    return "?" not in text and not _LOOKUP.match(text) and not _HYPOTHETICAL.search(text)


# Only compare whole, single-resource owner statements. No arithmetic,
# changes to historical reports, or inference across periods or currencies.
_REVISION = re.compile(r"^(?:исправляю|поправка|исправление|уточняю|теперь|сейчас|"
                       r"сокращаем|уменьшаем|меняем)\b[ ,:—-]*", re.I)
_ADS_OFF = re.compile(r"(?:отказываемся от платной рекламы|без платной рекламы|"
                      r"платную рекламу (?:больше )?не используем|отменяем платную рекламу)[.!]?", re.I)
_RESOURCE = re.compile(
    r"(?:экономика:\s*)?(?P<field>(?:(?:рекламный|общий) )?бюджет(?: (?:на )?реклам[уы])?|"
    r"(?:длительность|срок) стратегии|стратегия|план|доступно|нагрузка|цена(?: [а-яё]+)?)"
    r"\s*[:—-]?\s*(?:на |до |теперь )?\d[\d \u00a0\u202f]*"
    r"(?P<unit>₽|рублей|руб\.?|недел[иьяю]|час(?:а|ов)? в неделю)"
    r"(?: (?:в|за|на) (?P<period>день|неделю|месяц|квартал|год))?[.!]?", re.I,
)
_NONFACT = re.compile(r'[«»“”"]|\b(?:у конкурент(?:а|ов)|их бюджет|например|пример|цитата|представим|вообразим|гипотеза|если|for example|imagine)\b', re.I)


def _resource(text):
    if _ADS_OFF.fullmatch(text):
        return "ads", True
    match = _RESOURCE.fullmatch(_REVISION.sub("", text))
    if not match:
        return None, False
    field = match["field"].casefold()
    unit = match["unit"].casefold()
    if unit.startswith("недел") and field in {"стратегия", "план", "длительность стратегии", "срок стратегии"}:
        return "duration", bool(_REVISION.match(text))
    if unit.startswith("час") and field in {"доступно", "нагрузка"}:
        return "workload", bool(_REVISION.match(text))
    if unit.startswith(("₽", "руб")):
        if "бюджет" in field:
            kind = "ads" if "реклам" in field else "total" if "общий" in field else "budget"
            return (kind, (match["period"] or "").casefold()), bool(_REVISION.match(text))
        if field.startswith("цена"):
            return field, bool(_REVISION.match(text))
    return None, False


def _current_sources(packet, catalog):
    # Work on the authorized view. The complete history remains available
    # to explicit saved-strategy lookups and is never rewritten.
    superseded = set()
    active = set()
    for raw in [packet["current_question"], *(t["user"] for t in reversed(packet["dialogue"]))]:
        text = display_statement(user_statement(raw))
        field, revision = _resource(text)
        if field and field not in superseded and not (isinstance(field, tuple) and field[0] in superseded):
            active.add(text)
            if revision:
                superseded.add(field)
                if field == "ads":  # An explicit cancellation spans all ad periods.
                    superseded.add(("budget", ""))
                elif isinstance(field, tuple) and field[0] == "ads":
                    superseded.add(("budget", field[1]))
    result = {}
    for key, entry in catalog.items():
        prior = entry.source == "Из вашего предыдущего запроса"
        if prior and (_NONFACT.search(entry.text) or _HYPOTHETICAL.search(entry.text)):
            continue
        if prior or entry.source == "Вводные сохранённой стратегии":
            field, _ = _resource(entry.text)
            hidden = field in superseded or (isinstance(field, tuple) and field[0] in superseded)
            if hidden and not (prior and entry.text in active):
                continue
        result[key] = entry
    return result


def _matching_sources(catalog, metric, scope, source, *, quantity_check):
    matches = {}
    pattern = _METRICS.get(metric)
    lexical_quantity = metric in {"количество", None}
    for key, evidence in catalog.items():
        if source and evidence.source != source:
            continue
        # A hypothetical question can be quoted but cannot fulfill a fact slot.
        statement = evidence.text
        if evidence.source.startswith("Из вашего") and (not _contains_report(statement) or _NONFACT.search(statement)):
            continue
        for clause in _CLAUSES.split(statement):
            if not contains_quantity(clause, quantity_check) or _MISSING.search(clause):
                continue
            if not lexical_quantity and not re.search(pattern, clause, re.I):
                continue
            if (scope and not scope <= _terms(clause)) or (lexical_quantity and not scope):
                continue
            matches[key] = clause
            break
    return matches


@dataclass(frozen=True)
class EvidenceCoverage:
    required: tuple[str, ...] = ()
    notices: tuple[str, ...] = ()
    factual_lookup: bool = True

    def render(self, catalog, shape, *, prose=()):
        quotes = [catalog[key].render() for key in self.required]
        parts = [*prose, *quotes, *self.notices]
        if not parts:
            raise MentorGroundingError("structured_required_evidence_missing")
        if shape is None or shape.accepts("\n".join(parts)):
            return parts
        if shape.table_only:
            rows = ["| Источник | Свидетельство |", "| --- | --- |"]
            rows.extend(f"| Вывод | {line.replace('|', '｜').replace(chr(10), ' ')} |" for line in prose)
            for key in self.required:
                evidence = catalog[key]
                quote = evidence.text.replace("|", "｜")
                rows.append(f"| {evidence.source} | «{quote}» |")
            rows.extend(f"| Уточнение | {notice} |" for notice in self.notices)
            if shape.accepts("\n".join(rows)):
                return ["\n".join(rows)]
        if shape.items or shape.list_only:
            bullets = [f"- {part}" for part in [*quotes, *self.notices]]
            if shape.one_action and not shape.list_only:
                bullets = [*prose, *bullets]
            elif prose:
                bullets = [*(f"- {part.removeprefix('- ')}" for part in prose), *bullets]
            if shape.accepts("\n".join(bullets)):
                return ["\n".join(bullets)]
        inline = render_single_sentence(parts, shape)
        if inline is not None:
            return [inline]
        return [*parts, _FORMAT_LIMIT]


def _resolve(question, catalog, shape, *, quantity_check):
    body = _INSTRUCTIONS.split(question, maxsplit=1)[0].strip()
    update = _UPDATE.search(body)
    report = body[:update.start()] if update else body
    factual_update = bool(update and FACTUAL_UPDATE.fullmatch(body[update.start() + 1:].strip()))
    comparison = bool(update and re.search(r"сравнение|comparison", body[update.end():], re.I))
    if _contains_report(report) and (update or (
        body != question and shape is not None and _REPORT.search(report)
    )):
        for key, entry in catalog.items():
            if entry.source == "Из вашего запроса" and _contains_report(entry.text):
                if comparison and (shape is None or shape.table_only or shape.list_only):
                    # Include whole owner records with the same comparison criterion.
                    minimum = _METRICS["минимальная партия"]
                    owner = tuple(k for k, item in catalog.items()
                                  if item.source == "Вводные сохранённой стратегии"
                                  and re.search(minimum, report, re.I)
                                  and re.search(minimum + r"|заказы от \d+", item.text, re.I))
                    if owner or re.search(r"неизвестн|известен только|данных нет|нет данных|unknown", body, re.I):
                        return EvidenceCoverage((key, *owner), factual_lookup=False)
                return EvidenceCoverage((key,), factual_lookup=(factual_update or (
                    update is None and bool(_REPORTED_CONTRAST.search(report))
                )))
    # A formula question asks for the method. Looking up an observed rate
    # instead can return a misleading missing-evidence notice without advice.
    if re.match(r"^(?:как[ао]\w*|покажи\w*|укажи\w*)\s+формул[ауы]\s+(?:для\s+)?(?:расч[её]та\s+)?конверси\w*\b"
                r"|^what (?:is )?(?:the )?(?:conversion (?:rate )?formula|formula for (?:the )?conversion)\b",
                body, re.I):
        return None
    if not _LOOKUP.match(body) or _HYPOTHETICAL.search(body) or _DECISION.search(body):
        return None

    segments = re.split(r"\s+(?:и|and|versus|против)\s+", body)
    targets = segments if _COMPARE.match(body) or all(
        any(re.search(pattern, part, re.I) for pattern in _METRICS.values()) for part in segments
    ) else [body]
    required = {}
    notices = []
    for target in targets:
        if contains_quantity(target, quantity_check):
            return None
        metrics = [name for name, pattern in _METRICS.items() if re.search(pattern, target, re.I)]
        if not metrics and not re.match(r"^(?:сколько|how (?:many|much))\b", target, re.I):
            if len(targets) > 1:
                return None
            continue
        remainder = target
        source = ("Из вашего предыдущего запроса" if _PREVIOUS.search(target)
                  else "Вводные сохранённой стратегии" if _SAVED.search(target) else None)
        for metric in metrics:
            remainder = re.sub(_METRICS[metric], "", remainder, flags=re.I)
        scope = _terms(remainder)
        for metric in metrics or [None]:
            matches = _matching_sources(catalog, metric, scope, source, quantity_check=quantity_check)
            if not matches:
                label = _LOOKUP.sub("", target).strip(" .?!")
                if label:
                    notices.append(f"В доступных источниках не удалось подтвердить «{label}».")
            required.update(matches)
            if len(set(matches.values())) > 1:
                notices.append(_AMBIGUOUS)
    if required or notices:
        return EvidenceCoverage(tuple(required), tuple(dict.fromkeys(notices)),
                                factual_lookup=not (shape and shape.one_action))
    return None


def prepare_evidence(packet, shape, *, quantity_check):
    question = packet["current_question"]
    current_report = None
    parts = _ADVICE_AFTER_REPORT.split(question, maxsplit=1)
    if (len(parts) == 2 and (end := _ADVICE_END.search(parts[1])) and _contains_report(parts[0])
            and not _SCENARIO_INPUT.search(parts[0]) and contains_quantity(parts[0], quantity_check)):
        # Bind the complete owner update even without a format directive. Keep
        # separate quantities, source lookups and mixed requests in the full catalog.
        advice = parts[1][:end.start()]
        if (
            "?" not in advice and not contains_quantity(advice, quantity_check)
            and not (_SAVED.search(advice) or _PREVIOUS.search(advice))
            and not (_LOOKUP.match(advice) or _OTHER_SOURCE.search(advice))
        ):
            current_report = parts[0]
    complete = evidence_catalog(
        packet, quantity_check=quantity_check, bounded=False, current_report=current_report,
    )
    if not (_SAVED.search(question) or _PREVIOUS.search(question)):
        complete = _current_sources(packet, complete)
    coverage = _resolve(question, complete, shape, quantity_check=quantity_check)
    if coverage is None and current_report is not None:
        current_ids = tuple(key for key, entry in complete.items() if entry.source == "Из вашего запроса")
        if current_ids:
            coverage = EvidenceCoverage(current_ids, factual_lookup=False)
    if coverage is not None:
        if len(coverage.required) > _MAX_SOURCES:
            coverage = EvidenceCoverage(notices=(_AMBIGUOUS,))
        return {key: complete[key] for key in coverage.required}, coverage
    return dict(list(complete.items())[:_MAX_SOURCES]), None
