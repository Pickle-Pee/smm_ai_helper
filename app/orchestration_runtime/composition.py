"""Production graph composition; construction performs no provider/network I/O."""
from dataclasses import dataclass
from functools import partial

import httpx

from app.config import settings
from app.db import AsyncSessionLocal
from app.module_execution import ModuleExecutorRegistry
from app.module_execution.executors import build_module_executor_registry, validate_executor_coherence
from app.module_execution.executors.capabilities import build_public_site_analyzer
from app.module_registry import ModuleRegistry
from app.model_generation_policy import ModuleOutputBudget
from app.workflows.queue import FIXED_WAKEUP_KEY, GRAPH_WAKEUP_KEY
from .model_adapter import production_model_call
from .service import GraphExecutionService
from .worker import ModuleGraphWorker

_DEFAULT = object()


@dataclass(frozen=True)
class ProductionGraphRuntime:
    metadata: ModuleRegistry
    executors: ModuleExecutorRegistry
    service: GraphExecutionService
    timeout_seconds: int

    def create_worker(self):
        return ModuleGraphWorker(self.service, timeout_seconds=self.timeout_seconds)


def build_production_graph_runtime(*, queue, fixed_queue_key=FIXED_WAKEUP_KEY,
                                   sessions=AsyncSessionLocal, model_call=_DEFAULT, analyzer=_DEFAULT):
    """Inject capabilities for offline tests; explicit None is a startup error.

    Queues belong to the process. The existing model and URL transports own and
    close per-call clients, including on cancellation; there is no shared client.
    """
    if queue.key != GRAPH_WAKEUP_KEY or queue.key == fixed_queue_key:
        raise ValueError("Graph and fixed queues require distinct canonical keys")
    if not 0 < settings.HTTP_TIMEOUT < settings.GRAPH_TIMEOUT_SECONDS < settings.GRAPH_LEASE_SECONDS:
        raise ValueError("Require provider timeout < graph timeout < graph lease")
    verifier = model_call
    if model_call is _DEFAULT:
        try:
            url = httpx.URL(settings.OPENAI_BASE_URL)
        except httpx.InvalidURL:
            raise ValueError("Production text model URL is invalid") from None
        if (not settings.OPENAI_API_KEY.strip() or not settings.DEFAULT_TEXT_MODEL_HARD.strip()
                or url.scheme not in ("http", "https") or not url.host or url.userinfo or url.query or url.fragment):
            raise ValueError("Production text model capability is not configured")
        model_call = production_model_call
        verifier = partial(production_model_call, output_budget=ModuleOutputBudget.POSITIONING_VERIFICATION)
    if analyzer is _DEFAULT:
        analyzer = build_public_site_analyzer()
    if not callable(model_call) or not callable(getattr(analyzer, "analyze", None)):
        raise ValueError("Production graph requires model and public URL capabilities")
    metadata = ModuleRegistry.load("1.3.0")
    if metadata.version != "1.3.0" or sum(d.execution_binding is not None for d in metadata.descriptors) != 6:
        raise ValueError("Production graph requires exactly six Registry 1.3.0 bindings")
    executors = build_module_executor_registry(model_call=model_call, analyzer=analyzer,
        market_analyzer=analyzer, registry_version="1.3.0",
        positioning_schema_projection=settings.POSITIONING_SCHEMA_PROJECTION_ENABLED,
        positioning_minimal_provider_schema=settings.POSITIONING_MINIMAL_PROVIDER_SCHEMA_ENABLED,
        positioning_product_support_wire=settings.POSITIONING_PRODUCT_SUPPORT_WIRE_ENABLED,
        positioning_support_selection_wire=settings.POSITIONING_SUPPORT_SELECTION_WIRE_ENABLED,
        positioning_strategy_selection=(settings.POSITIONING_DURABLE_VERIFICATION_ENABLED
                                        and settings.POSITIONING_SUPPORT_SELECTION_WIRE_ENABLED),
        experiments_schema_projection=settings.EXPERIMENTS_SCHEMA_PROJECTION_ENABLED,
        experiments_strategic_parent_wire=settings.EXPERIMENTS_STRATEGIC_PARENT_WIRE_ENABLED,
        experiments_support_selection_wire=settings.EXPERIMENTS_SUPPORT_SELECTION_WIRE_ENABLED,
        virtual_cmo_numeric_quote_catalog=settings.VIRTUAL_CMO_NUMERIC_QUOTE_CATALOG_ENABLED,
        virtual_cmo_support_selection_wire=settings.VIRTUAL_CMO_SUPPORT_SELECTION_WIRE_ENABLED)
    validate_executor_coherence(metadata, executors)
    service = GraphExecutionService(sessions, executors=executors, queue=queue,
        lease_seconds=settings.GRAPH_LEASE_SECONDS, max_attempts=3,
        responses_governance=settings.RESPONSES_WORKFLOW_GOVERNANCE_ENABLED,
        responses_output_budget=settings.RESPONSES_WORKFLOW_MAX_OUTPUT_TOKENS,
        positioning_verifier=verifier if settings.POSITIONING_DURABLE_VERIFICATION_ENABLED else None)
    return ProductionGraphRuntime(metadata, executors, service, settings.GRAPH_TIMEOUT_SECONDS)
