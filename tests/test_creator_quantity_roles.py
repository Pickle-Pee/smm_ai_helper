"""Creator must ground the complete assertion, not a matching numeral."""
import pytest

from app.marketing_orchestrator.strategy import POST_VARIANT_COUNT, VISUAL_BRIEF
from app.module_execution.executors.rejections import executor_rejection
from app.module_registry import ModuleId
from tests.test_module_executors import ExecutorOutputError, FakeModel, dispatch, fact, request


def check(product, text, *, audience="Читатели", extra=(), brief=None, variants=None,
          field="body", reject=None, uncited=False):
    facts = (fact("product", product), fact("target_or_target_hypothesis", audience),
             fact("message", "Уточните детали"), fact("asset_format", "text_post"), *extra)
    if brief:
        facts += (fact(VISUAL_BRIEF, (brief, False)),)
    if variants:
        facts += (fact(POST_VARIANT_COUNT, len(variants)),)
    req = request(ModuleId.CREATOR, facts=facts, outputs=("visual_briefs",) if brief else None)

    def mutate(raw, data):
        if variants:
            raw["post"]["body"] = variants
        if brief:
            row = raw["outputs"][0]
            row["text"] = text
            if uncited:
                row["evidence_ids"] = [e["evidence_id"] for e in data["local_evidence"] if e["input_key"] == "product"]
        else:
            raw["post"][field] = text

    model = FakeModel(mutate)
    if reject:
        with pytest.raises(ExecutorOutputError) as caught:
            dispatch(req, model)
        assert executor_rejection(caught.value)["failed_rule"] == reject
    else:
        result = dispatch(req, model)
        assert text in (result.payload["outputs"][0]["text"] if brief else result.payload["post"][field])
    assert len(model.calls) == 1


NUMERIC = "numerical_support_required"
AGE = "Группа неполного дня для детей 3–5 лет. Пробный визит по записи."
FILM = "Выездная оцифровка семейных фотонегативов 35 мм с выдачей защищённой ссылки."
COURSE = "Четырёхнедельный курс SQL для начинающих аналитиков с домашними заданиями."
SCHEDULE = fact("geography", "Россия и Казахстан, занятия в 19:00 по Москве.")


@pytest.mark.parametrize("product,good,bad", [
    (AGE, "Ищете группу неполного дня для ребёнка 3–5 лет?", "Ищете группу неполного дня для ребёнка 3–6 лет?"),
    (AGE, "Группа неполного дня для детей 3–5 лет.", "Группа полного дня для детей 3–5 лет."),
    (FILM, "Оцифровка семейных фотонегативов 35 мм", "Оцифровка семейных фотонегативов 35 см"),
    (FILM, "В архиве хранятся фотонегативы 35 мм?", "Гарантируем 35 заказов."),
    (FILM, "Есть семейные фотонегативы 35 мм?", "Есть пластины 35 мм?"),
    (FILM, "Предлагаю выездную оцифровку семейных фотонегативов 35 мм с выдачей защищённой ссылки.",
     "Предлагаю выездную оцифровку семейных фотонегативов 35 мм с бесплатной доставкой."),
    ("В комплекте 4 предмета.", "В комплекте 4 предмета.", "Получите 4 подарка."),
    ("Начало 5 мая.", "Начало 5 мая.", "Осталось 5 дней."),
    ("Цена 250 ₽.", "Цена 250 ₽.", "Скидка 250 ₽."),
    ("Занятия с 1 по 5 мая.", "Занятия с 1 по 5 мая.", "Занятия с 1 по 5 июня."),
])
def test_offer_binding(product, good, bad):
    check(product, good)
    check(product, bad, reject=NUMERIC)
    check(product, good + " Гарантируем 5 продаж.", reject=NUMERIC)


@pytest.mark.parametrize("product,claim", [
    ("Группа неполного дня.", "Группа неполного дня для детей 3–5 лет."),
    ("Группа неполного дня для детей 3–5 лет только летом.", "Группа неполного дня для детей 3–5 лет."),
    ("Группа неполного дня для детей 3–5 лет. Только летом.", "Группа неполного дня для детей 3–5 лет."),
    ("Не принимаем фотонегативы 35 мм.", "Есть фотонегативы 35 мм?"),
    ("Оцифровка фотонегативов 35 мм только в мае.", "Оцифровка фотонегативов 35 мм"),
    ("Пробное занятие.", "Гарантируем 12 продаж."),
    ("Пробное занятие.", "Гипотеза: вы получите 12 продаж."),
    ("Пробное занятие.", "В наличии 12 мест."),
    ("Пробное занятие.", "Открыта запись на 4 недели."),
])
def test_targeting_and_internal_plans_never_become_public_terms(product, claim):
    check(product, claim, audience="Родители детей 3–5 лет.",
          extra=(fact("economics", "За прошлый месяц 12 продаж. В календаре 12 мест."),
                 fact("business_goal", "План на 4 недели.")), reject=NUMERIC)


