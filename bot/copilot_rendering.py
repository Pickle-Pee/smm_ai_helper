"""Deterministic Russian presentation of the public HTTP contract, plain text only."""
import re

from bot import copilot_contracts as dto

STRATEGY_NOTICE = ("Стратегические выводы ниже — рабочие гипотезы и рекомендации; "
                   "спрос, причины отказа и эффективность каналов требуют проверки.")

SECTIONS = {
    "strategic_diagnosis": "Стратегический диагноз",
    "main_growth_constraint": "Главное ограничение роста",
    "strategic_priorities": "Стратегические приоритеты",
    "trade_offs": "Компромиссы",
    "resource_priorities": "Приоритеты ресурсов",
    "strategic_bets": "Стратегические ставки",
    "roadmap": "План действий",
    "risks": "Риски",
    "decision_triggers": "Условия пересмотра решений",
}
FIELDS = {
    "business_goal": "Какого бизнес-результата вы хотите достичь?",
    "product": "Какой у вас продукт или услуга?",
    "product_or_category": "Какой продукт или категорию исследуем?",
    "target_or_target_hypothesis": "Кто ваша целевая аудитория?",
    "target_segment": "Какой сегмент аудитории исследуем?",
    "target": "Кто ваша целевая аудитория?",
    "customer_job_or_need": "Какую задачу или потребность клиента решает продукт?",
    "relevant_alternative": "Чем клиент пользуется вместо вашего продукта?",
    "product_truth": "Какие свойства продукта вы можете подтвердить?",
    "existing_proof": "Какие есть подтверждения: результаты, отзывы, исследования?",
    "geographic_scope": "В какой стране или регионе работает бизнес?",
    "geography": "В какой стране или регионе работает бизнес?",
    "economics": "Какие известны выручка, затраты и маржинальность?",
    "message": "Какую главную мысль должен передать пост?",
    "tone": "Какой тон общения использовать?",
    "competitor_or_category_scope": "Пришлите ссылку на конкурента и укажите её роль кнопкой.",
    "one_competitor_url": "Выберите одного конкурента и повторите запрос с одной из отмеченных ссылок. Для другой ссылки начните /new.",
    "up_to_three_valid_competitor_urls": "Пришлите до трёх ссылок на конкурентов и укажите их роли кнопками.",
    "external_research_source": "Пришлите ссылку на конкурента или источник о рынке и выберите её роль кнопкой.",
    "market_research_source": "Пришлите источник о рынке и выберите его роль кнопкой.",
    "positive_denominator": "Деление на ноль невозможно. Укажите ненулевое исходное количество.",
    "conversion_base": "Укажите два этапа одной группы в формате «сколько перешло из скольких», например «Конверсия: 3 из 20».",
    "cohort_counts": "Укажите точные числа для каждого этапа и периода отдельно, без диапазонов.",
    "original_text": "Пришлите исходный текст вместе с пожеланиями к правке.",
    "observed_count": "Повторите запрос с расходами, валютой и числом лидов или других целевых действий за тот же период.",
    "observed_spend": "Повторите запрос с суммой расходов, валютой и числом целевых действий за один период.",
    "budget": "Какой бюджет?",
    "cpl": "Какова стоимость одного лида?",
    "cpc": "Какова стоимость одного клика?",
    "traffic": "Сколько посещений?",
    "conversion_rate_percent": "Какова конверсия в процентах?",
    "required_leads": "Сколько лидов нужно получить?",
}
ALIASES = {"target_or_target_hypothesis": "target", "target_segment": "target",
           "product_or_category": "product", "geographic_scope": "geography"}
