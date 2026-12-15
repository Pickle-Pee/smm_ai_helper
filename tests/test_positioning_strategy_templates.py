"""Positive strategy language contract independent of model-selected labels."""

import pytest

from app.module_registry import ModuleId, ModuleRegistry
from app.module_execution.executors.positioning_strategy import (
    STRATEGY_OPTIONS, bound_offer_choices, build_strategy_choices, safe_strategy_statement,
)


def test_catalogue_covers_each_positioning_output_with_distinct_prospective_options():
    assert set(STRATEGY_OPTIONS) == set(ModuleRegistry.load().get(ModuleId.POSITIONING).outputs)
    all_options = []
    for options in STRATEGY_OPTIONS.values():
        assert len(options) >= 3
        assert len(set(options)) == len(options)
        assert all(safe_strategy_statement(text) for text in options)
        all_options.extend(options)
    assert len(all_options) == len(set(all_options))


def test_output_purposes_cover_exactly_the_positioning_contract():
    from app.module_execution.executors.positioning_strategy import POSITIONING_OUTPUT_PURPOSES

    assert set(POSITIONING_OUTPUT_PURPOSES) == set(ModuleRegistry.load().get(ModuleId.POSITIONING).outputs)
    assert len(POSITIONING_OUTPUT_PURPOSES) == 16


@pytest.mark.parametrize("text", [
    "Test which task the audience wants to complete when choosing.",
    "Ask the audience whether the stated conditions meet their needs.",
    "Гипотеза: аудитории может быть важна ясность следующего шага.",
    "Проверить, какие ситуации заставляют аудиторию искать альтернативу текущему выбору.",
    "Проверить, нужен ли аудитории онлайн-формат.",
    "Ask whether participants want homework.",
    "Test whether beginners value personal feedback.",
    "Проверить, нужна ли аудитории письменная обратная связь.",
    "Выяснить, важна ли участникам персональная обратная связь.",
    "Check if beginners prefer homework.",
])
def test_closed_questions_preserve_useful_hypotheses_and_recommendations(text):
    assert safe_strategy_statement(text)
    assert safe_strategy_statement("\n\t " + text + " \r\n")


@pytest.mark.parametrize("text", [
    "The course is accredited.",
    "The instructor is certified.",
    "Participants leave with finished pieces.",
    "The course includes weekly webinars.",
    "Курс аккредитован.",
    "Участники получают сертификат.",
    "Hypothesis: the course is accredited.",
    "Recommend emphasizing that the course is accredited.",
    "Test whether our online course attracts beginners.",
    "Гипотеза: занятия проходят онлайн.",
    "Ask whether participants want homework supplied by the course.",
    "Проверить, нужен ли аудитории онлайн-формат, который входит в курс.",
    "Проверить, какие ситуации заставляют аудиторию искать альтернативу текущему выбору. Курс аккредитован.",
    "Test whether beginners value personal feedback. The instructor is certified.",
    "Test whether beginners value personal feedback, which we provide.",
    "No action is needed after the workshop.",
    "Никаких дальнейших действий не потребуется.",
    "Bounded supported hypothesis: value_proposition",
    "Explore a useful angle.",
    "Проверить,\u200b какие ситуации заставляют аудиторию искать альтернативу текущему выбору.",
    "Проверить, какие ситуации заставляют аудиторию искать альтернативу текущему выбoру.",
    "Проверить, какие ситуации заставляют аудиторию искать альтернативу текущему выбору.\x00",
    "",
    "   ",
    None,
])
def test_unknown_or_modified_language_is_not_approved_by_a_hypothesis_label(text):
    assert not safe_strategy_statement(text)


def test_positive_exact_membership_does_not_normalize_internal_unicode_whitespace():
    text = "Проверить, какие ситуации заставляют аудиторию искать альтернативу текущему выбору."
    assert safe_strategy_statement(text)
    assert not safe_strategy_statement(text.replace(" ", "\u00a0", 1))


