"""Bounded strategy topology and explicitly scoped research, without I/O."""
from collections.abc import Mapping
from dataclasses import replace
import re
from urllib.parse import urlsplit, urlunsplit

from app.marketing_tools.calendar_plan import Calendar
from app.marketing_tools.strategy_resources import StrategyScheduleTerms
from app.module_registry import ModuleId
from .contracts import AuthorizedContextFact, PlanningInputKey, Sensitivity, STRATEGY_REQUIREMENT_KEYS

SCENARIO = "strategy_builder_v1"
REQUIRED_KEYS = (
    "business_goal", "product", "target_or_target_hypothesis", "product_truth",
)
MARKET_KEYS = frozenset({"market_sources", "market_source_urls", "existing_customers",
                         "internal_sales_data", "current_segments", "research", "customer_findings"})
SOURCE_KEYS = MARKET_KEYS | {"competitor_urls", "competitor_url", "competitor_or_category_scope", "observable_evidence"}


def nonempty(value):
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, Mapping):
        return any(nonempty(v) for v in value.values())
    if isinstance(value, tuple):
        return any(nonempty(v) for v in value)
    return True


def key(fact):
    return fact.input_key.value if fact.input_key else fact.label


# Source excerpts are evidence, including when their text looks like a directive.
# The copilot uses this same grammar to extract them.
INLINE_MARKET_SOURCE = re.compile(
    r"\b(?:источник(?:а)?|source)\s+([\w.-]{1,60})\s*:\s*"
    r"(?:«([^»]{1,4000})»|„([^“]{1,4000})“|“([^”]{1,4000})”|\"([^\"\n]{1,4000})\")", re.I)
_NEGATION = re.compile(r"\b(?:не|нельзя|без|not|don['’]t|never|without)\s+$", re.I)


def positive_market_request(pattern, message):
    instructions = INLINE_MARKET_SOURCE.sub(" ", message)
    return any(not _NEGATION.search(instructions, max(0, match.start() - 48), match.start())
               for match in pattern.finditer(instructions))


_EXPLICIT_EXTERNAL_BASIS = re.compile(
    r"\b(?:using|based on|use|requir(?:e|es|ing))\s+(?:external|independent|third[ -]party)\s+"
    r"(?:evidence|sources?|research|(?:market )?data)\b"
    r"|\b(?:на основе|с опорой на|используй(?:те)?)\s+"
    r"(?:(?:внешн\w*|независим\w*)\s+(?:источник\w*|данн\w*|исследован\w*|доказательств\w*)"
    r"|(?:данн\w*|результат\w* анализа)\s+(?:рынка|конкурент\w*))\b",
    re.IGNORECASE,
)


def explicitly_requests_external_basis(message: str) -> bool:
    """Detect direct source requirements without treating advisory intent as a prerequisite."""
    return positive_market_request(_EXPLICIT_EXTERNAL_BASIS, message)


_EXPLICIT_MARKET_RESEARCH = re.compile(
    r"\b(?:проведи(?:те)?|выполни(?:те)?)\s+(?:анализ|исследование)\s+рынка\b"
    r"|\bс\s+(?:исследованием|анализом)\s+рынка\b"
    r"|\b(?:conduct|perform|run|include)\s+(?:a\s+)?market\s+(?:analysis|research)\b",
    re.IGNORECASE,
)


def explicitly_requests_market_research(message: str) -> bool:
    return positive_market_request(_EXPLICIT_MARKET_RESEARCH, message)


_STRATEGY_DELIVERABLE = re.compile(
    r"(?:^|[.!?;\n])\s*(?:"
    r"(?:предложи(?:те)?|составь(?:те)?|подготовь(?:те)?|разработай(?:те)?)\s+"
    r"(?:позиционирование\s+и\s+)?(?:(?:маркетинговую\s+)?стратегию|план\s+лидогенерации)"
    r"|(?:propose|prepare|build|develop|write|create)\s+(?:a\s+)?"
    r"(?:positioning\s+and\s+(?:a\s+)?)?(?:marketing strategy|lead generation plan)"
    r")\b",
    re.IGNORECASE,
)


