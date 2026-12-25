"""Deterministic Russian presentation of the public HTTP contract, plain text only."""
import re

from app.copilot_topics import FUNNEL_FORMULAS, finding_heading, finding_status, funnel_value, human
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
    "market_research_source": "Для анализа рынка нет доступных данных. Повторите задачу и добавьте выдержку в формате Источник A: «место, период и текст наблюдения». Для замены ссылки начните /new и укажите роль новой ссылки кнопкой.",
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
BLOCKED_CONTEXT_MESSAGES = {
    "No cited external observation was accepted for the requested market research.":
        "По предоставленным источникам не удалось подтвердить наблюдение о рынке.",
}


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
    formula = FUNNEL_FORMULAS[value.formula]
    inputs = "\n".join(f"{labels[k]}: {funnel_value(v)}" for k, v in value.inputs.model_dump().items() if v is not None)
    outputs = "\n".join(f"{labels[k]}: {funnel_value(v)}" for k, v in value.outputs.model_dump().items() if v is not None)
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
    for item in value.findings:
        messages.append(f"{finding_heading(item.topic)}\n{item.text}\n"
                        f"{finding_status(item.kind, item.confidence)}")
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