COURSE_TRUTH = (
    "Курс ФотоСтарт длится 6 недель. Участники выполняют практические задания и получают письменную обратную связь. "
    "Для занятий не требуется профессиональное оборудование."
)
CERAMICS_TRUTH = "Материалы и обжиг включены. Участники забирают изделия после обжига в другой день."

# Real Telegram-shaped slots: lower-case starts, genitive product phrases,
# trailing periods and owner conditions joined by ";".
DOMAINS = {
    "course": ("Курс мобильной фотографии ФотоСтарт", "Начинающие взрослые", COURSE_TRUTH),
    "ceramics": ("Мастер-класс по керамике Тёплая глина", "Взрослые без опыта лепки", CERAMICS_TRUTH),
    "bakery": ("пекарни «Хлебный двор», которая продаёт хлеб по предзаказу.",
               "жители района, которые покупают свежий хлеб к выходным.",
               "заказ принимается накануне вечером; хлеб забирают самовывозом из пекарни в субботу утром, доставки нет."),
    "b2b": ("сервиса бухгалтерского сопровождения «Баланс» для небольших компаний.",
            "владельцы небольших компаний без штатного бухгалтера.",
            "договор заключается минимум на квартал; первичные документы клиент передаёт сам; налоговые споры не ведём."),
    "dentist": ("стоматологической клиники «Улыбка» у метро.",
                "взрослые, которые откладывают визит к стоматологу.",
                "приём только по записи; стоимость лечения определяется после осмотра."),
}
NON_EDUCATION = ("bakery", "b2b", "dentist")
EDUCATION_VOCABULARY = ("курс", "обучен", "практик", "навык", "участник", "заняти", "урок", "знакомств",
                        "ученик", "студент", "мастер-класс", "learn", "practi", "beginner", "participant",
                        "course", "lesson", "skill")


def choice_evidence(truth=COURSE_TRUTH, product="Курс ФотоСтарт", audience="Начинающие фотографы"):
    return {
        "evd_identity": {"role": "product_identity", "text": product},
        "evd_audience": {"role": "audience", "text": audience},
        "evd_truth": {"role": "product_truth", "text": truth},
    }


def domain_choices(domain):
    product, audience, truth = DOMAINS[domain]
    return build_strategy_choices(choice_evidence(truth, product, audience))


def template_shape(domain):
    """Rendered choices with the quoted owner slots replaced by placeholders."""
    from app.module_execution.executors.positioning_strategy import _quoted

    product, audience, _ = DOMAINS[domain]
    return {name: [(row["text"].replace(_quoted(product), "«PRODUCT»").replace(_quoted(audience), "«AUDIENCE»"),
                    row["required_source_ids"]) for row in rows]
            for name, rows in domain_choices(domain).items()}


def test_request_scoped_choices_form_a_positioning_proposal_with_exact_identity_and_audience():
    evidence = choice_evidence()
    choices = build_strategy_choices(evidence)
    assert set(choices) == set(STRATEGY_OPTIONS)
    assert choices["offer"] == choices["RTB"] == ()
    proposed, = choices["positioning_statement"]
    assert "«Курс ФотоСтарт»" in proposed["text"]
    assert "«Начинающие фотографы»" in proposed["text"]
    assert "полное изложение условий владельца без сокращений" in proposed["text"]
    assert proposed["required_source_ids"] == ["evd_audience", "evd_identity", "evd_truth"]
    assert choices["target"][0]["required_source_ids"] == ["evd_audience", "evd_identity"]


def test_every_strategic_output_has_a_choice_for_telegram_shaped_slots():
    for domain in DOMAINS:
        choices = domain_choices(domain)
        assert all(choices[name] for name in set(STRATEGY_OPTIONS) - {"offer", "RTB"}), domain