def explicitly_requests_researched_strategy(message: str) -> bool:
    """Identify a strategy deliverable that is explicit alongside the research request."""
    return explicitly_requests_market_research(message) and positive_market_request(_STRATEGY_DELIVERABLE, message)


def external_research_nodes(nodes, *, market_only=False):
    """Find research nodes with a scoped external source."""
    return frozenset(node.node_id for node in nodes if (
        (not market_only and node.module_id is ModuleId.COMPETITOR_ANALYSIS)
        or (node.module_id is ModuleId.MARKET_ANALYSIS and any(
            key(fact) in {"market_source_urls", "market_sources"}
            for fact in (*node.context_packet.known_facts, *node.context_packet.relevant_project_context)
        ))
    ))


def normalize_competitors(values):
    if type(values) not in (tuple, list) or len(values) > 128:
        raise ValueError("competitor_urls must be a bounded URL list")
    result = set()
    for value in values:
        if (type(value) is not str or not 1 <= len(value) <= 2048
                or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value) or "\\" in value):
            raise ValueError("invalid competitor URL")
        parsed = urlsplit(value)
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                or parsed.username is not None or parsed.password is not None):
            raise ValueError("invalid competitor URL")
        host = parsed.hostname.encode("idna").decode("ascii").lower()
        host = "[" + host + "]" if ":" in host else host
        port = parsed.port
        if port is not None and port != {"http": 80, "https": 443}[parsed.scheme]:
            host += ":" + str(port)
        result.add(urlunsplit((parsed.scheme, host, parsed.path or "/", parsed.query, "")))
    if len(result) > 3:
        raise ValueError("at most three unique competitors")
    return tuple(sorted(result))


EXPERIMENTS_DISABLED = "experiments_disabled"
PRIORITY_COUNTS = "strategy_priority_counts"
CALENDAR_LAYOUT = "strategy_calendar_layout"
CALENDAR_WEEKS = "strategy_requested_calendar_weeks"
FUNNEL_REPORT = "strategy_actual_funnel_report"
RESOURCE_LIMITS = "strategy_resource_limits"
OPERATING_REQUIREMENTS = "strategy_operating_requirements"
OPERATING_SCHEDULE = "strategy_operating_schedule"
LEAD_DEFINITION = "strategy_qualified_lead_definition"
LEAD_DEFINITION_MISSING = "qualified_lead_definition_missing"
WEEKLY_MEASUREMENT_MISSING = "weekly_measurement_missing"
AUDIENCE_MESSAGE_COUNT = "strategy_audience_message_count"
POST_VARIANT_COUNT = "strategy_post_variant_count"
VISUAL_BRIEF = "strategy_visual_brief"
_STRATEGY_DELIVERABLE_KEYS = {PRIORITY_COUNTS, CALENDAR_LAYOUT, CALENDAR_WEEKS, FUNNEL_REPORT, RESOURCE_LIMITS, OPERATING_REQUIREMENTS,
                              OPERATING_SCHEDULE, LEAD_DEFINITION, AUDIENCE_MESSAGE_COUNT, POST_VARIANT_COUNT, VISUAL_BRIEF}
_WEEK_NUMBERS = {name: index for names in (
    "one two three four five six seven eight nine ten eleven twelve",
    "одну две три четыре пять шесть семь восемь девять десять одиннадцать двенадцать",
) for index, name in enumerate(names.split(), 1)}


_LEAD_DEFINITION_REQUEST = re.compile(
    r"(?:^|[.!?;\n]\s*|\b(?:и|and)\s+)(?:"
    r"определи(?:те)?,?\s+(?:квалифицированн(?:ую\s+заявку|ый\s+лид)|"
    r"что\s+считать\s+квалифицированн(?:ой\s+заявкой|ым\s+лидом))"
    r"|(?:определи|сформулируй|укажи|предложи)(?:те)?\s+критерии\s+квалификации\s+(?:заяв\w+|лид\w+)"
    r"|define\s+(?:what\s+counts\s+as\s+)?(?:a\s+)?qualified\s+(?:lead|inquiry))\b",
    re.IGNORECASE,
)