TOPICS = dict(zip(
    "competitor_set direct_competitors indirect_competitors substitutes observable_positioning offers proof strengths weaknesses patterns contradictions market_gaps differentiation_hypotheses category frame_of_reference target demand_context JTBD_frame value_proposition differentiation points_of_parity points_of_difference RTB positioning_statement USP_directions offer message_hierarchy claim_risks validation_plan market_definition category_structure market_size_if_supported demand_drivers demand_barriers segments segment_attractiveness JTBD CEP alternatives audience_findings market_opportunities white_spaces research_gaps".split(),
    ["Конкуренты", "Прямые конкуренты", "Косвенные конкуренты", "Заменители", "Наблюдаемое позиционирование", "Предложения", "Подтверждения", "Сильные стороны", "Слабые стороны", "Закономерности", "Противоречия", "Пробелы рынка", "Гипотезы отличий", "Категория", "Контекст выбора", "Аудитория", "Контекст спроса", "Задача клиента", "Ценность", "Отличия", "Общие черты", "Отличительные черты", "Основания доверия", "Позиционирование", "Направления УТП", "Предложение", "Иерархия сообщений", "Риски утверждений", "План проверки", "Определение рынка", "Структура категории", "Оценка размера рынка", "Драйверы спроса", "Барьеры спроса", "Сегменты", "Привлекательность сегментов", "Задачи клиентов", "Ситуации покупки", "Альтернативы", "Наблюдения об аудитории", "Возможности рынка", "Свободные ниши", "Пробелы исследования"], strict=True))
BLOCKED_CONTEXT_MESSAGES = {
    "No cited external observation was accepted for the requested market research.":
        "По предоставленным источникам не удалось подтвердить наблюдение о рынке.",
}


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
    "All monetary inputs use the same caller-selected currency; no currency conversion or fees.": "Все суммы в одной валюте; обмен валют и комиссии не учитываются.",
    "Constant supplied unit costs and conversion rate; 34 significant decimal digits, fractional expected counts, no rounding to people.": "Стоимость и конверсия считаются постоянными. Результат — ожидаемое число, без округления до целых людей.",
    "Strategic synthesis of supplied context only; missing market or economics evidence cannot support factual market, profitability or affordability claims.": "Стратегия построена только на предоставленных сведениях: без данных о рынке и экономике выводы о рынке, прибыльности и доступности ресурсов не делаются.",
    "Economics absent: profitability, budget affordability and unit economics are unknown; resource priorities are qualitative.": "Данных об экономике нет: прибыльность, достаточность бюджета и юнит-экономика неизвестны; приоритеты ресурсов указаны качественно.",
    "Experiment designs are hypotheses, not forecasts; missing baseline, population, economics and resource inputs prevent formal sizing or causal conclusions.": "Эксперименты — гипотезы, а не прогнозы: без исходных показателей, размера аудитории, экономики и ресурсов нельзя рассчитать объём проверки или делать выводы о причинах.",
}


def human(text):
    return TRANSLATIONS.get(text, text)


def bullets(values):
    return "\n".join("• " + human(value) for value in dict.fromkeys(values))


def limits(values):
    return ["⚠ Ограничения\n" + bullets(values)] if values else []


def calculation(value: dto.Calculation | dto.ObservedCalculation) -> list[str]:
    if isinstance(value, dto.ObservedCalculation):
        if value.table:
            rows = ["Показатель | Расчёт", "--- | ---"]
            rows.extend(f"{label} | {answer}" for label, answer in value.outputs.items())
        else:
            rows = [f"{label}: {answer}" for label, answer in value.outputs.items()]
        return ["\n".join(rows)]
    labels = dict(budget="Бюджет", cpc="Стоимость клика", cpl="Стоимость лида", traffic="Посещения",
        conversion_rate_percent="Конверсия, %", required_leads="Нужно лидов", clicks="Клики", leads="Лиды",
        required_traffic="Нужное число посещений", required_budget="Нужный бюджет")
    formula = {"budget/cpl": "Бюджет делим на стоимость лида.",
        "budget/cpc*rate": "Бюджет делим на стоимость клика и умножаем на конверсию / 100.",
        "traffic*rate": "Число посещений умножаем на конверсию / 100.",
        "required_leads/rate": "Нужное число лидов делим на конверсию / 100.",
        "required_leads*cpl": "Нужное число лидов умножаем на стоимость лида."}[value.formula]
    inputs = "\n".join(f"{labels[k]}: {v}" for k, v in value.inputs.model_dump().items() if v is not None)
    outputs = "\n".join(f"{labels[k]}: {v}" for k, v in value.outputs.model_dump().items() if v is not None)
    return [f"Расчёт\n{inputs}\n\n{formula}\n\nРезультат\n{outputs}"] + (
        ["Допущения\n" + bullets(value.assumptions)] if value.assumptions else [])