def test_bound_positioning_offers_a_statement_and_preserves_the_prior_review_choice():
    product = "Аудит посадочной страницы и рекламных кампаний с планом экспериментов."
    audience = "Основатели и руководители маркетинга малых B2B-компаний"
    evidence = choice_evidence(product, product, audience)
    fresh, = build_strategy_choices(evidence, prefer_specific=True, bound_offer=True)["positioning_statement"]
    prior = bound_offer_choices(evidence, statement_version=1)["positioning_statement"]
    assert prior["text"] == (
        f"Для аудитории «{audience}» предлагаем описывать категорию и ценность "
        f"через дословное предложение владельца «{product}». "
        "В беседах проверить, какие из указанных условий важны этой аудитории при выборе."
    )
    assert fresh["text"].startswith(f"Рабочее позиционирование для аудитории «{audience}» — «{product}»")
    assert fresh["required_source_ids"] == prior["required_source_ids"]
    assert prior in build_strategy_choices(evidence, bound_offer=True)["positioning_statement"]
    assert bound_offer_choices(evidence, statement_version=2)["positioning_statement"] in build_strategy_choices(
        evidence, bound_offer=True,
    )["positioning_statement"]


def test_numbered_offer_supplies_a_bound_category_and_concrete_comparison_frame():
    product = "Набор многоразовых сетчатых мешочков для покупок, 4 штуки в наборе."
    evidence = choice_evidence(product, product, "Покупатели 20–45 лет, регулярно покупающие овощи и фрукты")
    choices = build_strategy_choices(evidence, prefer_specific=True, bound_offer=True)
    for output in ("category", "points_of_parity"):
        assert any(product in row["text"] and "evd_truth" in row["required_source_ids"]
                   for row in choices[output])


def test_templates_do_not_depend_on_the_product_domain():
    shapes = [template_shape(domain) for domain in DOMAINS]
    assert all(shape == shapes[0] for shape in shapes)


def test_non_education_products_receive_no_education_vocabulary():
    from app.module_execution.executors.positioning_strategy import _quoted

    for domain in NON_EDUCATION:
        product, audience, _ = DOMAINS[domain]
        for name, rows in domain_choices(domain).items():
            for row in rows:
                text = row["text"].replace(_quoted(product), "").replace(_quoted(audience), "").lower()
                assert not [word for word in EDUCATION_VOCABULARY if word in text], (domain, name, row["text"])
    static = "\n".join(text for options in STRATEGY_OPTIONS.values() for text in options).lower()
    assert not [word for word in EDUCATION_VOCABULARY if word in static]


def test_owner_terms_are_referenced_as_a_whole_never_fragmented_or_restated():
    for domain, (_, _, truth) in DOMAINS.items():
        rendered = "\n".join(row["text"] for rows in domain_choices(domain).values() for row in rows)
        clauses = [clause.strip(" .") for part in truth.split(";") for clause in part.split(". ")]
        assert not [clause for clause in clauses if len(clause) > 12 and clause in rendered], domain


def test_trailing_sentence_period_of_a_quoted_slot_is_not_doubled_inside_quotes():
    statement, = domain_choices("bakery")["positioning_statement"]
    assert "«жители района, которые покупают свежий хлеб к выходным»" in statement["text"]
    assert ".»" not in statement["text"]


def test_owner_terms_bind_value_and_difference_hypotheses_only_when_supplied():
    with_terms = build_strategy_choices(choice_evidence())
    evidence = choice_evidence()
    del evidence["evd_truth"]
    without_terms = build_strategy_choices(evidence)
    for output in ("value_proposition", "differentiation", "points_of_difference", "positioning_statement"):
        assert all("evd_truth" in row["required_source_ids"] for row in with_terms[output])
        assert all("evd_truth" not in row["required_source_ids"] for row in without_terms[output])
    assert "ясность выбора и следующего шага" in without_terms["value_proposition"][0]["text"]


def test_demonstration_cannot_bind_owner_terms():
    evidence = choice_evidence()
    evidence["evd_truth"]["role"] = "demonstration"
    choices = build_strategy_choices(evidence)
    assert all("evd_truth" not in row["required_source_ids"] for rows in choices.values() for row in rows)


def test_no_raw_source_prose_or_numeric_identity_is_inserted_in_mixed_strategic_text():
    choices = build_strategy_choices(choice_evidence(product="ФотоСтарт 6", audience="Новички от 18 лет"))
    assert all(not any(char.isdigit() for char in row["text"]) for rows in choices.values() for row in rows)
    statement, = choices["positioning_statement"]
    target, = choices["target"]
    assert set(statement["required_source_ids"]) == {"evd_identity", "evd_audience", "evd_truth"}
    assert set(target["required_source_ids"]) == {"evd_identity", "evd_audience"}
    assert choices["value_proposition"]