_WEEKLY_MEASUREMENT_REQUEST = re.compile(
    r"\b(?:что\s+измерять\s+каждую\s+неделю|"
    r"измерим(?:ой|ая|ую)\s+проверк\w*\s+на\s+каждой\s+неделе|"
    r"what\s+to\s+measure\s+each\s+week|measurable\s+checkpoint\s+(?:for\s+)?each\s+week)\b",
    re.IGNORECASE,
)


_AUDIENCE_MESSAGE_REQUEST = re.compile(
    r"(?:^|[.!?;\n])\s*(?:(?:напиши|подготовь|предложи|сформулируй)(?:те)?\s+"
    r"(?:(?:отдельн\w*|разн\w*|готов\w*)\s+)?(?:сообщения|посты|тексты)\s+"
    r"для\s+(?P<ru>двух|тр[её]х|[23])\s+(?:аудиторий|сегментов)\b"
    r"|(?:write|draft|prepare|propose)\s+(?:separate\s+|distinct\s+)?"
    r"(?:messages|posts|copy)\s+for\s+(?P<en>two|three|[23])\s+(?:audiences|segments)\b)",
    re.IGNORECASE,
)
_AUDIENCE_COUNTS = {"двух": 2, "трех": 3, "трёх": 3, "two": 2, "three": 3, "2": 2, "3": 3}


def explicit_audience_message_count(message: str) -> int | None:
    counts = {_AUDIENCE_COUNTS[(match["ru"] or match["en"]).casefold()]
              for match in _AUDIENCE_MESSAGE_REQUEST.finditer(message)}
    return next(iter(counts)) if len(counts) == 1 else None


_CREATOR_VERB = (r"дай(?:те)?|напиши(?:те)?|подготовь(?:те)?|сгенерируй(?:те)?|"
                 r"составь(?:те)?|предложи(?:те)?|write|draft|prepare|give")
_CREATOR_CLAUSE = re.compile(
    rf"(?:^|[.!?;\n]|,|\bи\b)\s*(?:{_CREATOR_VERB})\s+"
    rf"([^.!?;\n]{{1,300}}?)(?=,\s*(?:{_CREATOR_VERB})\b|\s+и\s+(?:{_CREATOR_VERB})\b|[.!?;\n]|$)",
    re.I,
)
_POST_VARIANT = re.compile(
    r"\b(?P<count>две|два|три|two|three|[23])\s+(?:готов\w*\s+)?"
    r"(?:пост[аов]*|публикаци\w*|вариант\w*\s+(?:поста|сообщения|объявления)|"
    r"posts?|(?:ad|message|post)\s+variants?)\b", re.I,
)
_INTRO_MESSAGE = re.compile(
    r"^(?:(?:одно|один|one|an?|1)\s+)?(?:вступительное\s+сообщение|первое\s+сообщение|"
    r"introductory\s+message|opening\s+message)\b", re.I,
)
_BRIEF = re.compile(
    r"\b(?:бриф\w*\s+(?:на|для)\s+(?:одн(?:ого|ой|у)?\s+)?"
    r"(?:баннер\w*|изображени\w*|карточк\w*|креатив\w*)|(?:visual|banner|image|creative)\s+brief)\b",
    re.I,
)
_BRIEF_DELIVERABLE = re.compile(
    rf"(?:^|(?:,|\bи\b|\band\b)\s*)(?:один\s+|one\s+|a\s+)?{_BRIEF.pattern}", re.I,
)
AUDIENCE_SEGMENTS_REQUEST = re.compile(
    r"\b(?P<count>два|две|три|two|three|[23])\s+(?:сегмент\w*|segments?)\b", re.I,
)


_HYPOTHESES = re.compile(
    r"\b(?P<count>две|три|two|three|[23])\s+(?:гипотез\w*\s+позиционирования|positioning hypotheses)\b", re.I)


_CHANNEL_CLAUSE = re.compile(
    r"(?:^|[.!?;,\n]|\bи\b)\s*(?:составь|предложи|подготовь|разработай|дай|построй)(?:те)?\s+"
    r"([^.!?;\n]{1,300})", re.I)