def module(value: dto.Post | dto.Findings) -> list[str]:
    if isinstance(value, dto.Post):
        cta_text = value.cta.strip()
        ending = cta_text.rstrip(" .!?…")
        if ending and re.search(rf"(?<!\w){re.escape(ending)}[ .!?…]*$", value.body, re.I):
            cta_text = ""
        if not value.limitations:
            return ["\n".join(part for part in (value.headline, value.body, cta_text) if part.strip())]
        cta = ["Призыв к действию\n" + cta_text] if cta_text else []
        return [value.headline, value.body, *cta] + limits(value.limitations)
    messages = [{"competitor_analysis": "Анализ конкурента", "market_analysis": "Анализ рынка",
                 "positioning": "Позиционирование"}[value.kind]]
    kinds = {"OBSERVATION": "Наблюдение", "INFERENCE": "Вывод", "HYPOTHESIS": "Гипотеза", "RECOMMENDATION": "Рекомендация"}
    confidence = {"UNKNOWN": "уверенность не оценена", "LOW": "низкая уверенность", "MEDIUM": "средняя уверенность", "HIGH": "высокая уверенность"}
    for item in value.findings:
        messages.append(f"{TOPICS.get(item.topic, 'Вывод исследования')}\n{item.text}\n"
                        f"{kinds[item.kind]}, {confidence[item.confidence]}.")
    if value.sources:
        messages.append("Источники\n" + bullets([human(s.label) + (f"\n{s.url}" if s.url else "") for s in value.sources]))
    return messages + limits(value.limitations)


def run(value: dto.RunResponse) -> list[str]:
    if value.status == dto.RunStatus.QUEUED:
        return ["Запрос поставлен в работу."]
    if value.status == dto.RunStatus.RUNNING:
        return ["Стратегия собирается."]
    if value.status == dto.RunStatus.FAILED:
        if value.failure and value.failure.code == "result_unavailable":
            return [
                "Не удалось завершить запрос.",
                "Начните новый запрос: /new",
                f"Если ошибка повторяется, передайте поддержке ID запуска:\n{value.run_id}",
            ]
        return ["Не удалось завершить запрос. Начните новый запрос: /new"]
    if value.status == dto.RunStatus.BLOCKED:
        if value.failure and value.failure.code == "context_required":
            return [
                "Нужно уточнить запрос.",
                BLOCKED_CONTEXT_MESSAGES.get(
                    value.failure.message, "Нужны дополнительные сведения или доступный источник.",
                ),
                "Проверьте сведения и источники, затем начните новый запрос: /new",
            ]
        return ["Нужно уточнить запрос. Начните новый запрос: /new"]
    if value.status == dto.RunStatus.COMPLETED_WITH_LIMITATIONS:
        messages = ["Результат готов с ограничениями."]
    else:
        messages = ["Стратегия готова." if value.strategy else "Результат готов."]
    if value.strategy:
        messages[0] += "\n\n" + STRATEGY_NOTICE
        for key, label in SECTIONS.items():
            section = getattr(value.strategy, key)
            context = "\n" + bullets(section.numeric_context) if section.numeric_context else ""
            messages.append(f"{label}\n{section.text}\n{bullets(section.items)}{context}")
    if value.strategy and value.strategy.funnel_report:
        messages.append("Расчёт по воронке\n" + bullets(value.strategy.funnel_report))
    if value.experiments:
        messages.append("Эксперименты — отдельный план проверки гипотез")
        for experiment in value.experiments.designs:
            messages.append(f"Гипотеза: {experiment.hypothesis}\nМетрика: {experiment.target_metric}\n"
                f"Изменение: {experiment.intervention}\nОжидаемый сигнал: {experiment.expected_signal}\n"
                f"Условие неудачи: {experiment.failure_condition}\n"
                f"Нужные данные:\n{bullets(experiment.minimum_required_inputs)}\n"
                f"Ограничения запроса:\n{bullets(experiment.time_resource_constraints)}")
    for detail in value.details:
        messages.extend(module(detail))
    coverage = value.evidence_coverage
    if coverage:
        messages.append(f"Исследование: {coverage.competitors_accepted} из {coverage.competitors_supplied} конкурентов обработаны.")
    all_limits = [*value.limitations, *(value.strategy.limitations if value.strategy else []),
        *(value.experiments.limitations if value.experiments else []), *(coverage.limitations if coverage else [])]
    if value.status == dto.RunStatus.COMPLETED_WITH_LIMITATIONS and not all_limits:
        all_limits.append("Часть исследования недоступна. Учитывайте это при принятии решений.")
    return messages + limits(all_limits)
