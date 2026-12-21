from __future__ import annotations

import re


INTENT_KEYWORDS = {
    "content": ["контент", r"\bпост(?:ы|а|ов|у|ом|е|ах|ам|ами)?\b", "план", "текст", "рубрика", "сторис"],
    "strategy": ["стратег", "ворон", "позиционир", "целевая", "цели"],
    "audit": ["аудит", "разбор", "провер", "оценка"],
    "ads": ["реклама", "таргет", r"\bads\b", "продвижение", "объявления"],
    "analysis": ["аналит", "метрик", "отчет", "данные", "рост", "падение"],
    "image": ["картин", "баннер", "изображен", "постер", "обложк", "сгенерируй визуал", "сделай креатив"]
}


def detect_intent(text: str) -> str:
    lowered = text.lower()
    for intent, keywords in INTENT_KEYWORDS.items():
        if any(re.search(word, lowered) for word in keywords):
            return intent
    return "other"