@pytest.mark.parametrize("bad", [
    "Занятия проходят в 19:00 по местному времени.", "Вебинар в 19:00 по Москве.",
    "Занятия проходят в 19:30 по Москве.", "Курс рассчитан на пять недель.",
    "Гарантируем результат за четыре недели.", "Занятия в 19:00 по Москве; осталось 4 места.",
])
def test_class_clock_and_duration_are_independent(bad):
    check(COURSE, "Занятия проходят в 19:00 по московскому времени; курс рассчитан на четыре недели.",
          extra=(SCHEDULE,))
    check(COURSE, bad, extra=(SCHEDULE,), reject=NUMERIC)


@pytest.mark.parametrize("geo", [
    "Не проводить, занятия в 19:00 по Москве.", "Отмена, занятия в 19:00 по Москве.",
    "Поддержка в 19:00 по Москве.", "Отменены занятия в 19:00 по Москве.",
    "Занятия в 19:00 по Москве только по пятницам.", "Занятия в 19:00 по Москве, затем в 20:00.",
])
def test_clock_needs_class_and_zone(geo):
    check(COURSE, "Занятия проходят в 19:00 по Москве.", extra=(fact("geography", geo),), reject=NUMERIC)


def test_course_is_not_campaign():
    check("Курс SQL.", "Курс рассчитан на четыре недели.",
          extra=(fact("business_goal", "Набрать группу за четыре недели."),), reject=NUMERIC)


@pytest.mark.parametrize("good,bad", [
    ("Аудитория: «Покупатели 25–45 лет».", "Купить можно с 25 лет."),
    ("Аудитория: «Покупатели 25–45 лет».", "Аудитория: «Покупатели 25–46 лет»."),
    ("Формат: одна статичная карточка.", "Формат: две статичные карточки."),
])
def test_label_in_cited_private_brief_only(good, bad):
    args = dict(brief="Бриф на карточку креатива", audience="Покупатели 25–45 лет.")
    check("Одежда", good, **args)
    check("Одежда", bad, reject=NUMERIC, **args)
    check("Одежда", good, audience=args["audience"], reject=NUMERIC)
    if good.startswith("Аудитория"):
        check("Одежда", good, uncited=True, reject=NUMERIC, **args)


def test_visual_ratio_is_not_a_financial_ratio():
    check("Курс", "Формат 4:5.", brief="Бриф на баннер 4:5")
    check("Курс", "Изображение в формате 4:5.", brief="Бриф на баннер 4:5")
    check("Курс", "4:5 доход.", brief="Бриф на баннер 4:5", reject=NUMERIC)
    check("Курс", "Доход 4:5.", brief="Бриф на баннер 4:5", reject=NUMERIC)


def test_structural_headline_count_requires_a_matching_array():
    args = dict(field="headline", variants=["Загляните к нам.", "Приходите в гости."])
    check("Кофе", "Кофе — два варианта сообщения", **args)
    check("Кофе", "2 варианта сообщений:", **args)
    check("Кофе", "Two ad variants", **args)
    check("Кофе", "Кофе — три варианта сообщения", reject=NUMERIC, **args)
    check("Кофе", "Кофе — два варианта сообщения", field="headline", reject=NUMERIC)
    check("Кофе", "Кофе — два подарка", reject=NUMERIC, **args)


def test_variant_gate_identifies_a_leaked_internal_label_or_missing_time_first():
    check("Кофе", "Кофе", field="headline", audience="Клиенты 22–40 лет.",
          variants=["«Клиенты 22–40 лет» — загляните.", "Мы рядом."], reject="internal_audience_label")
    check("Кофе", "Кофе — два варианта сообщения", field="headline",
          extra=(fact("business_goal", "Рост числа чеков с 15:00 до 17:00."),),
          variants=["Загляните утром.", "Мы рядом."], reject="visit_window")


def test_private_brief_can_restate_only_the_complete_scoped_history():
    history = "Предыдущие 4 недели в этих городах: 40 заказов, 8 возвратов."
    args = dict(brief="Бриф на карточку креатива", extra=(fact("economics", "Бюджет 90000 ₽. " + history),))
    check("Одежда", history, **args)
    check("Одежда", history.replace(" в этих городах", ""), reject=NUMERIC, **args)
    check("Одежда", history, uncited=True, reject=NUMERIC, **args)
    check("Одежда", history, extra=args["extra"], reject=NUMERIC)


@pytest.mark.parametrize("offer", [
    "Предзаказ можно забрать", "Мы открыты", "Действует скидка", "Гарантируем доставку",
    "Бесплатный кофе", "Приходите за бесплатным кофе", "Выиграйте автомобиль",
])
def test_visit_goal_cannot_extend_availability(offer):
    args = dict(field="headline", extra=(fact("business_goal", "Рост числа чеков с 15:00 до 17:00."),))
    good = "Заходите с 15:00 до 17:00."
    check("Кофе", "Кофе", variants=[good, "Ждём вас с 15:00 до 17:00."], **args)
    check("Кофе", "Кофе", variants=[good, offer + " с 15:00 до 17:00."], reject=NUMERIC, **args)


def test_schedule_does_not_require_a_course_length():
    check("Курс SQL.", "Занятия проходят в 19:00 по Москве.", extra=(SCHEDULE,))
    check("Курс SQL.", "Курс рассчитан на 19 недель.", extra=(SCHEDULE,), reject=NUMERIC)