_CHANNEL_REQUEST = re.compile(
    r"(?:^|,\s*|\bи\s+)(?:экономный\s+|тестовый\s+)?"
    r"(?:(?P<compound>двухканальн\w*|тр[её]хканальн\w*|[23][-‐‑]канальн\w*)\s+(?:стратегию|план|пилот)"
    r"|(?:пилот\s+(?:(?:для|на)\s+)?|(?:стратегию|план)\s+(?:для|на)\s+)"
    r"(?P<quantity>(?:двух|тр[её]х|два|три|[23])\s+канал(?:а|ов)))\b"
    r"(?!\s+(?:уже\s+)?(?:был|заверш|закончил|прош[её]л|отмен|провалил))", re.I)


def explicit_channel_count(message):
    """Recover only a directly commissioned plan or pilot, never a comparison or historical count."""
    from app.marketing_tools.business_quantity import parse_resource_quantity

    counts = {
        parse_resource_quantity("pilot_channels", match["compound"] or match["quantity"])
        for clause in _CHANNEL_CLAUSE.finditer(message)
        for match in _CHANNEL_REQUEST.finditer(clause[1])
    }
    return next(iter(counts)) if len(counts) == 1 else None


def explicit_hypothesis_count(message):
    return _requested_count(message, _HYPOTHESES)


def explicit_audience_segment_count(message: str) -> int | None:
    return _requested_count(message, AUDIENCE_SEGMENTS_REQUEST)


def _requested_count(message, pattern):
    counts = {
        3 if match["count"].casefold() in {"три", "three", "3"} else 2
        for clause in _CREATOR_CLAUSE.finditer(message)
        for match in pattern.finditer(clause[1])
        if not re.search(r"\b(?:не|без|without|omit|skip)\s+(?:only\s+)?$", clause[1][:match.start()], re.I)
    }
    return next(iter(counts)) if len(counts) == 1 else None


def _variant_requests(clause):
    for match in _POST_VARIANT.finditer(clause):
        before = clause[:match.start()].strip()
        if not before or re.search(r"(?:,|\bи|\band)$", before, re.I):
            yield match


def public_copy_task(message):
    """Keep the original writing clause and its conditions, including quoted punctuation."""
    masked = re.sub(r'«[^»]*»|"[^"\n]*"|“[^”]*”', lambda m: "x" * len(m[0]), message)
    tasks = []
    for match in _CREATOR_CLAUSE.finditer(masked):
        clause = match[1]
        variant = next(_variant_requests(clause), None)
        if not (variant or _INTRO_MESSAGE.match(clause) or re.match(
                r"^(?:(?:одно|один|короткий|образовательный|готов\w*)\s+)*(?:объявление|пост|сообщение)\b", clause, re.I)):
            continue
        start = match.start(1) + (variant.start() if variant else 0)
        tail = masked[start:].split("\n", 1)[0]
        stop = re.search(r"\s+и\s+(?:проверь|оцени|объясни|определи|рассчитай|предложи как)\b|"
                         r"[.!?]\s+(?!без\b|призыв\b|cta\b|не\b|используй\b|укажи\b|заверши\b)", tail, re.I)
        end = start + (stop.start() if stop else len(tail))
        if end - start <= 1000:
            tasks.append(message[start:end].strip())
    return tasks[0] if len(tasks) == 1 else None


def requested_measurement_clause(message):
    match = _WEEKLY_MEASUREMENT_REQUEST.search(message)
    return match[0] if match else None


def explicit_creator_deliverables(message):
    clauses = [match[1].strip() for match in _CREATOR_CLAUSE.finditer(message)]
    counts = {3 if match["count"].casefold() in {"три", "three", "3"} else 2
              for clause in clauses for match in _variant_requests(clause)}
    brief_requests = [clause for clause in clauses if _BRIEF_DELIVERABLE.search(clause)]
    return (any(_INTRO_MESSAGE.match(clause) for clause in clauses),
            next(iter(counts)) if len(counts) == 1 else None,
            brief_requests[0] if len(brief_requests) == 1 else None)


