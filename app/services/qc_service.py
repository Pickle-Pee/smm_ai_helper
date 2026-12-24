from __future__ import annotations

from typing import List

from app.agents.utils import safe_json_parse
from app.config import settings
from app.llm.spend_journal import stage
from app.llm.openai_text import chat as openai_chat


class QCService:
    """Checks generated task results and returns concrete revision issues."""

    async def find_issues(self, task_description: str, content: str) -> List[str]:
        prompt = f"""
Ты — QC редактор. Проверь ответ и верни строго JSON:
{{"status": "ok|revise", "issues": ["..."]}}

Правила:
- issues: только конкретные замечания (что исправить), максимум 6
- если всё ок — status="ok" и issues=[]
- обращай внимание на: абстрактные формулировки, отсутствие конкретных шагов/примеров, лишняя вода

Задача: {task_description}
Ответ: {content}
""".strip()

        messages = [
            {"role": "system", "content": "Ты — строгий QC. Только JSON."},
            {"role": "user", "content": prompt},
        ]

        with stage("qc"):
            content_resp, _usage = await openai_chat(
                messages=messages,
                model=settings.DEFAULT_TEXT_MODEL_LIGHT,
                temperature=None,
                max_output_tokens=1500,
                response_format={"type": "json_object"},
            )

        data = safe_json_parse(content_resp)
        if data.get("status") == "revise":
            issues = data.get("issues") or []
            if isinstance(issues, list):
                return [str(item) for item in issues[:6]]
        return []
