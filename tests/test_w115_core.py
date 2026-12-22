"""Owner scope and observed rates at their public boundaries."""
import pytest

from app.marketing_tools.lead_funnel import LeadFunnelCalculator
from app.marketing_tools.observed_metrics import ObservationsNeeded
from tests.test_copilot_observed_metrics import calculate
from tests.test_w113_actions import action, check
from tests.test_w113_finance import chat


TOPIC = action("telegram", topics=["vk"])
CASES = [
    ("Предлагаю опубликовать в Telegram инструкцию по настройке рекламы в ВК.", [TOPIC], False),
    ("Анонсируем акцию в ВК завтра.", [], True),
    ("Разошлите анонс подписчикам ВК.", [], True),
    ("Подписчикам ВК разошлите анонс завтра.", [], True),
    ("Разошлите анонс подписчикам Telegram, но не подписчикам ВК.", [TOPIC], False),
    ("Не рассылайте анонс подписчикам ВК.", [], False),
    ("В ВК и Telegram разные форматы объявлений.", [], False),
    ("Анонсируем акцию в Telegram завтра.", [action("telegram")], False),
    ("Разошлите анонс подписчикам Telegram.", [action("telegram")], False),
    ("Опубликуйте в Telegram инструкцию по настройке рекламы и в ВК.", [TOPIC], True),
]


@pytest.mark.parametrize("structured", [False, True])
@pytest.mark.parametrize("text,actions,blocked", CASES, ids=[f"M{i}" for i in range(1, len(CASES)+1)])
def test_roles(text, actions, blocked, structured):
    check([text], actions, blocked, structured=structured)


START = "За неделю получено 140 заявок. "
END = " Посчитай итоговую конверсию."
VALID = [
    (START + "Из этих заявок ежедневно закрывали по 2 оплаты в течение всех семи дней." + END,
     "14/140 × 100 = 10%"),
    (START + "Из них ежедневно по 3 оплаты в течение всех 7 дней." + END, "21/140 × 100 = 15%"),
    ("За неделю потратили 14000 ₽. Ежедневно получали по 20 заявок в течение всех семи дней. "
     "Посчитай стоимость заявки.", "14000/140 = 100 ₽"),
    ("За неделю выручка 21000 ₽. Ежедневно по 3 заказа в течение всех семи дней. "
     "Посчитай средний чек.", "21000/21 = 1000 ₽"),
]
UNSAFE = [
    START + "Из них по 2 оплаты в течение всех семи дней." + END,
    "За неделю выручка 21000 ₽. По 3 заказа в течение всех семи дней. Посчитай средний чек.",
    "За неделю потратили 14000 ₽. По 20 заявок. Посчитай стоимость заявки.",
    START + "В журнале ежедневно по 2 оплаты в течение всех семи дней." + END,
    START + "Из этих заявок ежедневно по 2 оплаты в течение шести дней." + END,
    START + "Из этих заявок ежедневно по 2 оплаты за старые заказы." + END,
    START + "Ежедневно закрывали по 2 оплаты из другой когорты." + END,
    START + "Из этих заявок ежедневно по 2 оплаты и 3 возврата." + END,
    "За неделю расход 14000 ₽. Ежедневно по 20 заявок другого проекта. Посчитай стоимость заявки.",
    "За неделю выручка 21000 ₽. Ежедневно по 3 заказа за месяц. Посчитай средний чек.",
]


@pytest.mark.parametrize("text,expected", VALID, ids=["conversion", "digits", "cost", "aov"])
def test_periods(text, expected):
    assert expected in calculate(text)
    assert expected in chat(text)
    assert expected in chat(text, workspace=False)


@pytest.mark.parametrize("text", UNSAFE, ids=[f"U{i}" for i in range(len(UNSAFE))])
def test_unbound(text):
    with pytest.raises(ObservationsNeeded):
        LeadFunnelCalculator().calculate_message(text)
    assert "=" not in chat(text)