def test_specific_proposals_bind_the_real_task_alternative_and_action_without_authorizing_facts():
    from app.orchestration_runtime.claim_verification import ReviewEvidence, eligible_source

    evidence = choice_evidence(product="Сервис SMS-напоминаний", audience="Администраторы клиник")
    evidence.update({
        "evd_need": {"role": "customer_need", "text": "Сократить ручные звонки"},
        "evd_alternative": {"role": "current_alternative", "text": "Звонить вручную"},
        "evd_message": {"role": "business_message", "text": "Записаться на демонстрацию"},
    })
    old = build_strategy_choices(choice_evidence(product="Сервис SMS-напоминаний", audience="Администраторы клиник"))
    proposed = build_strategy_choices(evidence, prefer_specific=True)
    exact_hierarchy, = proposed["message_hierarchy"]
    assert all(value in exact_hierarchy["text"] for value in (
        "Сервис SMS-напоминаний", "Администраторы клиник", "Сократить ручные звонки", "Записаться на демонстрацию",
    ))
    assert set(exact_hierarchy["required_source_ids"]) == {
        "evd_identity", "evd_audience", "evd_truth", "evd_need", "evd_message",
    }
    assert "Звонить вручную" in proposed["differentiation"][0]["text"]
    assert "evd_alternative" in proposed["differentiation"][0]["required_source_ids"]
    assert proposed["offer"] == proposed["RTB"] == ()
    all_valid = build_strategy_choices(evidence)
    assert all(row in all_valid["message_hierarchy"] for row in old["message_hierarchy"])
    for role in ("customer_need", "current_alternative", "business_message"):
        assert not eligible_source("value_proposition", "product", ReviewEvidence("Exact user text", role))


def test_requested_copy_count_is_not_offered_as_a_customer_action():
    evidence = choice_evidence(
        truth="Ремонт по предварительной записи.", product="Ремонт по предварительной записи.",
        audience="Владельцы квартир, которым нужен мелкий ремонт",
    )
    requested_copy = "два варианта объявления"
    evidence.update({
        "evd_need": {"role": "customer_need", "text": "которым нужен мелкий ремонт"},
        "evd_message": {"role": "business_message", "text": requested_copy},
    })
    generation = build_strategy_choices(evidence, prefer_specific=True, bound_offer=True)
    historical = build_strategy_choices(evidence, bound_offer=True)
    for output in ("USP_directions", "message_hierarchy", "claim_risks"):
        assert generation[output]
        assert all(requested_copy not in choice["text"] for choice in generation[output])
        assert all("evd_message" not in choice["required_source_ids"] for choice in generation[output])
        assert any(requested_copy in choice["text"] for choice in historical[output])


def test_task_from_audience_description_has_specific_choice_without_invalidating_old_receipt():
    from app.orchestration_runtime.claim_verification import review_contract

    situation = "меняющие роль или расширяющие обязанности"
    audience = f"Специалисты с базовым навыком таблиц, {situation}"
    product = "Курс SQL для начинающих аналитиков"
    evidence = choice_evidence(product=product, audience=audience, truth="В программе есть домашние задания")
    evidence["evd_need"] = {"role": "customer_need", "text": situation}
    current, stored = build_strategy_choices(evidence, prefer_specific=True)["JTBD_frame"]
    assert current["text"].count(situation) == 1
    assert product in current["text"] and "практический способ" in current["text"]
    assert stored["text"] == (
        f"Рабочая гипотеза задачи для «{audience}» — «{situation}»; "
        "проверить формулировку по реальным рассказам о выборе."
    )
    assert current["required_source_ids"] == stored["required_source_ids"]
    assert set(current["required_source_ids"]) == set(evidence)
    for proposal in (current, stored):
        review, schema = review_contract([{
            "output_name": "JTBD_frame", "text": proposal["text"], "kind": "HYPOTHESIS",
            "evidence_ids": proposal["required_source_ids"],
        }], evidence)
        assert review["outputs"]["JTBD_frame"]["audit_scope"] == "authorized_prospective_proposal"
        assert review["outputs"]["JTBD_frame"]["strategy_choices"] == [proposal]
        assert "JTBD_frame" in schema["properties"]["reviews"]["required"]


