"""Independent fixtures for required answer content at the Case Mentor boundary."""
import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from app.marketing_copilot.mentor import CaseMentorService, context_packet, explanation
from app.marketing_copilot.mentor_contracts import MentorAnswer, MentorQuestion, MentorTurn
from app.services.requested_reply_format import RequestedReplyFormat
from tests.test_case_mentor import case


@pytest.mark.parametrize(("question", "inputs", "previous", "must_include", "must_omit"), [
    ("Какой бюджет рекламы?", ["Бюджет рекламы — 7 430 ₽ в квартал."], "",
     ["7 430 ₽ в квартал", "Вводные сохранённой стратегии"], []),
    ("Сколько заказов?", ["Получили 81 заказ при повторном открытии."], "",
     ["81 заказ", "при повторном открытии"], []),
    ("Какая цена настройки?", ["Цена настройки от 940 ₽ при предоплате."], "",
     ["от 940 ₽", "при предоплате"], []),
    ("Какая вместимость павильона?", ["Вместимость павильона до 63 гостей при открытой террасе."], "",
     ["до 63 гостей", "при открытой террасе"], []),
    ("Какова длительность стажировки?", ["Длительность стажировки 11 недель с включённой практикой."], "",
     ["11 недель", "с включённой практикой"], []),
    ("Сравни бюджет запуска и бюджет поддержки.", [
        "Бюджет запуска 710 ₽ на неделю.", "Бюджет поддержки 190 ₽ на месяц."], "",
     ["710 ₽ на неделю", "190 ₽ на месяц"], []),
    ("Сравни вместимость автобуса и вместимость катера.", ["Вместимость автобуса 28 человек."], "",
     ["28 человек", "не удалось подтвердить", "вместимость катера"], []),
    ("Какая цена билета в предыдущем сообщении?", [], "Цена билета — 310 ₽ до конца июня.",
     ["310 ₽ до конца июня", "Из вашего предыдущего запроса"], []),
    ("Какой бюджет обучения в сохранённой стратегии?", ["Бюджет обучения — 3200 ₽ в семестр."], "",
     ["3200 ₽ в семестр", "Вводные сохранённой стратегии"], []),
    ("Какая стоимость продажи?", ["Стоимость заявки 98 ₽.", "Стоимость продажи 720 ₽."], "",
     ["720 ₽"], ["98 ₽"]),
    ("Какая цена ремонта в ноябре?", ["Цена ремонта в ноябре 920 ₽.", "Цена ремонта в ноябре 980 ₽."], "",
     ["920 ₽", "980 ₽", "Уточните"], []),
    ("Допустим, бюджет равен 1070 ₽. Можно ли запустить пилот?", [], "",
     ["Проверьте условия"], ["1070", "Вводные"]),
    ("Какой бюджет аренды? Ответь одним предложением.", ["Бюджет аренды — 4180 ₽ в месяц."], "",
     ["4180 ₽ в месяц"], []),
    ("Какая цена доставки? Ответь только таблицей.", ["Цена доставки 480 ₽ в пределах зоны."], "",
     ["480 ₽", "в пределах зоны", "| Источник | Свидетельство |"], []),
    ("Какая вместимость?", ["Вместимость до 17 слушателей.", "Цена услуги 390 ₽."], "",
     ["до 17 слушателей"], ["390 ₽"]),
    ("Какой бюджет? Ответь только списком.", ["Бюджет 32 ₽.", "Бюджет 94 ₽."], "",
     ["- Вводные", "32 ₽", "94 ₽"], []),
    ("Какой бюджет на март и цена доставки?", [
        "Бюджет на март 1200 ₽.", "Бюджет на апрель 8800 ₽.", "Цена доставки в июле 21 ₽."], "",
     ["на март 1200 ₽", "в июле 21 ₽"], ["8800 ₽"]),
    ("Какая цена услуги? Ответь до 2 слов.", ["Цена услуги от 14 ₽ в июле до отмены акции."], "",
     ["14 ₽ в июле до отмены акции", "не помещается"], []),
    ("Есть запись: дилер принимает заказы от 61 пакета. Обнови сравнение.", [], "",
     ["от 61 пакета", "Из вашего запроса"], ["Обнови сравнение"]),
    ("Дилер принимает заказы от 61 пакета. Обнови сравнение и посоветуй, как выбрать.", [], "",
     ["от 61 пакета", "Проверьте условия"], []),
    ("Кооператив А принимает заказы от 61 пакета при наличии сырья, а по кооперативу Б известен только регион. "
     "Ответь одним предложением.", [], "",
     ["61 пакета", "при наличии сырья", "известен только регион"], []),
    ("Архив предлагает 73 листа без подтверждённых условий. Ответь одним предложением.", [], "",
     ["73 листа", "Проверьте условия", "без подтверждённых условий"], []),
    ("Какая цена услуги? Дай один совет.", ["Цена услуги 31 ₽."], "",
     ["31 ₽", "Проверьте условия"], []),
    ("Какая цена услуги?", ["Цена услуги не указана, поступило 12 заявок."], "",
     ["не удалось подтвердить", "цена услуги"], ["12 заявок"]),
    ("Какая цена билета в предыдущем сообщении?", ["Цена билета — 210 ₽."], "Цена билета — 310 ₽.",
     ["310 ₽"], ["210 ₽"]),
])
def test_required_coverage_with_provider_returning_no_evidence(question, inputs, previous, must_include, must_omit):
    run_id = "a" * 64
    plan, saved = case()
    turns = [MentorTurn(request_key="prior", question=previous, answer=MentorAnswer(
        run_id=run_id, question=previous, focus="evidence", paragraphs=["Сохранён ответ."]))] if previous else []
    packet = context_packet(explanation(run_id, plan, saved), turns, [], question, reported_inputs=inputs)
    model = AsyncMock(return_value=json.dumps({
        "focus": "evidence", "blocks": [{"text": "Проверьте условия.", "evidence_id": None}],
    }))
    service = CaseMentorService(None, None, model_call=model, structured_grounding=True)
    service._claim_question = AsyncMock(return_value=(packet, None))
    service._finish_question = AsyncMock()
    answer = asyncio.run(service.question(7, run_id, MentorQuestion(request_key="new", question=question)))
    result = "\n".join(answer.paragraphs)
    assert all(value in result for value in must_include), result
    assert all(value not in result for value in must_omit), result
    shape = RequestedReplyFormat.from_text(question)
    if shape is not None and "не помещается" not in must_include:
        assert shape.accepts(result)
    if "Проверьте условия" in must_include:
        model.assert_awaited_once()
        request_schema = model.await_args.kwargs["response_schema"]
        wire_packet = json.loads(model.await_args.kwargs["text"])
        if wire_packet.get("required_quantity_evidence"):
            assert request_schema["$defs"]["AnswerBlock"]["properties"]["evidence_id"] == {"type": "null"}
    else:
        model.assert_not_awaited()
    service._finish_question.assert_awaited_once()
    assert service._finish_question.await_args.args[-1] == answer


