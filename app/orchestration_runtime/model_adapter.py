"""Single-attempt module capability over the existing Responses transport."""
from app.config import settings
from app.llm.openai_text import chat
from app.model_generation_policy import ModuleOutputBudget, module_output_tokens


async def production_model_call(*, instruction: str, text: str, response_schema: dict,
                                output_budget: ModuleOutputBudget = ModuleOutputBudget.GENERIC) -> str:
    model = settings.DEFAULT_TEXT_MODEL_HARD
    reasoning_effort = None
    if model == "gpt-6-luna":
        if output_budget is ModuleOutputBudget.MARKET_ANALYSIS:
            reasoning_effort = settings.GPT6_LUNA_MARKET_REASONING_EFFORT
        elif output_budget is ModuleOutputBudget.POSITIONING_VERIFICATION:
            reasoning_effort = settings.GPT6_LUNA_POSITIONING_VERIFIER_REASONING_EFFORT
    raw, _usage = await chat(
        messages=[{"role": "system", "content": instruction}, {"role": "user", "content": text}],
        model=model,
        reasoning_effort=reasoning_effort,
        max_output_tokens=module_output_tokens(output_budget),
        output_budget=output_budget,
        response_format={"type": "json_schema", "name": "module_output", "strict": True,
                         "schema": response_schema},
        single_attempt=True,
    )
    # No parsing, repair, retries or persistence here. The executor fails closed.
    return raw