def test_numbered_or_promotional_mixed_context_keeps_safe_legacy_choices():
    evidence = choice_evidence()
    old = build_strategy_choices(evidence)
    evidence.update({
        "evd_need": {"role": "customer_need", "text": "Уложиться в 6 недель"},
        "evd_message": {"role": "business_message", "text": "Гарантируем успех"},
    })
    fresh = build_strategy_choices(evidence, prefer_specific=True)
    hierarchy, = fresh["message_hierarchy"]
    assert hierarchy in old["message_hierarchy"]
    assert set(hierarchy["required_source_ids"]) == {"evd_identity", "evd_truth"}


def test_ambiguous_identity_slots_do_not_select_an_arbitrary_product():
    evidence = choice_evidence()
    evidence["evd_another_product"] = {"role": "product_identity", "text": "Другой продукт"}
    choices = build_strategy_choices(evidence)
    rendered = "\n".join(row["text"] for rows in choices.values() for row in rows)
    assert "«Курс ФотоСтарт»" not in rendered
    assert "«Другой продукт»" not in rendered


def test_choices_are_deterministic_bounded_and_do_not_mutate_source_evidence():
    from copy import deepcopy

    evidence = choice_evidence()
    original = deepcopy(evidence)
    first = build_strategy_choices(evidence)
    assert first == build_strategy_choices(dict(reversed(list(evidence.items()))))
    assert evidence == original
    assert all(len(row["text"]) <= 4000 for rows in first.values() for row in rows)


def test_unknown_sources_cannot_introduce_new_features_via_keyword_matching():
    choices = build_strategy_choices(choice_evidence("Онлайн-курс включает вебинары, сертификат и гарантирует результат."))
    rendered = "\n".join(row["text"] for rows in choices.values() for row in rows)
    assert "вебинар" not in rendered and "сертификат" not in rendered and "гарантирует" not in rendered


def test_choices_assert_no_product_assurance_or_known_factual_premise():
    from app.module_execution.executors.positioning_assurance import has_product_assurance
    from app.orchestration_runtime.claim_premises import factual_premise

    for domain in DOMAINS:
        for rows in domain_choices(domain).values():
            for row in rows:
                assert not has_product_assurance(row["text"]), row["text"]
                assert not factual_premise(row["text"]), row["text"]


def test_acceptance_texts_have_no_special_strategy_or_source_decomposition():
    import app.module_execution.executors.positioning_strategy as strategy

    assert not hasattr(strategy, "source_fact_units")
    assert template_shape("course") == template_shape("ceramics") == template_shape("bakery")

def test_positioning_comparison_keeps_owner_quote_and_separates_testable_questions():
    terms = "Готовые букеты самовывозом. Заказ принимаем заранее."
    evidence = choice_evidence(truth=terms, product=terms, audience="Покупатели, которые заходят после работы")
    evidence["evd_need"] = {"role": "customer_need", "text": "которые заходят после работы"}
    generation = build_strategy_choices(evidence, prefer_specific=True, bound_offer=True)
    historical = build_strategy_choices(evidence, bound_offer=True)
    rejected_edition = bound_offer_choices(evidence, statement_version=4)
    for output in ("value_proposition", "differentiation", "points_of_difference"):
        proposal, = generation[output]
        assert proposal["text"].endswith(f"Описание владельца: «{terms}»")
        assert "полный состав" not in proposal["text"] and "полноте условий" not in proposal["text"]
        assert {"evd_identity", "evd_truth", "evd_audience"} <= set(proposal["required_source_ids"])
        assert rejected_edition[output] in historical[output]
    comparison, = generation["differentiation"]
    assert "в каком сообщении проще найти подходящую для задачи возможность" in comparison["text"]


