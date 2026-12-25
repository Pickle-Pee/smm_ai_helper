"""Closed prospective language permitted without factual source quotations.

Membership establishes only that wording asks a marketing research question or
proposes a test. It does not establish product properties, audience preferences,
competitor behavior, or the usefulness of a positioning strategy. Generation and
semantic acceptance must still assess relevance and distinctness separately.
"""

import re

from app.marketing_tools.numeric_quantity import has_numeric_quantity


STRATEGY_SOURCE_ROLES = {
    "product": "product_identity",
    "target_or_target_hypothesis": "audience",
    "product_truth": "product_truth",
    "existing_proof": "demonstration",
    "customer_job_or_need": "customer_need",
    "relevant_alternative": "current_alternative",
    "message": "business_message",
}


def citation_role_allowed(output_name, role):
    """Keep demonstrations RTB-only; other source authority is checked separately."""
    return role != "demonstration" or output_name == "RTB"


def strategy_evidence(evidence):
    """Use the same source-role mapping for generation and verification choices."""
    return {item.record.evidence_id: {"role": STRATEGY_SOURCE_ROLES[item.input_key], "text": item.value}
            for item in evidence if item.input_key in STRATEGY_SOURCE_ROLES and isinstance(item.value, str)}


def usp_proposal(sources, count):
    """Offer hypotheses by buying situation, tied to the complete owner inputs."""
    product = _single_source(sources, "product_identity")
    audience = _single_source(sources, "audience")
    truth = _single_source(sources, "product_truth")
    if not product or not audience or not truth or count not in (1, 2, 3):
        raise ValueError("Missing USP scope")

    def label(row, fallback):
        text = " ".join(row[1].split())
        return fallback if has_numeric_quantity(text) or len(text) > 180 else _quoted(text)

    subject = label(product, "Предложение из брифа")
    target = label(audience, "Аудитория из брифа")
    need = _single_source(sources, "customer_need")
    task = label(need, "") if need else ""
    motivation = f"решить задачу «{task.strip('«»')}»" if task else "сразу понимать, что входит в предложение"
    alternative = _single_source(sources, "current_alternative")
    comparison = label(alternative, "привычный способ") if alternative else "привычный способ"
    conditions = label(truth, "см. полный состав предложения и ограничения в разделе «Оффер»")
    angles = [
        (f"{subject} — выбор под конкретную задачу",
         f"{subject} для тех, кому важно {motivation}. Условия — {conditions}.",
         "выбирают впервые", "на старте важно понять, подходит ли предложение для конкретной задачи"),
        (f"{subject} — альтернатива привычному решению",
         f"Вместо варианта «{comparison.strip('«»')}» — {subject} с понятным составом предложения. {conditions}.",
         "сравнивают альтернативы", "можно сопоставить объём предложения с привычным способом"),
        (f"{subject} — выбор с учётом ограничений",
         f"Условия до принятия решения — {conditions}. С {subject} можно заранее оценить, подходит ли вам такой порядок.",
         "готовы принять решение", "оставшиеся сомнения могут касаться условий получения результата"),
    ]
    blocks = [f"Позиционирование: {position}\nУТП: {promise}\nСегмент: {target} — {segment}\nПочему: {reason}."
              for position, promise, segment, reason in angles[:count]]
    ids = [product[0], audience[0], truth[0]]
    if count > 1 and alternative:
        ids.append(alternative[0])
    if need:
        ids.append(need[0])
    return {"text": "\n\n".join(blocks), "required_source_ids": sorted(ids)}


def strategy_selection_catalog(evidence, *, usp_count=None):
    """Request-scoped opaque choices; only the server renders selected prose."""
    import hashlib
    import json

    sources = strategy_evidence(evidence)
    if not any(row["role"] == "product_identity" for row in sources.values()):
        return {}
    options = build_strategy_choices(sources, prefer_specific=True, bound_offer=True)
    if usp_count:
        options["USP_directions"] = (usp_proposal(sources, usp_count),)
    return {name: {"strategy_" + hashlib.sha256(json.dumps(choice, sort_keys=True, ensure_ascii=False).encode()).hexdigest(): choice
                   for choice in choices}
            for name, choices in options.items()}


