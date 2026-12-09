"""Requested market research must deliver an attributable external observation."""
import asyncio
from dataclasses import replace
from types import SimpleNamespace
import uuid
from unittest.mock import AsyncMock

import pytest

from app.marketing_copilot.api_contracts import RunStatus
from app.marketing_copilot.run_reader import GraphRunReader
from app.marketing_orchestrator.strategy import SCENARIO
from app.models import JobStatus, User
from app.module_execution.executors import build_module_executor_registry
from app.module_registry import ModuleRegistry
from app.orchestration_runtime import PlanCompiler
from app.orchestration_runtime.service import GraphExecutionService
from tests.postgresql_support import mvp_database
from tests.test_graph_postgresql import cleanup, state
from tests.test_module_executors import analyzer, fact
from tests.test_strategy_builder import StrategyModel, strategy_context, strategy_plan
from tests.test_strategy_builder_postgresql import execute_node


@pytest.mark.parametrize(("sources", "model_observation", "accepted"), [
    (("ok",), True, True),
    (("ok", "ok"), True, True),
    (("empty", "ok"), True, True),
    (("down", "empty"), True, False),
    (("ok",), False, False),
    (("ok", "ok"), "unrelated", False),
    (("excerpt",), True, True),
    (("multiline",), True, True),
    (("long_page",), True, True),
])
def test_required_market_observation(mvp_database, sources, model_observation, accepted):
    async def exercise():
        urls = tuple(f"https://source-{i}.example/research" for i in range(len(sources)))
        modes = dict(zip(urls, sources))
        base = strategy_context(market=sources == ("excerpt",))
        if sources == ("excerpt",):
            context = base
        else:
            context = replace(base, known_facts=(*base.known_facts,
                fact("market_source_urls", list(urls), scenario_relevance=frozenset({SCENARIO})),
                fact("research", "Internal feedback", scenario_relevance=frozenset({SCENARIO})),
            ))

        async def fetch(url):
            mode = modes[url]
            excerpt = f"Buyers discuss delays on {url}." if mode in {"ok", "multiline", "long_page"} else ""
            if mode == "long_page":
                excerpt += "\n" + "\n".join(["Additional unrelated page content " * 12] * 12)
            if mode == "multiline":
                excerpt = excerpt + "\nThe supplier summarizes their timing process below."
            return SimpleNamespace(url_summaries=[{
                "ok": mode != "down",
                "final_url": url,
                "main_text_excerpt": excerpt,
            }])

        fetcher = AsyncMock(side_effect=fetch)
        model = StrategyModel(use_parents=True)

        def output(raw, data):
            external = [item for item in data["local_evidence"] if item["input_key"] == "market_sources"]
            if not external or not model_observation:
                return
            selected = external[0]
            evidence = [selected["evidence_id"]]
            if model_observation == "unrelated":
                evidence.append(external[1]["evidence_id"])
            text = selected["value"]
            quotes = data.get("market_observation_quotes", {})
            if sources == ("multiline",):
                assert "\n" in text
                text = next(key for key, quote in quotes.items() if quote == text)
            if sources == ("long_page",):
                text = text.splitlines()[0]
                text = next((alias for alias, quote in quotes.items() if quote == text), text)
            raw["outputs"][0].update(kind="OBSERVATION", text=text, evidence_ids=evidence)

        model.change = output
        executors = build_module_executor_registry(model_call=model, analyzer=analyzer(),
            market_analyzer=SimpleNamespace(analyze=fetcher), registry_version="1.3.0")
        plan = PlanCompiler(ModuleRegistry.load("1.3.0"), executors).compile(
            strategy_plan(context), required_research=frozenset({"market_analysis"}),
        )
        graph = GraphExecutionService(mvp_database, executors=executors)
        async with mvp_database() as session, session.begin():
            user = User(telegram_id=int(uuid.uuid4().hex[:12], 16))
            session.add(user)
            await session.flush()
            owner, actor = user.id, user.telegram_id
        run_id = uuid.uuid4().hex
        try:
            await graph.start_compiled_run(owner_id=owner, run_id=run_id, plan=plan)
            await execute_node(graph, run_id, "market_analysis")
            run, jobs, artifacts = await state(mvp_database, run_id)
            public = await GraphRunReader(mvp_database, graph).get(actor, run_id)
            assert fetcher.await_count == (0 if sources == ("excerpt",) else len(sources))
            assert len(model.calls) == 1
            if accepted:
                assert {job.workflow_step for job in jobs} == {"market_analysis", "positioning"}
                assert len(artifacts) == 1
                findings, = public.details
                observation, = [item for item in findings.findings if item.kind == "OBSERVATION"]
                cited, = [source for source in findings.sources if source.label.startswith("Источник наблюдения")]
                assert observation.text[:72] in cited.label
                if sources == ("multiline",):
                    schema = model.calls[0]["response_schema"]
                    aliases = schema["$defs"]["MarketObservationQuote"]["enum"]
                    assert aliases and all(alias.startswith("Q") and len(alias) == 4 for alias in aliases)
                    assert "\nThe supplier summarizes" in observation.text
                if sources == ("excerpt",):
                    assert "Supplied study" in cited.label and cited.url is None
                else:
                    assert cited.url == urls[sources.index("ok") if "ok" in sources else 0]
            else:
                assert len(jobs) == 1 and not artifacts
                assert jobs[0].status is JobStatus.FAILED
                if model_observation == "unrelated":
                    assert public.status is RunStatus.FAILED
                    assert run.error == "execution_invalid"
                else:
                    assert public.status is RunStatus.BLOCKED
                    assert public.failure.code == "context_required"
                    assert run.error == "external_observation_missing"
        finally:
            await cleanup(mvp_database, run_id, owner)

    asyncio.run(exercise())