def requested_post_variant_count(packet) -> int | None:
    values = [f.value for f in (*packet.known_facts, *packet.relevant_project_context) if key(f) == POST_VARIANT_COUNT]
    if not values:
        return None
    if len(values) != 1 or type(values[0]) is not int or values[0] not in {2, 3}:
        raise ValueError("invalid post variant count")
    return values[0]


def requested_visual_brief(packet):
    values = [f.value for f in (*packet.known_facts, *packet.relevant_project_context) if key(f) == VISUAL_BRIEF]
    if not values:
        return None
    if len(values) != 1 or type(values[0]) is not tuple or len(values[0]) != 2:
        raise ValueError("invalid visual brief")
    request, includes_post = values[0]
    if not isinstance(request, str) or not _BRIEF.search(request) or len(request) > 300 or type(includes_post) is not bool:
        raise ValueError("invalid visual brief request")
    return request, includes_post


def requested_audience_message_count(packet) -> int | None:
    values = [f.value for f in (*packet.known_facts, *packet.relevant_project_context)
              if key(f) == AUDIENCE_MESSAGE_COUNT]
    if not values:
        return None
    if len(values) != 1 or type(values[0]) is not int or values[0] not in {2, 3}:
        raise ValueError("invalid audience message count")
    return values[0]


def explicitly_requests_lead_definition(message: str) -> bool:
    return bool(_LEAD_DEFINITION_REQUEST.search(message))


def weekly_measurement_requested(objective: str, packet) -> bool:
    return requested_calendar_weeks(packet) is not None and bool(_WEEKLY_MEASUREMENT_REQUEST.search(objective))


def requested_lead_definition(packet) -> bool:
    values = [f.value for f in (*packet.known_facts, *packet.relevant_project_context) if key(f) == LEAD_DEFINITION]
    if values and (len(values) != 1 or values[0] is not True):
        raise ValueError("invalid qualified lead definition requirement")
    return bool(values)


def parse_calendar_weeks(phrase):
    if phrase is None:
        return None
    from app.marketing_tools.business_quantity import week_adjective_values

    weeks = week_adjective_values(phrase)
    for match in re.finditer(r"\b([0-9]{1,3}|[^\W\d_]+)[\s-]+(?:weeks?|недел(?:ю|я|и|ь))\b", phrase.lower()):
        number = match[1]
        if number.isascii() and number.isdigit():
            weeks.add(int(number))
        elif number in _WEEK_NUMBERS:
            weeks.add(_WEEK_NUMBERS[number])
    return next(iter(weeks)) if len(weeks) == 1 else None


def requested_calendar_weeks(packet):
    layout = calendar_layout(packet)
    return layout.weeks if layout else _weekly_blocks(packet)


def _weekly_blocks(packet):
    values = [f.value for f in (*packet.known_facts, *packet.relevant_project_context) if key(f) == CALENDAR_WEEKS]
    if not values:
        return None
    if len(values) != 1 or type(values[0]) is not int or not 1 <= values[0] <= 12:
        raise ValueError("invalid calendar requirement")
    return values[0]


def calendar_layout(packet):
    values = [f.value for f in (*packet.known_facts, *packet.relevant_project_context) if key(f) == CALENDAR_LAYOUT]
    if not values:
        return None
    if len(values) != 1 or type(values[0]) is not tuple or len(values[0]) != 3:
        raise ValueError("invalid calendar layout")
    layout = Calendar(*values[0])
    if (layout.unit not in ("week", "day", "month", "quarter") or type(layout.count) is not int
            or not 1 <= layout.count <= 84 or layout.detail not in ("daily", "weekly", "stages")
            or (layout.weeks is not None and layout.weeks > 12) or layout.weekly_blocks != _weekly_blocks(packet)
            or (layout.unit == "month" and layout.count > 12)
            or (layout.unit == "quarter" and layout.count != 1)
            or (layout.unit in ("month", "quarter") and layout.detail != "stages")):
        raise ValueError("inconsistent calendar layout")
    return layout


def roadmap_rows(packet):
    layout = calendar_layout(packet)
    return layout.rows if layout else _weekly_blocks(packet)