POSITIONING_OUTPUT_PURPOSES: dict[str, str] = {
    "category": "Propose a meaningful product category. A clearly tentative category is valid when no alternative/category research was supplied.",
    "frame_of_reference": "Recommend concrete alternatives or a comparison frame. A hypothetical frame is valid without observed competitor or customer research.",
    "target": "Identify the intended audience using the supplied audience scope; do not add unsupported audience characteristics or product conditions.",
    "demand_context": "At WORKING depth, propose a clearly hypothetical situation in which the audience might consider the offer. Observed customer research is not required for an explicit HYPOTHESIS.",
    "JTBD_frame": "At WORKING depth, propose a clearly hypothetical task or desired change for the audience. An audience's hypothetical desired change is not a promise that the product delivers that outcome; observed customer research is not required.",
    "value_proposition": "Propose value grounded in authorized product terms. A feature-based value hypothesis is valid; its benefit must not become a guaranteed outcome.",
    "differentiation": "Propose a tentative distinction to test. Observed comparative superiority or competitor research is not required for an explicit hypothesis; never assert unsupported superiority.",
    "points_of_parity": "Propose expected category criteria as hypotheses to validate. Explicit hypothetical expectations are valid without observed category research.",
    "points_of_difference": "Propose specific distinctions in the offer or its communication as hypotheses. Do not invent competitor properties or imply the distinctions are already proven.",
    "RTB": (
        "Supply a concrete, relevant basis for the offer using the complete cited owner statement or an "
        "eligible demonstration. A specific deliverable, method, or included item can support what the offer "
        "contains at working depth. Preserve all conditions and the source’s authority. Do not treat owner "
        "descriptions as independent evidence of effectiveness or demonstrations as recurring properties."
    ),
    "positioning_statement": "Propose a coherent positioning combining the intended audience, product identity, category and grounded value angle; keep unvalidated value and comparative reasoning explicitly tentative.",
    "USP_directions": "Provide concrete, distinct messaging directions to test. Tentative directions need not establish observed uniqueness or competitor superiority.",
    "offer": "Preserve the complete authorized offer conditions, including fulfillment requirements and limits; do not invent commercial or operational terms.",
    "message_hierarchy": "Order actual product-specific messages and supporting conditions into a usable communication hierarchy; a list of generic section labels is insufficient.",
    "claim_risks": "Identify specific counterfactual checks and possible misreadings before publication. Warning against an unsupported feature or promise does not assert that it exists.",
    "validation_plan.": "Specify concrete questions or test targets for the proposed positioning and its uncertainties, without invented metrics, numeric thresholds or reported research findings.",
}


STRATEGY_OPTIONS: dict[str, tuple[str, ...]] = {
    "category": (
        "Проверить, как аудитория определяет категорию при выборе.",
        "Исследовать, какие названия категории понятны аудитории.",
        "Test which category descriptions make the choice easier to understand.",
    ),
    "frame_of_reference": (
        "Исследовать, с какими альтернативами аудитория сравнивает предложение.",
        "Проверить, какой контекст сравнения помогает объяснить предложение.",
        "Research which alternatives the audience considers when making a choice.",
    ),
    "target": (
        "Проверить интерес среди людей, которые уже решают задачу, на которую направлено предложение.",
        "Исследовать, кому важно понять следующий шаг перед выбором.",
        "Test which prospective audience groups express interest in the offer.",
    ),
    "demand_context": (
        "Проверить, в каких ситуациях возникает интерес к предложению.",
        "Исследовать, какие сомнения мешают аудитории сделать выбор.",
        "Проверить, какие ситуации заставляют аудиторию искать альтернативу текущему выбору.",
        "Research which situations prompt the audience to consider the offer.",
    ),
    "JTBD_frame": (
        "Исследовать, какую задачу аудитория хочет решить при выборе.",
        "Проверить, какой следующий шаг аудитория считает полезным.",
        "Test which task the audience wants to complete when choosing.",
    ),
    "value_proposition": (
        "Тестировать акцент на полноте условий предложения.",
        "Проверить, помогает ли ясность следующего шага объяснить ценность предложения.",
        "Гипотеза: аудитории может быть важна ясность следующего шага.",
        "Test whether clarity about the next step increases interest in the offer.",
    ),
    "differentiation": (
        "Проверить, какие критерии выбора аудитория считает значимыми при сравнении.",
        "Исследовать, какой акцент помогает различать альтернативы без обещания превосходства.",
        "Test which comparison criteria matter to the audience without claiming superiority.",
    ),
    "points_of_parity": (
        "Исследовать, какие базовые ожидания аудитория предъявляет к категории.",
        "Проверить, какую информацию аудитория ожидает увидеть перед сравнением.",
        "Research which basic expectations the audience has when comparing alternatives.",
    ),
    "points_of_difference": (
        "Тестировать разные акценты сообщения и сравнить интерес аудитории.",
        "Проверить, какие различия аудитория замечает в описаниях альтернатив.",
        "Test which messaging angles the audience distinguishes when comparing alternatives.",
    ),
    "RTB": (
        "Уточнить у владельца, какие подтверждения можно использовать в сообщении.",
        "Проверить, какие подтверждения аудитория считает достаточными перед выбором.",
        "Ask which substantiation the audience needs before considering the offer.",
    ),
    "positioning_statement": (
        "Тестировать позиционирование через ясность выбора и следующего шага.",
        "Проверить позиционирование через задачу, которую аудитория решает при выборе.",
        "Test a positioning angle centered on clarity of choice and the next step.",
    ),
    "USP_directions": (
        "Сравнить интерес к сообщениям о задаче, условиях и следующем шаге.",
        "Проверить разные направления сообщения до выбора основного акцента.",
        "Compare interest in messaging about the task, conditions, and the next step.",
    ),
    "offer": (
        "Проверить, какая информация об условиях нужна аудитории перед решением.",
        "Уточнить условия предложения у владельца перед подготовкой публичного сообщения.",
        "Ask which offer conditions the audience needs clarified before deciding.",
    ),
    "message_hierarchy": (
        "Тестировать порядок сообщения: интерес, условия, подтверждение и следующий шаг.",
        "Сравнить, с какого вопроса аудитории полезнее начинать сообщение.",
        "Test a message sequence covering interest, conditions, substantiation, and the next step.",
    ),
    "claim_risks": (
        "Уточнить у владельца, что именно входит в предложение.",
        "Проверить фактические основания каждого обещания перед публикацией.",
        "Review the factual basis of each proposed promise before publication.",
    ),
    "validation_plan.": (
        "Собрать вопросы аудитории и проверить понимание сообщения до публикации.",
        "Сравнить отклик на разные акценты и уточнить причины выбора.",
        "Ask the audience whether the stated conditions meet their needs.",
    ),
}