@pytest.mark.parametrize("report,followup,required", [
    ("В следующем месяце доступны только 12 окон.", "Что сократить и как изменить KPI?", True),
    ("За неделю пришло 8 однотипных вопросов о делегировании.", "Что можно опубликовать?", True),
    ("Осталось 17 мест при подтверждении расписания.", "Как пересмотреть план набора?", True),
    ("Представьте вариант, в котором осталось 17 мест.", "Как пересмотреть план набора?", False),
])
def test_current_numeric_report_is_kept_with_formatted_advice(report, followup, required):
    question = f"{report} {followup} Ответь одним предложением, без пояснений."
    plan, saved = case()
    run_id = "a" * 64
    packet = context_packet(explanation(run_id, plan, saved), [], [], question,
                            reported_inputs=["В старом плане было 99 мест."])
    model = AsyncMock(return_value=json.dumps({
        "focus": "verification", "blocks": [{"text": "Пересмотрите объём привлечения.", "evidence_id": None}],
    }))
    service = CaseMentorService(None, None, model_call=model, structured_grounding=True)
    service._claim_question = AsyncMock(return_value=(packet, None))
    service._finish_question = AsyncMock()
    answer = asyncio.run(service.question(7, run_id, MentorQuestion(request_key="advice", question=question)))
    rendered, = answer.paragraphs
    assert RequestedReplyFormat.from_text(question).accepts(rendered)
    assert (report.removesuffix(".") in rendered) == required
    assert ("Из вашего запроса" in rendered) == required
    assert followup not in rendered and "99 мест" not in rendered
    assert bool(json.loads(model.await_args.kwargs["text"]).get("required_quantity_evidence")) == required
    if required:
        instruction = model.await_args.kwargs["instruction"]
        assert "evidence selection rules apply only when required_quantity_evidence" in instruction
        assert "evidence_id null in every block" in instruction
    model.assert_awaited_once()


def test_required_source_survives_provider_catalog_limit():
    from app.marketing_copilot.mentor import structured_quantity_check
    from app.marketing_copilot.mentor_coverage import prepare_evidence

    packet = {
        "run_id": "a" * 64, "current_question": "Какая цена абонемента?",
        "reported_inputs": [f"Регистрация номер {value}." for value in range(25)],
        "dialogue": [{"user": "Цена абонемента — 320 ₽ за сеанс."}], "feedback": [],
    }
    catalog, coverage = prepare_evidence(packet, None, quantity_check=structured_quantity_check)
    key, = coverage.required
    assert list(catalog) == [key]
    assert catalog[key].text == "Цена абонемента — 320 ₽ за сеанс."


@pytest.mark.parametrize("report,followup,required", [
    ("На складе 32 детали.", "Как обновить описание и что спросить у покупателя?", True),
    ("Осталось 7 слотов при подтверждении расписания.", "Что изменить в плане?", True),
    ("We received 15 messages.", "How should we update the offer?", True),
    ("Допустим, доступно 16 мест.", "Как изменить план?", False),
    ("Доступно 12 мест.", "Какой бюджет указан в сохранённой стратегии?", False),
    ("Свободно 18 мест.", "Что изменить в плане и какой бюджет указан в профиле?", False),
    ("Есть 3 записи.", "Что изменить с учётом бюджета из сохранённой стратегии? Ответь одним предложением.", False),
    ("Есть 22 места.", "Что делать, если придут 50 человек?", False),
    ("Всего 10 заказов.", "Как изменить план? Бюджет пока неизвестен.", False),
])
def test_unformatted_advice_binds_the_complete_report_without_swallowing_other_questions(report, followup, required):
    from app.marketing_copilot.mentor import structured_quantity_check
    from app.marketing_copilot.mentor_coverage import prepare_evidence

    question = f"{report} {followup}"
    packet = {
        "run_id": "a" * 64, "current_question": question,
        "reported_inputs": ["Бюджет 500 рублей."], "dialogue": [], "feedback": [],
    }
    shape = RequestedReplyFormat.from_text(question)
    catalog, coverage = prepare_evidence(packet, shape, quantity_check=structured_quantity_check)
    if required:
        assert coverage is not None and not coverage.factual_lookup
        key, = coverage.required
        assert catalog[key].text == report
        assert coverage.render(catalog, None, prose=["Проверьте условия."]) == [
            "Проверьте условия.", f"Из вашего запроса: «{report}»",
        ]
    else:
        assert coverage is None
        assert any("500 ₽" in item.text for item in catalog.values())