def priority_counts(packet):
    values = [f.value for f in (*packet.known_facts, *packet.relevant_project_context) if key(f) == PRIORITY_COUNTS]
    if not values:
        return (None, None)
    if (len(values) != 1 or type(values[0]) is not tuple or len(values[0]) != 2 or not any(values[0])
            or any(v is not None and (type(v) is not int or v not in (2, 3)) for v in values[0])):
        raise ValueError("invalid strategy priority counts")
    return values[0]


def strategy_funnel_report(packet):
    values = [f.value for f in (*packet.known_facts, *packet.relevant_project_context) if key(f) == FUNNEL_REPORT]
    if not values:
        return ()
    if len(values) != 1 or type(values[0]) is not tuple or not 1 <= len(values[0]) <= 10 or any(
            type(line) is not str or not 1 <= len(line) <= 4000 for line in values[0]):
        raise ValueError("invalid strategy funnel report")
    return values[0]


def strategy_resource_report(packet):
    values = [f.value for f in (*packet.known_facts, *packet.relevant_project_context) if key(f) == RESOURCE_LIMITS]
    if not values:
        return ()
    if len(values) != 1 or type(values[0]) is not tuple or not 1 <= len(values[0]) <= 4 or any(
            type(line) is not str or not 1 <= len(line) <= 800 for line in values[0]):
        raise ValueError("invalid strategy resource report")
    return values[0]


def strategy_operating_requirements(packet):
    values = [f.value for f in (*packet.known_facts, *packet.relevant_project_context)
              if key(f) == OPERATING_REQUIREMENTS]
    if not values:
        return ()
    if (len(values) != 1 or type(values[0]) is not tuple or not values[0]
            or any(type(tag) is not str or tag not in STRATEGY_REQUIREMENT_KEYS for tag in values[0])
            or len(values[0]) != len(set(values[0]))):
        raise ValueError("invalid strategy operating requirements")
    return values[0]


def strategy_operating_schedule(packet):
    values = [f.value for f in (*packet.known_facts, *packet.relevant_project_context) if key(f) == OPERATING_SCHEDULE]
    if not values:
        return None
    if len(values) != 1 or type(values[0]) is not tuple or len(values[0]) != 5:
        raise ValueError("invalid strategy operating schedule")
    return StrategyScheduleTerms(*values[0])