_SAFE_STATEMENTS = frozenset(text for options in STRATEGY_OPTIONS.values() for text in options)

# Closed candidate-feature questions do not say that a current product contains
# the candidate feature. Restrict the whole utterance, including its object; a
# factual subordinate clause cannot be appended after an otherwise safe prefix.
_PROSPECTIVE_QUESTION = re.compile(
    r"(?:"
    r"(?:Test|Ask|Check|Research|Validate)\s+(?:whether|if)\s+"
    r"(?:the\s+)?(?:audience|participants|learners|beginners|customers)\s+"
    r"(?:need|want|value|prefer|would\s+value|would\s+prefer)\s+"
    r"(?:an?\s+|the\s+)?"
    r"(?:online\s+format|homework|personal\s+feedback|written\s+feedback|teacher\s+support)"
    r"|(?:Проверить|Выяснить|Исследовать|Спросить)[,:]?\s+"
    r"(?:нуж(?:ен|на|но|ны)\s+ли|важ(?:ен|на|но|ны)\s+ли)\s+"
    r"(?:аудитории|участникам|ученикам|новичкам|клиентам)\s+"
    r"(?:онлайн[-\s]формат|домашние\s+задания|персональная\s+обратная\s+связь"
    r"|письменная\s+обратная\s+связь|помощь\s+преподавателя)"
    r")[.?!]?",
    re.IGNORECASE,
)


def safe_strategy_statement(text: str) -> bool:
    """Recognize closed prospective wording, trimming outer whitespace only.

    Arbitrary paraphrases fail closed. No Unicode normalization, substring
    matching, model label or absence of a known bad word grants approval.
    """
    if type(text) is not str:
        return False
    statement = text.strip()
    return statement in _SAFE_STATEMENTS or _PROSPECTIVE_QUESTION.fullmatch(statement) is not None


def _quoted(text: str) -> str:
    """Quote complete owner text; only a trailing sentence period is display punctuation."""
    return "«" + text.strip().removesuffix(".").rstrip() + "»"


def _single_source(evidence, role):
    rows = [(identity, row["text"]) for identity, row in evidence.items()
            if row.get("role") == role and isinstance(row.get("text"), str) and row["text"].strip()]
    return rows[0] if len(rows) == 1 else None


BOUND_OFFER_OUTPUTS = frozenset({
    "message_hierarchy", "positioning_statement", "value_proposition", "differentiation",
    "points_of_difference", "USP_directions", "category", "points_of_parity",
})
CURRENT_BOUND_OFFER_VERSION = 8

# Pick a prospective benefit only from an explicit scheduling condition in
# the approved offer. Never infer availability or quote a term in isolation.
_SCHEDULED_OFFER = re.compile(
    r"\b(?:по (?:предварительной записи|расписанию)|время по договор[её]нности"
    r"|(?:при[её]м|визит|обслуживание|консультаци[яи]|съ[её]мка|гигиена|заняти[ея]) (?:только )?по записи"
    r"|by (?:prior )?appointment(?: only)?|by reservation)\s*[.!]?\s*$", re.I,
)
_NEGATED_TERMS = re.compile(r"\b(?:не|нет|без|no|not|without|never)\b", re.I)


def _offer_benefit(offer):
    if _SCHEDULED_OFFER.search(offer) and not _NEGATED_TERMS.search(offer):
        return "заранее выделить время в расписании и снизить риск накладок с другими делами"
    return "сэкономить время на поиске, заранее определив, что можно получить здесь и что понадобится отдельно"


