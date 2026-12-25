"""Shared Russian headings for structured Copilot findings."""

TOPICS = dict(zip(
    "competitor_set direct_competitors indirect_competitors substitutes observable_positioning offers proof strengths weaknesses patterns contradictions market_gaps differentiation_hypotheses category frame_of_reference target demand_context JTBD_frame value_proposition differentiation points_of_parity points_of_difference RTB positioning_statement USP_directions offer message_hierarchy claim_risks validation_plan market_definition category_structure market_size_if_supported demand_drivers demand_barriers segments segment_attractiveness JTBD CEP alternatives audience_findings market_opportunities white_spaces research_gaps".split(),
    ["Конкуренты", "Прямые конкуренты", "Косвенные конкуренты", "Заменители", "Наблюдаемое позиционирование", "Предложения", "Подтверждения", "Сильные стороны", "Слабые стороны", "Закономерности", "Противоречия", "Пробелы рынка", "Гипотезы отличий", "Категория", "Контекст выбора", "Аудитория", "Контекст спроса", "Задача клиента", "Ценность", "Отличия", "Общие черты", "Отличительные черты", "Основания доверия", "Позиционирование", "Направления УТП", "Предложение", "Иерархия сообщений", "Риски утверждений", "План проверки", "Определение рынка", "Структура категории", "Оценка размера рынка", "Драйверы спроса", "Барьеры спроса", "Сегменты", "Привлекательность сегментов", "Задачи клиентов", "Ситуации покупки", "Альтернативы", "Наблюдения об аудитории", "Возможности рынка", "Свободные ниши", "Пробелы исследования"], strict=True))



def finding_heading(topic: str) -> str:
    return TOPICS.get(topic, "Вывод исследования")