def test_bound_offer_does_not_assume_purchase_or_delivery_terms():
    terms = "Согласование дизайна с журналом изменений и ролями."
    evidence = choice_evidence(truth=terms, product=terms, audience="Руководители проектных команд")
    generation = build_strategy_choices(evidence, prefer_specific=True, bound_offer=True)
    historical = build_strategy_choices(evidence, bound_offer=True)
    previous = bound_offer_choices(evidence, statement_version=5)
    for output in ("positioning_statement", "differentiation"):
        proposal, = generation[output]
        assert f"«{terms}»" in proposal["text"]
        assert "условием получения" not in proposal["text"]
        assert "Состав и условия помогают" not in proposal["text"]
        assert previous[output] not in generation[output]
        assert previous[output] in historical[output]


def test_value_proposition_without_owner_need_names_a_check_and_keeps_old_proposals_readable():
    terms = "Консультации по рабочим процессам для руководителей малых команд."
    evidence = choice_evidence(truth=terms, product=terms, audience="Новые менеджеры и владельцы команд до 10 человек")
    prior = bound_offer_choices(evidence, statement_version=6)
    current = bound_offer_choices(evidence, statement_version=7)
    assert all(proposal == current[key] for key, proposal in prior.items() if key != "value_proposition")
    value = current["value_proposition"]
    assert "попросить назвать задачу" in value["text"] and value["text"].endswith(f"Описание владельца: «{terms}»")
    assert value["required_source_ids"] == prior["value_proposition"]["required_source_ids"]
    assert prior["value_proposition"] in build_strategy_choices(evidence, bound_offer=True)["value_proposition"]

    evidence["evd_need"] = {"role": "customer_need", "text": "Согласовать работу между участниками команды"}
    assert bound_offer_choices(evidence, statement_version=6) == bound_offer_choices(evidence, statement_version=7)


def test_separate_product_and_terms_without_numbers_still_ground_the_proposal():
    data = {"p": {"role": "product_identity", "text": "Очная консультация"},
            "t": {"role": "product_truth", "text": "Подбор растений для дома"},
            "a": {"role": "audience", "text": "Жители города"}}
    choices = build_strategy_choices(data, prefer_specific=True, bound_offer=True)
    statement, = choices["positioning_statement"]
    assert all(row["text"] in statement["text"] for row in data.values())
    assert sorted(data) == statement["required_source_ids"]


def test_separate_terms_do_not_gain_numeric_exemption_on_replay():
    data = {"p": {"role": "product_identity", "text": "Очная консультация"},
            "t": {"role": "product_truth", "text": "Подбор 4 растений"},
            "a": {"role": "audience", "text": "Жители города"}}
    for version in range(1, 9):
        assert not bound_offer_choices(data, statement_version=version)
    choices = build_strategy_choices(data, prefer_specific=True, bound_offer=True)
    assert all("4" not in row["text"] for row in choices["positioning_statement"])


@pytest.mark.parametrize("offer", [
    "Настройка музыкальных инструментов по предварительной записи.",
    "Портретная съёмка по записи.",
    "Доступ в читальный зал по расписанию.",
    "Equipment fitting by appointment only.",
])
def test_planning_value_binds_full_terms_and_avoids_repeating_the_audience_need(offer):
    need = "которые совмещают работу и учёбу"
    audience = f"Горожане 18–30 лет, {need}"
    evidence = choice_evidence(truth=offer, product=offer, audience=audience)
    evidence["evd_need"] = {"role": "customer_need", "text": need + "."}
    fresh = build_strategy_choices(evidence, prefer_specific=True, bound_offer=True)
    durable = build_strategy_choices(evidence, bound_offer=True)
    previous = bound_offer_choices(evidence, statement_version=7)
    assert "что именно нужно сопоставить" in previous["value_proposition"]["text"]
    assert previous["value_proposition"]["text"].count(need) == 2
    for name in ("value_proposition", "positioning_statement"):
        row, = fresh[name]
        assert row["text"].count(need) == 1
        assert f"«{audience}»" in row["text"] and f"«{offer}»" in row["text"]
        assert row["required_source_ids"] == sorted(evidence)
        assert previous[name] in durable[name] and previous[name] not in fresh[name]
        assert row in durable[name]
    value = fresh["value_proposition"][0]["text"]
    assert "Гипотеза" in value and "выделить время" in value and "другими делами" in value
    assert "сопоставить" not in value and "В сообщении" not in value
    assert "без очереди" not in value and "удобное время" not in value