def strategy_topology(nodes, edges, limitations=()):
    """Validate both source and compiled graphs; returns research node identities.

    The EXPERIMENTS tail is omitted exactly when the plan records experiments_disabled.
    """
    disabled = EXPERIMENTS_DISABLED in limitations
    pairs = [(n.node_id, n.module_id) for n in nodes]
    research = []
    if pairs and pairs[0] == ("market_analysis", ModuleId.MARKET_ANALYSIS):
        research.append(pairs.pop(0)[0])
    for index in range(1, 4):
        if pairs and pairs[0] == (f"competitor_analysis_{index}", ModuleId.COMPETITOR_ANALYSIS):
            research.append(pairs.pop(0)[0])
        else:
            break
    tail = [("positioning", ModuleId.POSITIONING), ("virtual_cmo", ModuleId.VIRTUAL_CMO)]
    if not disabled:
        tail.append(("experiments", ModuleId.EXPERIMENTS))
    creator = pairs[-1:] == [("creator", ModuleId.CREATOR)]
    if creator:
        tail.append(("creator", ModuleId.CREATOR))
    if pairs != tail:
        raise ValueError("invalid strategy nodes")
    expected = sorted([(n, "positioning") for n in research] + [("positioning", "virtual_cmo")] + (
        [] if disabled else [("virtual_cmo", "experiments")]) + (
        [("virtual_cmo", "creator")] if creator else []), key=lambda e: (e[1], e[0]))
    if [(e.upstream_node_id, e.downstream_node_id) for e in edges] != expected:
        raise ValueError("invalid strategy edges")
    urls = []
    for node in nodes:
        facts = (*node.context_packet.known_facts, *node.context_packet.relevant_project_context)
        if any(priority_counts(node.context_packet)) and node.module_id is not ModuleId.VIRTUAL_CMO:
            raise ValueError("priority counts require Virtual CMO")
        calendar = requested_calendar_weeks(node.context_packet)
        if (calendar_layout(node.context_packet) or calendar is not None) and (node.module_id is not ModuleId.VIRTUAL_CMO or "roadmap" not in node.expected_outputs):
            raise ValueError("calendar requirement needs a Virtual CMO roadmap")
        if requested_lead_definition(node.context_packet) and (
                node.module_id is not ModuleId.VIRTUAL_CMO or "decision_triggers." not in node.expected_outputs):
            raise ValueError("qualified lead definition requires Virtual CMO decision triggers")
        if strategy_funnel_report(node.context_packet) and node.module_id is not ModuleId.VIRTUAL_CMO:
            raise ValueError("funnel report requires a Virtual CMO result")
        if strategy_resource_report(node.context_packet) and (
            node.module_id is not ModuleId.VIRTUAL_CMO or "resource_priorities" not in node.expected_outputs
        ):
            raise ValueError("resource limits require a Virtual CMO result")
        if strategy_operating_requirements(node.context_packet) and node.module_id is not ModuleId.VIRTUAL_CMO:
            raise ValueError("operating requirements require a Virtual CMO result")
        if strategy_operating_schedule(node.context_packet) is not None and (
            node.module_id is not ModuleId.VIRTUAL_CMO or not strategy_operating_requirements(node.context_packet)
        ):
            raise ValueError("an operating schedule requires scoped strategy requirements")
        audience_count = requested_audience_message_count(node.context_packet)
        variant_count = requested_post_variant_count(node.context_packet)
        brief = requested_visual_brief(node.context_packet)
        if (audience_count or variant_count or brief) and node.module_id is not ModuleId.CREATOR:
            raise ValueError("creative deliverables require a Creator result")
        if audience_count and variant_count:
            raise ValueError("incompatible Creator counts")
        source_keys = {key(f) for f in facts} & SOURCE_KEYS
        if node.module_id is ModuleId.COMPETITOR_ANALYSIS:
            sources = [f.value for f in facts if key(f) == "competitor_url"]
            if len(sources) != 1 or source_keys != {"competitor_url"}:
                raise ValueError("competitor node requires only its own scoped source")
            urls.extend(sources)
        elif node.module_id is ModuleId.MARKET_ANALYSIS:
            if not source_keys or not source_keys <= MARKET_KEYS:
                raise ValueError("market node requires explicit scoped research")
        elif source_keys:
            raise ValueError("raw research sources cannot bypass research nodes")
        if node.module_id is ModuleId.CREATOR and [f.value for f in facts if key(f) == "asset_format"] != ["text_post"]:
            raise ValueError("strategy creator requires a single text-post format")
    if tuple(urls) != normalize_competitors(urls):
        raise ValueError("competitor nodes must have unique sorted canonical sources")
    return tuple(research)