def _contains_need(audience, need):
    phrase = need.strip().removesuffix(".").rstrip()
    return bool(phrase and re.search(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", audience, re.I))


def _numbered_positioning_choice(identity, truth, audience):
    if not audience or not any(char.isdigit() for char in identity[1] + audience[1]):
        return {}
    from .positioning_assurance import has_product_assurance

    sources = (identity, truth, audience)
    if any(any(mark in value for mark in "“”\r\n") for _, value in sources):
        return {}
    product, terms, target = (
        f"“{value}”" if any(mark in value for mark in "«»") else f"«{value}»" for _, value in sources
    )
    if (has_product_assurance(target) or has_product_assurance(product, product_sources=(truth[1],))
            or has_product_assurance(terms, product_sources=(truth[1],))):
        return {}
    text = (f"Рабочее позиционирование для аудитории {target} — {product}\n"
            f"Причина рассмотреть предложение — {terms}\n"
            "Проверить в беседах, важны ли эти условия аудитории при выборе предложения.")
    if len(text) > 4000:
        return {}
    return {"positioning_statement": {"text": text, "required_source_ids": sorted(key for key, _ in sources)}}


def bound_offer_choices(evidence, *, statement_version=3):
    """Render proposals whose product and audience claims are complete owner quotations."""
    identity = _single_source(evidence, "product_identity")
    truth = _single_source(evidence, "product_truth")
    if not identity or not truth:
        return {}
    product = identity[1]
    from .positioning_assurance import has_product_assurance

    if product != truth[1]:
        if statement_version in (3, 4, 5, 6, 7, 8):
            return _numbered_positioning_choice(identity, truth, _single_source(evidence, "audience"))
        return {}
    if (any(mark in product for mark in "«»\r\n")
            or has_product_assurance(f"«{product}»", product_sources=(product,))):
        return {}
    sources = (identity[0], truth[0])
    numbered_product = any(char.isdigit() for char in product)
    proposed = {}
    if numbered_product:
        proposed["category"] = (
            f"Рабочая категория — предложение владельца «{product}» "
            "Проверить, соответствует ли это описание тому, как аудитория ищет такие предложения.",
            sources,
        )
        proposed["points_of_parity"] = (
            f"При сравнении с альтернативами спросить, удаётся ли сопоставить состав предложения «{product}» "
            "и условия его получения. Сходство комплектации или условий ещё не установлено.",
            sources,
        )
        proposed["message_hierarchy"] = (
            f"Начать сообщение с дословного предложения владельца «{product}». "
            "Затем показать полные условия из блока предложения. "
            "Завершить призывом «Уточнить условия предложения».",
            sources,
        )
    audience = _single_source(evidence, "audience")
    if (audience
            and not any(mark in audience[1] for mark in "«»\r\n")
            and not has_product_assurance(audience[1])):
        audience_quote = _quoted(audience[1])
        offer_quote = f"«{product}»"
        audience_sources = (*sources, audience[0])
        audience_need = _single_source(evidence, "customer_need")
        focus = "соответствие заявленного предложения задаче, для которой его рассматривает аудитория"
        statement_sources = audience_sources
        if audience_need and not any(mark in audience_need[1] for mark in "«»\r\n"):
            focus = f"выбор с учётом указанного критерия {_quoted(audience_need[1])}"
            statement_sources += (audience_need[0],)
        statements = {
            1: (
                f"Для аудитории {audience_quote} предлагаем описывать категорию и ценность "
                f"через дословное предложение владельца {offer_quote}. "
                "В беседах проверить, какие из указанных условий важны этой аудитории при выборе.",
                audience_sources,
            ),
            2: (
                f"Рабочее позиционирование для аудитории {audience_quote} — {offer_quote} "
                "Предлагаемый акцент в сообщении — ясные границы предложения и следующий шаг: "
                "уточнить, подходит ли указанный объём работ для задачи аудитории. "
                "Эту ценность нужно проверить в беседах.",
                audience_sources,
            ),
            3: (
                f"Рабочее позиционирование для аудитории {audience_quote} — {offer_quote} "
                f"Ракурс для проверки — {focus}. В сообщении сохранять полные условия предложения.",
                statement_sources,
            ),
        }
        if statement_version in (4, 5, 6, 7, 8):
            # Quote the complete approved offer. A comparison axis describes what
            # to compare, and says nothing about the actual alternative.
            has_need = len(statement_sources) > len(audience_sources)
            situation = f" в ситуации {_quoted(audience_need[1])}" if has_need else ""
            if statement_version == 8 and situation and _contains_need(audience[1], audience_need[1]):
                # The full audience quotation already cites this need. Retain both source bindings.
                situation = ""
            proposed.update({
                "positioning_statement": (
                    f"Рабочее позиционирование для аудитории {audience_quote} — {offer_quote} "
                    f"Состав и условия помогают оценить соответствие предложения своей задаче{situation}. "
                    "Гипотеза ценности — по этому описанию проще решить, подходит ли предложение.",
                    statement_sources,
                ),
                "value_proposition": (
                    f"Гипотеза для {audience_quote}: возможность заранее сверить полный состав и условия "
                    f"{offer_quote} со своей задачей помогает решить, стоит ли выбирать этот вариант{situation}.",
                    statement_sources,
                ),
                "differentiation": (
                    f"Для аудитории {audience_quote} предлагаем выделить {offer_quote} ясным описанием состава и условий. "
                    "Сравнивать именно состав на одинаковых условиях, а не заявления о качестве. "
                    "Отличия от других вариантов пока остаются гипотезой.",
                    audience_sources,
                ),
                "points_of_difference": (
                    f"Для аудитории {audience_quote} проверяемое отличие в подаче — показать полный состав {offer_quote} в первом сообщении. "
                    "Сопоставить его пункт в пункт с выбранной альтернативой, когда её условия будут известны.",
                    audience_sources,
                ),
            })
            if statement_version in (5, 6, 7, 8):
                proposed.update({
                    "value_proposition": (
                        f"Предлагаемая ценность для аудитории {audience_quote} — выбрать предложение, "
                        f"сопоставив заявленное условие со своей задачей{situation}. "
                        f"В сообщении показать, что именно нужно сопоставить. Описание владельца: {offer_quote}",
                        statement_sources,
                    ),
                    "differentiation": (
                        f"Для аудитории {audience_quote} предлагаем проверить подачу с явным условием получения. "
                        "Сравнить её с подачей, начинающейся с задачи покупателя, и спросить, "
                        f"в каком сообщении проще найти условие выбора. Описание владельца: {offer_quote}",
                        audience_sources,
                    ),
                    "points_of_difference": (
                        f"Предлагаемый критерий сравнения для аудитории {audience_quote} — "
                        "может ли читатель определить, какое условие из предложения ему подходит, "
                        "прежде чем обратиться. Сопоставить ответы после показа сообщений. "
                        f"Описание владельца: {offer_quote}",
                        audience_sources,
                    ),
                })
            if statement_version in (6, 7, 8):
                proposed.update({
                    "positioning_statement": (
                        f"Рабочее позиционирование для аудитории {audience_quote} — {offer_quote} "
                        "Это описание владельца. "
                        f"Гипотеза причины выбора — указанная возможность подходит для задачи аудитории{situation}. "
                        "Проверить при сравнении с тем, как аудитория решает задачу сейчас.",
                        statement_sources,
                    ),
                    "differentiation": (
                        f"Для аудитории {audience_quote} предлагаем сравнить сообщение, которое сразу приводит "
                        "описание владельца, с сообщением, которое начинает с задачи аудитории и затем приводит "
                        "то же описание. Проверить, в каком сообщении проще найти "
                        f"подходящую для задачи возможность. Описание владельца: {offer_quote}",
                        audience_sources,
                    ),
                })
            if statement_version == 7 and not has_need:
                proposed["value_proposition"] = (
                    f"Гипотеза ценности для аудитории {audience_quote}: предложение может подойти "
                    "для задачи, которую человек назовёт сам. В беседе попросить назвать задачу и проверить, "
                    f"помогает ли приведённое описание решить, стоит ли обратиться. Описание владельца: {offer_quote}",
                    audience_sources,
                )
            elif statement_version == 8:
                need = f" Задача аудитории — {_quoted(audience_need[1])}." if situation else ""
                if not has_need:
                    need = " В беседе попросить назвать задачу и проверить, важна ли эта выгода."
                benefit = _offer_benefit(product)
                proposed["positioning_statement"] = (
                    f"Рабочее позиционирование для аудитории {audience_quote} — {offer_quote} "
                    f"Гипотеза причины выбора — возможность {benefit}.{need} "
                    "Проверить в беседе, какое из указанных условий важно при выборе "
                    "и чего человеку не хватает в нынешнем решении.",
                    statement_sources,
                )
                proposed["value_proposition"] = (
                    f"Гипотеза ценности для аудитории {audience_quote} — {benefit}."
                    f"{need} Описание владельца: {offer_quote}",
                    statement_sources,
                )
            return {name: {"text": value, "required_source_ids": sorted(source_ids)}
                    for name, (value, source_ids) in proposed.items() if len(value) <= 4000}
        proposed.update({
            "positioning_statement": statements[statement_version],
            "value_proposition": (
                f"Для аудитории {audience_quote} проверить ценность предложения {offer_quote}: "
                "попросить назвать условие, которое помогает решить её задачу, и условие, которого ей не хватает.",
                audience_sources,
            ),
            "differentiation": (
                f"Проверить у аудитории {audience_quote}, отличает ли она предложение {offer_quote} "
                "от своего текущего способа решения задачи и какие условия влияют на выбор.",
                audience_sources,
            ),
            "points_of_difference": (
                f"При сравнении с альтернативами предложить аудитории {audience_quote} отметить, "
                f"какие условия предложения {offer_quote} она считает отличительными и почему.",
                audience_sources,
            ),
            "USP_directions": (
                f"Для аудитории {audience_quote} сравнить подачу с дословного предложения {offer_quote} "
                "с подачей, где сначала задаётся вопрос о задаче аудитории, а затем приводится то же предложение.",
                audience_sources,
            ),
        })
    return {name: {"text": value, "required_source_ids": sorted(source_ids)}
            for name, (value, source_ids) in proposed.items() if len(value) <= 4000}


def build_strategy_choices(
    evidence: dict[str, dict], *, prefer_specific=False, bound_offer=False, whole_review_only=False,
) -> dict[str, tuple[dict, ...]]:
    """Render bounded, request-scoped, domain-neutral positioning proposals.

    Identity/audience slots quote complete authorized source text; they do not
    create product proof. No proposal depends on recognizing a product domain or
    a particular owner wording: the same templates serve a course, a bakery or a
    B2B service. Owner terms are referenced as a whole, never paraphrased or
    fragmented; their exact text stays in the SOURCE offer and RTB outputs. The
    caller must bind these choices to its immutable draft and enforce all
    required citations. Offer and RTB have no generated alternatives.
    Product-specific market hypotheses are a separate, independently verified
    design (docs/development/positioning-domain-generalization-design.md).
    """
    choices: dict[str, list[dict]] = {name: [] for name in STRATEGY_OPTIONS}
    identity_dependencies = ()

    def add(name, text, identities=(), *, whole_review=False):
        if whole_review_only and not whole_review:
            return
        # Existing executor numeric provenance rules still apply. Avoid creating
        # a known-invalid mixed strategic sentence from numbered product names.
        if len(text) > 4000 or any(char.isdigit() for char in text):
            return
        if prefer_specific and has_numeric_quantity(text):
            return
        item = {"text": text, "required_source_ids": sorted(set((*identity_dependencies, *identities)))}
        if item not in choices[name]:
            choices[name].append(item)

    def single(role):
        rows = [(identity, row["text"]) for identity, row in sorted(evidence.items())
                if row.get("role") == role and type(row.get("text")) is str and row["text"].strip()]
        return rows[0] if len(rows) == 1 else None

    product, audience, truth = single("product_identity"), single("audience"), single("product_truth")
    if product:
        identity_dependencies = (product[0],)
    terms = (truth[0],) if truth else ()

    add("category", "Предлагаем рабочую категорию — описание предложения словами владельца; "
        "проверить, теми ли словами аудитория ищет такие предложения.")
    add("frame_of_reference", "Предлагаем рамку сравнения — способы, которыми аудитория решает ту же задачу сейчас, "
        "включая вариант ничего не менять; состав альтернатив проверить в беседах.")
    add("demand_context", "Гипотеза ситуации спроса — аудитория начинает искать предложение, когда текущий способ "
        "решения задачи перестаёт её устраивать; проверить, какие ситуации к этому приводят.")
    add("JTBD_frame", "Гипотеза задачи аудитории — решить свою задачу с меньшими усилиями и неопределённостью, "
        "чем при текущем способе; конкретную формулировку задачи проверить в интервью.")
    add("points_of_parity", "Гипотеза базовых ожиданий от альтернатив — понятные условия, предсказуемый следующий шаг "
        "и отсутствие скрытых требований; проверить эти критерии у аудитории.")
    add("USP_directions", "Направления сообщения для проверки: задача аудитории её словами; полные условия владельца "
        "без сокращений; понятный следующий шаг.", whole_review=True)
    add("message_hierarchy", "Рекомендуемый порядок сообщения — задача аудитории, полные условия владельца, "
        "подтверждение и следующий шаг.")
    add("claim_risks", "Рекомендуем перед публикацией сверить каждое обещание с полными условиями владельца "
        "и не сокращать их оговорки.")
    add("validation_plan.", "Проверить в беседах с аудиторией понимание категории, рамки сравнения и полных условий, "
        "а также причины выбора или отказа.", whole_review=True)
    if product:
        add("category", f"Предлагаем проверить рабочую категорию {_quoted(product[1])} — так владелец описывает "
            "предложение; выяснить, теми ли словами аудитория ищет такие предложения.")
    if audience:
        audience_id, audience_text = audience
        add("target", f"Предлагаем ориентировать позиционирование на аудиторию {_quoted(audience_text)}.", (audience_id,))
        add("JTBD_frame", f"Гипотеза задачи аудитории {_quoted(audience_text)} — решить свою задачу с меньшими "
            "усилиями и неопределённостью, чем при текущем способе; формулировку задачи проверить в интервью.",
            (audience_id,))
    else:
        add("target", "Предлагаем проверить, какие группы аудитории уже решают задачу, на которую направлено предложение.")
    if not choices["target"] and audience:
        add("target", "Предлагаем проверить предложение среди аудитории, указанной владельцем, "
            "сохранив её исходные границы.", (audience[0],))

    # Feature-free angles reference the owner's terms as a whole; they never
    # restate, strengthen or select a fragment of those terms.
    angle = "полное изложение условий владельца без сокращений" if truth else "ясность выбора и следующего шага"
    add("value_proposition", f"Предлагаемый акцент ценности для проверки — {angle}; результат не обещается.",
        terms, whole_review=True)
    add("differentiation", f"Гипотеза отличия для проверки — акцент на теме «{angle}», "
        "без утверждения превосходства и без приписывания альтернативам скрытых условий.", terms, whole_review=True)
    add("points_of_difference", f"Предлагаем проверить, помогает ли акцент «{angle}» различать альтернативы при выборе.",
        terms, whole_review=True)
    if product:
        add("value_proposition", f"Для {_quoted(product[1])} предлагаем проверить акцент ценности «{angle}».", terms)
    if product and audience:
        add("positioning_statement",
            f"Для аудитории {_quoted(audience[1])} предлагаем проверить позиционирование {_quoted(product[1])} "
            f"с акцентом на теме «{angle}»; ценность акцента требует проверки.", (*terms, audience[0]))
    else:
        add("positioning_statement", f"Рекомендуемая территория позиционирования для проверки — {angle}.", terms)

    legacy_lengths = {name: len(options) for name, options in choices.items()}
    need, alternative, message = (single(role) for role in (
        "customer_need", "current_alternative", "business_message",
    ))
    # These are prospective uses of literal owner inputs. None of the three
    # context roles authorizes an independently observed or product fact.
    from .positioning_assurance import has_product_assurance
    product_sources = (product[1],) if product and truth and product[1] == truth[1] else ()

    def specific(name, text, *sources):
        if not has_product_assurance(text, product_sources=product_sources):
            add(name, text, (*terms, *(source[0] for source in sources)))

    if product:
        product_label = _quoted(product[1])
        specific("category", f"Рабочая категория для проверки — {product_label}; "
                 "проверить, так ли аудитория описывает предложение при поиске.")
        if bound_offer and not need and audience and truth:
            # A missing customer job allows a decision hypothesis, never an observed need.
            # Bind both roles even if a numeric term must stay in the exact offer.
            target = "указанной аудитории" if has_numeric_quantity(audience[1]) else f"аудитории {_quoted(audience[1])}"
            offer = "предложение владельца" if has_numeric_quantity(product[1]) else f"предложение {product_label}"
            specific("demand_context",
                     f"Гипотеза для {target}: интерес может возникнуть при поиске замены привычному варианту. "
                     f"Спросить, в какой ситуации человек рассмотрел бы {offer}.", audience)
            specific("JTBD_frame",
                     f"Гипотеза задачи для {target} — понять, что входит в {offer} и что придётся искать "
                     "отдельно. Спросить, какое условие повлияло бы на выбор.",
                     audience)
        if (bound_offer and not need and audience and truth and product[1] != truth[1]
                and not any(has_numeric_quantity(row[1]) for row in (product, audience, truth))
                and not any(mark in row[1] for mark in "«»\r\n" for row in (product, audience, truth))):
            # A normal qualitative proposal. Keep all bound-offer versions and
            # their narrowly scoped numeric exemptions unchanged for replay.
            specific("positioning_statement",
                     f"Для аудитории {_quoted(audience[1])} предлагаем {product_label}. "
                     f"Причина рассмотреть предложение — {_quoted(truth[1])}. "
                     "Проверить в беседах, важны ли эти условия при выборе.", audience)
        if need and audience:
            audience_label, job = _quoted(audience[1]), _quoted(need[1])
            repeated_audience = need[1].casefold().rstrip(".") in audience[1].casefold()
            if repeated_audience and bound_offer:
                specific("demand_context", f"Рабочая ситуация спроса — условие из описания аудитории {job}. "
                         f"Гипотеза: в такой ситуации {audience_label} может рассматривать {product_label} "
                         "среди вариантов, подходящих по формату и условиям.", audience, need)
                specific("JTBD_frame", f"Гипотеза задачи для {audience_label}: в указанной ситуации {job} "
                         f"выбрать подходящий способ покупки или обращения, сверив условия {product_label} "
                         "со своим порядком действий.", audience, need)
            if not (repeated_audience and bound_offer and prefer_specific):
                specific("demand_context", f"Рабочая гипотеза ситуации спроса: {audience_label} может рассматривать "
                         f"{product_label}, когда возникает задача {job}; проверить этот триггер в беседах.", audience, need)
            preference = re.match(r"(?:которым|для которых)\s+(?:важн\w*|нужн\w*)\b", need[1], re.I)
            if preference:
                specific("JTBD_frame", f"Гипотеза задачи для {audience_label} — подобрать предложение "
                         f"по обозначенным критериям {job} и понять, соответствует ли им {product_label}.",
                         audience, need)
            if (not (preference and prefer_specific) and need[1].casefold() in audience[1].casefold()
                    and not (bound_offer and prefer_specific)):
                # Intake may copy a situation from the audience description, so
                # present it as context for a practical task. Retain the prior
                # choice below for saved provider receipts and verifier replay.
                specific("JTBD_frame", f"Гипотеза задачи в ситуации {job} — выбрать практический способ "
                         f"справиться с изменением и понять, подходит ли для этого {product_label}. "
                         "В беседах проверить, какое действие аудитория хочет выполнить первым.", audience, need)
            if not (repeated_audience and bound_offer and prefer_specific):
                specific("JTBD_frame", f"Рабочая гипотеза задачи для {audience_label} — {job}; "
                         "проверить формулировку по реальным рассказам о выборе.", audience, need)
            specific("value_proposition", f"Для {audience_label} проверить ценность {product_label} в задаче {job}; "
                     "в предложении указать полные условия, а результат проверить по реакции аудитории.", audience, need)
            specific("positioning_statement", f"Рабочая категория — {product_label}. Позиционирование для аудитории "
                     f"{audience_label}: ценность для проверки — насколько предложение "
                     f"помогает с задачей {job} на полных условиях владельца; результат пока не подтверждён.",
                     audience, need)
            if alternative:
                current = _quoted(alternative[1])
                specific("differentiation", f"Гипотеза отличия {product_label} от текущего варианта {current}: "
                         f"сделать главным акцентом задачу {job} для {audience_label}. Проверить, замечает ли аудитория "
                         "это различие и влияет ли оно на выбор.",
                         audience, need, alternative)
                specific("points_of_difference", f"Проверить, помогает ли описание {product_label} через задачу {job} "
                         f"отличить предложение от варианта {current}, не утверждая превосходства.", need, alternative)
            if message:
                call_to_action = _quoted(message[1])
                specific("message_hierarchy", f"Первое сообщение для {audience_label} — {job}. Затем показать "
                         f"предложение {product_label} и разместить непосредственно под ним полные условия "
                         f"из блока предложения, сохраняя ограничения. Завершить призывом {call_to_action}.",
                         audience, need, message)
                specific("USP_directions", f"Проверить разные сообщения о {product_label}: начать с задачи {job}; "
                         f"представить предложение для {audience_label}; начать с действия {call_to_action}.",
                         audience, need, message)
                specific("claim_risks", f"Перед публикацией призыва {call_to_action} для {product_label} проверить, "
                         f"не подана ли задача {job} как обещанный результат, и сверить полные условия владельца.",
                         need, message)
        if truth and (
            not prefer_specific or len(choices["message_hierarchy"]) == legacy_lengths["message_hierarchy"]
        ):
            specific("message_hierarchy", f"Начать сообщение с предложения {product_label}. Сразу под ним разместить "
                     "полные условия из блока предложения. Завершить призывом «Уточнить условия предложения».")
    # Retain the old fallback in the verifier catalog for durable drafts that
    # predate the numbered proposal with independently supplied owner terms.
    legacy_numbered_fallback = not choices["positioning_statement"] and product and truth and product[1] != truth[1]
    if bound_offer and not whole_review_only:
        current = bound_offer_choices(evidence, statement_version=CURRENT_BOUND_OFFER_VERSION)
        legacy = bound_offer_choices(evidence)
        for name, choice in legacy.items():
            if name in current:
                continue
            if prefer_specific and name != "message_hierarchy" and len(choices[name]) > legacy_lengths[name]:
                continue
            choices[name].append(choice)
        for name, choice in current.items():
            if prefer_specific:
                del choices[name][legacy_lengths[name]:]
            if choice not in choices[name]:
                choices[name].append(choice)
        if not prefer_specific:
            # Durable drafts can still carry a previous exact proposal.
            for name, choice in legacy.items():
                if choice not in choices[name]:
                    choices[name].append(choice)
            for version in range(4, CURRENT_BOUND_OFFER_VERSION):
                for name, choice in bound_offer_choices(evidence, statement_version=version).items():
                    if choice not in choices[name]:
                        choices[name].append(choice)
            for version in (1, 2):
                previous = bound_offer_choices(evidence, statement_version=version).get("positioning_statement")
                if previous and previous not in choices["positioning_statement"]:
                    choices["positioning_statement"].append(previous)
    if prefer_specific:
        for name, options in choices.items():
            if specific_options := options[legacy_lengths[name]:]:
                choices[name] = specific_options
    # Exact numbered source text remains available as evidence and in SOURCE terms.
    # A rejected mixed strategy proposal must not leave the required enum empty.
    if audience and (not choices["positioning_statement"] or not prefer_specific and legacy_numbered_fallback):
        add("positioning_statement", f"Для аудитории, указанной владельцем, предлагаем проверить позиционирование "
            f"с акцентом на теме «{angle}»; ценность акцента требует проверки.", (*terms, audience[0]))
    if bound_offer and not prefer_specific and product and audience and truth:
        # The independent verifier reconstructs exact proposals from the same
        # owner sources. A match never overrides a negative review.
        choices["USP_directions"].extend(usp_proposal(evidence, n) for n in (1, 2, 3))
    return {name: tuple(options) for name, options in choices.items()}