@pytest.mark.parametrize("offer", [
    "Набор для ремонта велосипеда с комплектом ключей.",
    "Выдача пропусков без записи.",
    "Обслуживание не по записи, а в порядке очереди.",
    "Мастерская по записи звука.",
    "Доставка цветов, цена по договорённости.",
    "Разбор тренировки по записи.",
    "Оценка звука по записи.",
])
def test_distinct_need_is_preserved_and_schedule_value_is_not_inferred(offer):
    evidence = choice_evidence(truth=offer, product=offer, audience="Участники клуба")
    evidence["evd_need"] = {"role": "customer_need", "text": "Подготовиться к поездке"}
    generation = build_strategy_choices(evidence, prefer_specific=True, bound_offer=True)
    value, = generation["value_proposition"]
    assert "«Подготовиться к поездке»" in value["text"] and f"«{offer}»" in value["text"]
    assert "выделить время" not in value["text"] and "что именно нужно сопоставить" not in value["text"]
    assert value["required_source_ids"] == sorted(evidence)


def test_new_value_hypothesis_does_not_invent_or_bind_an_unauthorized_need():
    offer = "Вечерние экскурсии по предварительной записи."
    evidence = choice_evidence(truth=offer, product=offer, audience="Путешественники")
    for need in (None, "Уточнить условия\nЦель недоступна"):
        if need:
            evidence["evd_need"] = {"role": "customer_need", "text": need}
        previous = bound_offer_choices(evidence, statement_version=7)
        current = bound_offer_choices(evidence, statement_version=8)
        assert current["value_proposition"]["required_source_ids"] == previous["value_proposition"]["required_source_ids"]
        assert "Цель недоступна" not in current["value_proposition"]["text"]
        assert previous["value_proposition"] in build_strategy_choices(evidence, bound_offer=True)["value_proposition"]


@pytest.mark.parametrize("offer,need", [
    ("Абонемент в мастерскую по предварительной записи.", "планирующие занятия"),
    ("Практикум для начинающих с обратной связью.", "осваивающие новое направление"),
])
def test_positioning_statement_gives_a_reason_to_compare_without_claiming_superiority(offer, need):
    audience = f"Взрослые, {need}"
    evidence = choice_evidence(truth=offer, product=offer, audience=audience)
    evidence["evd_need"] = {"role": "customer_need", "text": need}
    row, = build_strategy_choices(evidence, prefer_specific=True, bound_offer=True)["positioning_statement"]
    assert "указанная возможность подходит для задачи аудитории" not in row["text"]
    assert row["text"].count(need) == 1
    assert f"«{offer}»" in row["text"] and "Гипотеза" in row["text"]
    assert "нынешн" in row["text"] and "услови" in row["text"]
    assert row["required_source_ids"] == sorted(evidence)
    assert row in build_strategy_choices(evidence, bound_offer=True)["positioning_statement"]


@pytest.mark.parametrize("offer", [
    "Проверка документов и консультация по результатам.",
    "Сопровождение поездок по предварительной записи.",
])
def test_unstated_need_uses_conditional_benefit_without_presuming_customer_task(offer):
    evidence = choice_evidence(truth=offer, product=offer, audience="Специалисты отделов закупок")
    choice, = build_strategy_choices(evidence, prefer_specific=True, bound_offer=True)["value_proposition"]
    assert "предложение может подойти для задачи" not in choice["text"]
    assert "Гипотеза" in choice["text"] and "попросить назвать задачу" in choice["text"]
    assert f"«{offer}»" in choice["text"] and choice["required_source_ids"] == sorted(evidence)