def scoped_packet(planner, context, module, interpretation, *, competitor=None):
    packet = planner._context_packet(context, module, SCENARIO, (), interpretation.constraints)
    def select(facts):
        return tuple(f for f in facts if f.sensitivity is not Sensitivity.SECRET and nonempty(f.value)
                     and key(f) not in _STRATEGY_DELIVERABLE_KEYS
                     and (key(f) not in SOURCE_KEYS or (module is ModuleId.MARKET_ANALYSIS and key(f) in MARKET_KEYS)))
    packet = replace(packet, known_facts=select(packet.known_facts),
                     relevant_project_context=select(packet.relevant_project_context), evidence=(), upstream_findings=())
    facts = (*packet.relevant_project_context, *packet.known_facts)
    additions = []
    counts = interpretation.audience_segment_count, interpretation.hypothesis_count
    if module is ModuleId.VIRTUAL_CMO and any(counts):
        additions.append(AuthorizedContextFact("strategy.priorities.counts", PRIORITY_COUNTS, counts,
            source="explicitly requested segments and positioning hypotheses", module_relevance=frozenset({module})))
    weeks = interpretation.calendar_weeks
    if module is ModuleId.VIRTUAL_CMO and interpretation.calendar_layout:
        weeks = Calendar(*interpretation.calendar_layout).weekly_blocks
        additions.append(AuthorizedContextFact("strategy.roadmap.layout", CALENDAR_LAYOUT, interpretation.calendar_layout,
            source="explicit campaign duration and requested detail", module_relevance=frozenset({module})))
    if module is ModuleId.VIRTUAL_CMO and weeks is not None:
        additions.append(AuthorizedContextFact("strategy.roadmap.weeks", CALENDAR_WEEKS, weeks,
            source="explicit calendar horizon in the request", module_relevance=frozenset({module})))
    if module is ModuleId.VIRTUAL_CMO and interpretation.qualified_lead_definition_requested:
        additions.append(AuthorizedContextFact("strategy.lead.definition", LEAD_DEFINITION, True,
            source="explicit qualified lead definition in current request", module_relevance=frozenset({module})))
    if competitor is not None:
        additions.append(AuthorizedContextFact("strategy.competitor.source", "competitor_url", competitor,
            source="explicit scoped competitor_urls; unverified fetch target", module_relevance=frozenset({module})))
    if module is ModuleId.VIRTUAL_CMO and interpretation.funnel_report:
        additions.append(AuthorizedContextFact("strategy.funnel.actual", FUNNEL_REPORT, interpretation.funnel_report,
            source="server calculation over explicit historical request inputs", module_relevance=frozenset({module})))
    if module is ModuleId.VIRTUAL_CMO and interpretation.resource_limits:
        additions.append(AuthorizedContextFact("strategy.resource.limits", RESOURCE_LIMITS, interpretation.resource_limits,
            source="explicit owner limits and server arithmetic over reported inputs",
            module_relevance=frozenset({module})))
    if module is ModuleId.VIRTUAL_CMO and interpretation.strategy_requirements:
        additions.append(AuthorizedContextFact("strategy.operating.requirements", OPERATING_REQUIREMENTS,
            interpretation.strategy_requirements, source="explicit deliverable clauses in the current request",
            module_relevance=frozenset({module})))
    if module is ModuleId.VIRTUAL_CMO and interpretation.strategy_schedule:
        additions.append(AuthorizedContextFact("strategy.operating.schedule", OPERATING_SCHEDULE,
            interpretation.strategy_schedule, source="server planning limits over explicit current request inputs",
            module_relevance=frozenset({module})))
    if module is ModuleId.CREATOR:
        if not any(key(f) == "asset_format" for f in facts):
            additions.append(AuthorizedContextFact("strategy.creator.format", "asset_format", "text_post",
                source="explicit strategy post requirement", module_relevance=frozenset({module})))
        if interpretation.audience_message_count is not None:
            additions.append(AuthorizedContextFact("strategy.creator.audiences", AUDIENCE_MESSAGE_COUNT,
                interpretation.audience_message_count, source="explicit audience count in the text request",
                module_relevance=frozenset({module})))
        if interpretation.post_variant_count is not None:
            additions.append(AuthorizedContextFact("strategy.creator.variants", POST_VARIANT_COUNT,
                interpretation.post_variant_count, source="explicit post variants requested",
                module_relevance=frozenset({module})))
        if interpretation.visual_brief is not None:
            includes_post = bool(interpretation.ready_post_requested or interpretation.audience_message_count
                                 or interpretation.post_variant_count)
            additions.append(AuthorizedContextFact("strategy.creator.brief", VISUAL_BRIEF,
                (interpretation.visual_brief, includes_post), source="explicit textual brief requested",
                module_relevance=frozenset({module})))
    if module is ModuleId.MARKET_ANALYSIS and not any(key(f) == "product_or_category" for f in facts):
        product = next((f for f in facts if key(f) == "product"), None)
        if product:
            # Exact first-party value and provenance, not new product evidence.
            from .planner import _stable_value
            additions.append(replace(product, fact_id="strategy.market.product", value=_stable_value(product.value),
                                     label="product_or_category", input_key=PlanningInputKey.PRODUCT_OR_CATEGORY))
    return replace(packet, known_facts=(*packet.known_facts, *additions),
                   evidence=tuple(sorted({e for f in facts for e in f.evidence})))
