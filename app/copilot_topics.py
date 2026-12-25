"""Shared Russian labels for structured Copilot results."""
from decimal import Decimal
import re

TOPICS = dict(zip(
    "competitor_set direct_competitors indirect_competitors substitutes observable_positioning offers proof strengths weaknesses patterns contradictions market_gaps differentiation_hypotheses category frame_of_reference target demand_context JTBD_frame value_proposition differentiation points_of_parity points_of_difference RTB positioning_statement USP_directions offer message_hierarchy claim_risks validation_plan market_definition category_structure market_size_if_supported demand_drivers demand_barriers segments segment_attractiveness JTBD CEP alternatives audience_findings market_opportunities white_spaces research_gaps".split(),
    ["Конкуренты", "Прямые конкуренты", "Косвенные конкуренты", "Заменители", "Наблюдаемое позиционирование", "Предложения", "Подтверждения", "Сильные стороны", "Слабые стороны", "Закономерности", "Противоречия", "Пробелы рынка", "Гипотезы отличий", "Категория", "Контекст выбора", "Аудитория", "Контекст спроса", "Задача клиента", "Ценность", "Отличия", "Общие черты", "Отличительные черты", "Основания доверия", "Позиционирование", "Направления УТП", "Предложение", "Иерархия сообщений", "Риски утверждений", "План проверки", "Определение рынка", "Структура категории", "Оценка размера рынка", "Драйверы спроса", "Барьеры спроса", "Сегменты", "Привлекательность сегментов", "Задачи клиентов", "Ситуации покупки", "Альтернативы", "Наблюдения об аудитории", "Возможности рынка", "Свободные ниши", "Пробелы исследования"], strict=True))


def finding_heading(topic: str) -> str:
    return TOPICS.get(topic, "Вывод исследования")


FUNNEL_FORMULAS = {
    "budget/cpl": "Бюджет делим на стоимость лида.",
    "budget/cpc*rate": "Бюджет делим на стоимость клика и умножаем на (конверсия в процентах / 100).",
    "traffic*rate": "Число посещений умножаем на (конверсия в процентах / 100).",
    "required_leads/rate": "Нужное число лидов делим на (конверсия в процентах / 100).",
    "required_leads*cpl": "Нужное число лидов умножаем на стоимость лида.",
}

FUNNEL_ASSUMPTIONS = {
    "All monetary inputs use the same caller-selected currency; no currency conversion or fees.": "Все суммы в одной валюте; обмен валют и комиссии не учитываются.",
    "Constant supplied unit costs and conversion rate; 34 significant decimal digits, fractional expected counts, no rounding to people.": "Стоимость и конверсия считаются постоянными. Результат — ожидаемое число, без округления до целых людей.",
}


def funnel_value(value: str) -> str:
    """Expand only bounded scientific notation emitted by the calculator."""
    if re.fullmatch(r"-?[0-9]+(?:\.[0-9]+)?E[+-][0-9]{1,2}", value):
        return format(Decimal(value), "f")
    return value


TRANSLATIONS = {
    "customer_job_or_need was not supplied; customer job and demand context are hypotheses requiring validation.":
        "Задача клиента не указана. Предположения о потребности и ситуации спроса нужно проверить.",
    "relevant_alternative was not supplied; category, frame of reference and points of parity are hypotheses requiring validation.":
        "Альтернатива не указана. Категорию, критерии сравнения и общие свойства предложений нужно проверить.",
    "Positioning uses supplied product truth and optional predecessor claims; uniqueness and customer response require validation.":
        "Позиционирование основано на предоставленных сведениях. Уникальность и реакцию клиентов нужно проверить.",
    "Validate working strategic hypotheses before treating them as confirmed conclusions.":
        "Проверьте рабочие гипотезы стратегии, прежде чем делать выводы.",
    "One or more roadmap weeks are missing the requested measurable checkpoint.":
        "Для части недель не указано, как измерить результат.",
    "Additional context or an accessible source is required.": "Нужны дополнительные сведения или доступный источник.",
    "Review the supplied context and sources, then submit a new request key.": "Проверьте сведения и источники, затем начните новый запрос: /new",
    "Market research was not supplied.": "Источники исследования рынка не предоставлены.",
    "Competitor research was not supplied.": "Источники исследования конкурентов не предоставлены.",
    "Text post and creative hypotheses only; no image/video generation, platform-current compliance or performance validation.": "Доступны только текстовый пост и креативные гипотезы; генерация изображений и видео, проверка актуальных требований платформ и оценка эффективности не выполняются.",
    "Only one competitor was analyzed.": "Проанализирован только один конкурент.",
    "Economics are unavailable; profitability and affordability remain unknown.": "Данных об экономике нет: прибыльность и доступность ресурсов не оценены.",
    "One competitor analysis is unavailable.": "Анализ одного из конкурентов недоступен.",
    "Market research is unavailable.": "Исследование рынка недоступно.",
    "Experiments are unavailable.": "Эксперименты не сформированы: план экспериментов не получен или не прошёл автоматическую проверку, поэтому не показывается. Остальные результаты выше проверены и сохранены; для плана экспериментов можно отправить новый запрос.",
    "Experiments are temporarily disabled.": "План экспериментов временно не формируется: эта часть отключена на время доработки. Позиционирование и стратегия сформированы как обычно.",
    "An optional result is unavailable.": "Один из дополнительных результатов недоступен.",
    "Evidence coverage is limited.": "Исследование охватывает не все источники.",
    "The requested qualified lead definition is missing.": "В результате нет запрошенного определения квалифицированной заявки.",
    "Public page; published assertions are not independently verified": "Публичная страница; её утверждения независимо не проверены",
    "Supplied business context; not independently verified": "Предоставленные сведения о бизнесе; независимо не проверены",
    "Caller-supplied source excerpt; not independently verified": "Предоставленная выдержка из источника; независимо не проверена",
    **FUNNEL_ASSUMPTIONS,
    "Strategic synthesis of supplied context only; missing market or economics evidence cannot support factual market, profitability or affordability claims.": "Стратегия построена только на предоставленных сведениях: без данных о рынке и экономике выводы о рынке, прибыльности и доступности ресурсов не делаются.",
    "Economics absent: profitability, budget affordability and unit economics are unknown; resource priorities are qualitative.": "Данных об экономике нет: прибыльность, достаточность бюджета и юнит-экономика неизвестны; приоритеты ресурсов указаны качественно.",
    "Experiment designs are hypotheses, not forecasts; missing baseline, population, economics and resource inputs prevent formal sizing or causal conclusions.": "Эксперименты — гипотезы, а не прогнозы: без исходных показателей, размера аудитории, экономики и ресурсов нельзя рассчитать объём проверки или делать выводы о причинах.",
}


def human(text):
    return TRANSLATIONS.get(text, text)


def finding_status(kind, level):
    kinds = {"OBSERVATION": "Наблюдение", "INFERENCE": "Вывод", "HYPOTHESIS": "Гипотеза", "RECOMMENDATION": "Рекомендация"}
    confidence = {"UNKNOWN": "уверенность не оценена", "LOW": "низкая уверенность", "MEDIUM": "средняя уверенность", "HIGH": "высокая уверенность"}
    return f"{kinds[kind]}, {confidence[level]}."
