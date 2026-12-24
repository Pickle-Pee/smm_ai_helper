"""HTTP application adapter: identity/context acquisition, execution and projection."""
import asyncio
from dataclasses import replace
import logging
import time

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.config import settings
from app.llm.spend_journal import stage
from app.llm.provider_admission import check_provider_admission, check_request_scope, native_fixture
from app.models import User
from app.marketing_tools.observation_revisions import calculation_history
from app.module_execution.executors.rejections import executor_rejection, rejection
from app.module_execution.executors import ExecutorOutputError
from app.orchestration_runtime.errors import StartIdentityConflict
from app.product_context import OwnedSiteRequest, ConfirmedBusinessFact, ProductContextError
from app.product_context.projection import attach_acquisition, project_confirmation
from app.product_context.contracts import AcquisitionResult
from app.product_context.errors import SourceOutcome
from app.product_context.snapshot_store import OwnedSnapshotStore
from app.services.assistant_core import edit_workspace_selection
from app.services.brand_profile_service import BrandProfileService
from app.services.chat_memory_service import ChatMemoryService
from app.services.chat_response_service import ChatResponseService
from app.services.requested_reply_format import RequestedReplyFormat
from app.services.telegram_brand_selection import selected_brand_provider
from app.llm.staging_policy import live_staging_enabled
from app.services.workspace_execution import workspace_provider
from app.services.brand_context_scope import excludes_saved_brand
from app.services.workspace_dialogue import (
    document_edit_parts, factual_update_format,
    is_document_edit_request, provider_history, redact_provider_text, references_dialogue, workspace_dialogue_enabled,
)
from app.web_workspace_dto import WebChatReply
from app.module_registry import ToolCapability
from . import api_contracts as dto
from .api_errors import CopilotAPIError, ExecutionInvalid, ProviderUnavailable
from .application_contracts import CopilotRequest, ResultKind
from .contracts import IntentKind
from .http_context import brand_entries, current_entries, entry
from .presentation import owned_result, module_presentation, calculation_presentation, clarification_actions
from .provider_adapters import expected_provider_failure, application_model_call
from .run_reader import GraphRunReader
from .observability import stage_timing
from .interpretation_store import InterpretationStore
from .mentor import CaseMentorService
from .execution_store import ExecutionStore

log = logging.getLogger(__name__)


class _WorkspaceReplyRejected(ExecutionInvalid):
    """A returned generation failed local checks and cannot be published."""


class CopilotAPIService:
    def __init__(self, *, sessions, copilot, acquisition, queue, mentor_model=application_model_call):
        self.sessions, self.copilot, self.acquisition, self.queue = sessions, copilot, acquisition, queue
        self.reader = GraphRunReader(sessions, copilot.graph_service)
        self.mentor = CaseMentorService(
            sessions, copilot.graph_service, model_call=mentor_model,
            structured_grounding=settings.COPILOT_MENTOR_STRUCTURED_GROUNDING_ENABLED,
        )
        self.executions = ExecutionStore(sessions)
        self.snapshots = OwnedSnapshotStore(sessions)
        self.interpretations = InterpretationStore(sessions)
        self.chat_response = ChatResponseService(log)

    async def close(self):
        await self.queue.close()

    async def _identity_context(self, actor, selected=None):
        async with self.sessions() as session, session.begin():
            # Concurrent first requests share one internal identity.
            await session.execute(insert(User).values(telegram_id=actor).on_conflict_do_nothing(index_elements=[User.telegram_id]))
            user_id = await session.scalar(select(User.id).where(User.telegram_id == actor))
            if selected is not None:
                return user_id, brand_entries(selected.fields)
            profile = await BrandProfileService.get_by_user_id(session, user_id)
            return user_id, brand_entries(BrandProfileService.to_context(profile))

    async def execute(self, actor, payload, *, selected=None):
        started = time.monotonic()
        with stage_timing("identity_context", request_key=payload.request_key, user_id=None):
            owner, brand = await self._identity_context(actor, selected) if selected else await self._identity_context(actor)
        reference = selected.reference if selected else None
        token, replay = await self.executions.claim(owner, payload, **({"reference": reference} if selected else {}))
        if replay is not None:
            if replay.kind == "NEEDS_INPUT":
                # Clarification remains subject to its authoritative meaning
                # contract. Validate without repeating acquisition/extraction.
                interpreted = await self.interpretations.load(owner, payload.request_key, payload.message)
                if interpreted is None:
                    raise CopilotAPIError(500, "temporarily_unavailable")
            return replay
        try:
            options = {"telegram_brand": {"actor": actor, "reference": reference}} if selected else {}
            with (selected_brand_provider(actor, reference, sessions=self.sessions),
                  native_fixture(actor, payload, "intent", reference)):
                await check_provider_admission()
                response = await self._execute_claimed(actor, owner, brand, payload, started, **options)
        except CopilotAPIError as exc:
            if exc.code in {"confirmation_unavailable", "invalid_confirmation", "confirmation_changed"}:
                await self.executions.abandon_validation(owner, payload, token)
            elif isinstance(exc, ExecutionInvalid) and isinstance(exc.__cause__, ExecutorOutputError):
                await self.executions.finish(owner, payload, token, rejected=True,
                                             diagnostic=executor_rejection(exc.__cause__))
            else:
                await self.executions.finish(owner, payload, token)
            raise
        except BaseException:
            # Persist unknown external outcome before returning a safe failure.
            # Cancellation is propagated; it is never permission to regenerate.
            await asyncio.shield(self.executions.finish(owner, payload, token))
            raise
        await self.executions.finish(owner, payload, token, response)
        return response

    @staticmethod
    def validate_workspace(context, payload):
        scope = context.scope
        if scope.request_key != payload.request_key or payload.context_version is not None:
            raise CopilotAPIError(409, "request_conflict")
        if (live_staging_enabled() or settings.authenticated_dialogue_enabled()) and payload.model_dump(
            mode="json", exclude={"request_key"}, exclude_unset=True,
        ) != context.submitted:
            raise CopilotAPIError(409, "request_conflict")

    async def execute_for_workspace(self, context, payload):
        self.validate_workspace(context, payload)
        token, replay = await self.executions.claim_workspace(context.scope, payload)
        if replay is not None:
            return replay
        return await self.execute_claimed_workspace(context, payload, token)

    async def execute_claimed_workspace(self, context, payload, token):
        scope = context.scope
        try:
            with workspace_provider(self.sessions, scope.owner_id, scope, context=context, token=token):
                await check_provider_admission()
                response = await self._execute_claimed(
                    None, scope.owner_id, brand_entries(context.brand), payload, time.monotonic(),
                    workspace_scope=scope.model_dump(mode="json"),
                    conversation=tuple(entry(key, value, layer="conversation") for key, value in context.conversation.items()),
                    dialogue=context.dialogue,
                )
        except _WorkspaceReplyRejected as exc:
            # A complete response did not pass local validation. Do not
            # advertise this as an uncertain provider outcome or retry it.
            diagnostic = (executor_rejection(exc.__cause__) if isinstance(exc.__cause__, ExecutorOutputError)
                          else rejection("CHAT", "workspace", "reply", "empty_or_too_long", "web_chat.v1"))
            await asyncio.shield(self.executions.finish(
                scope.owner_id, payload, token, workspace_scope=scope, rejected=True, diagnostic=diagnostic,
            ))
            raise
        except BaseException as exc:
            await asyncio.shield(self.executions.finish(scope.owner_id, payload, token, workspace_scope=scope,
                                                        failure=exc))
            raise
        await self.executions.finish(scope.owner_id, payload, token, response, workspace_scope=scope)
        return response

    async def saved_execution(self, actor, request_key):
        owner, _ = await self._identity_context(actor)
        return await self.executions.get(owner, request_key)

    async def _execute_claimed(self, actor, owner, brand, payload, started, *, telegram_brand=None,
                               workspace_scope=None, conversation=(), dialogue=()):
        workspace_chat = workspace_scope is not None and workspace_dialogue_enabled()
        if not workspace_chat:
            dialogue = ()
        interpretation_message = redact_provider_text(payload.message) if workspace_chat else payload.message
        staging = workspace_scope is not None and live_staging_enabled()
        prior = (calculation_history([turn["user"] for turn in dialogue])
                 if dialogue and not excludes_saved_brand(payload.message) else None)
        request = CopilotRequest(actor_id=owner, request_id=payload.request_key, message=payload.message,
            current_request=current_entries(payload), brand_profile=brand, conversation=conversation,
            owned_site_url=payload.owned_site_url,
            available_tools=frozenset() if staging else frozenset({ToolCapability.SITE_FETCH}),
            has_prior_chat=bool(dialogue),
            previous_calculation_input=prior)
        if staging and (payload.owned_site_url or payload.competitor_urls or payload.market_source_urls):
            raise CopilotAPIError(403, "forbidden")
        acquired = None
        try:
            async with asyncio.timeout(settings.GRAPH_TIMEOUT_SECONDS):
                if (workspace_chat and "delegation" not in workspace_scope and is_document_edit_request(payload.message)
                        and not (payload.owned_site_url or payload.competitor_urls or payload.market_sources
                                 or payload.market_source_urls or payload.confirmation or payload.context.model_fields_set)):
                    return await self._workspace_reply(payload, brand, (), ())
                if payload.owned_site_url is not None:
                    source = OwnedSiteRequest(owned_site_url=payload.owned_site_url)
                    if payload.confirmation is not None:
                        with stage_timing("owned_snapshot_load", request_key=payload.request_key, user_id=owner):
                            snapshot = await self.snapshots.load(owner, payload.request_key,
                                payload.confirmation.snapshot_id, payload.owned_site_url)
                            if snapshot is None:
                                raise CopilotAPIError(409, "confirmation_unavailable")
                        acquired = AcquisitionResult(source=source, outcome=SourceOutcome.ACQUIRED, snapshot=snapshot)
                    else:
                        with stage_timing("owned_acquisition", request_key=payload.request_key, user_id=owner):
                            acquired = await self.acquisition.acquire(source)
                        if acquired.snapshot is not None:
                            with stage_timing("owned_snapshot_save", request_key=payload.request_key, user_id=owner):
                                await self.snapshots.save(owner, payload.request_key, acquired.snapshot)
                    request = attach_acquisition(request, acquired)
                    if payload.confirmation is not None:
                        confirmation = payload.confirmation
                        try:
                            truth = project_confirmation(acquired.snapshot, ConfirmedBusinessFact(
                                snapshot_id=confirmation.snapshot_id, statement_ids=tuple(confirmation.statement_ids),
                                confirmed_by=f"user:{owner}", confirmation_reference=confirmation.reference))
                        except ProductContextError as exc:
                            raise CopilotAPIError(422, "invalid_confirmation") from exc
                        # Explicit current product_truth (even empty) outranks confirmation.
                        if "product_truth" not in payload.context.model_fields_set:
                            request = replace(request, current_request=(*request.current_request, truth))
                with stage_timing("intent_interpretation_load", request_key=payload.request_key, user_id=owner):
                    interpreted = await self.interpretations.load(owner, payload.request_key, interpretation_message)
                source = "persisted"
                if interpreted is None:
                    with stage("intent"), stage_timing("intent_interpretation_provider",
                                                       request_key=payload.request_key, user_id=owner):
                        await check_provider_admission()
                        history_option = {"has_workspace_history": True} if dialogue else {}
                        interpreted = await self.copilot.interpreter.interpret_request(
                            interpretation_message, **history_option,
                        )
                    with stage_timing("intent_interpretation_save", request_key=payload.request_key, user_id=owner):
                        interpreted = await self.interpretations.save(owner, payload.request_key, interpretation_message, interpreted)
                    source = "provider"
                if (actor is not None and interpreted.intent.kind is IntentKind.CONVERSATION and interpreted.intent.ambiguous
                        and not (payload.owned_site_url or payload.competitor_urls or payload.market_source_urls
                                 or payload.market_sources)
                        and RequestedReplyFormat.refers_to_prior_answer(payload.message)):
                    async with self.sessions() as session:
                        memory = ChatMemoryService(session)
                        scope = await memory.resolve_scope(f"tg:{actor}", payload.context_version, initialize=False)
                        reference = telegram_brand["reference"] if telegram_brand else None
                        memory_scope = memory.generation_scope(scope, reference)
                        messages = await memory.load_recent_messages(user_id=memory_scope, limit=19)
                        request = replace(request, has_prior_chat=bool(memory.previous_answer_topic(messages)))
                log.info("Copilot interpretation source=%s request_key=%s user_id=%s",
                         source, payload.request_key, owner)
                if (workspace_chat and dialogue
                        and interpreted.intent.kind not in {IntentKind.MARKETING_STRATEGY,
                                                            IntentKind.COMPARATIVE_POSITIONING}
                        and not interpreted.intent.external_evidence_required
                        and not interpreted.intent.deterministic_calculation_required
                        and not (payload.owned_site_url or payload.market_sources or payload.market_source_urls
                                 or payload.competitor_urls or interpreted.intent.provided_urls)
                        and not RequestedReplyFormat.asks_for_full_strategy(payload.message)):
                    if references_dialogue(payload.message, has_strategy=any(turn["kind"] == "RUN" for turn in dialogue)):
                        return await self._workspace_reply(payload, brand, conversation, dialogue)
                    if ((interpreted.intent.kind is IntentKind.CONVERSATION or (
                            interpreted.intent.kind is IntentKind.UNSUPPORTED and interpreted.intent.ambiguous))
                            and not interpreted.intent.source_references and not payload.context.model_fields_set
                            and (shape := factual_update_format(interpretation_message, dialogue[-1]))):
                        if excludes_saved_brand(dialogue[-1]["user"]):
                            brand, conversation = (), ()
                        return await self._workspace_reply(payload, brand, conversation, dialogue[-1:], continued_format=shape)
                with stage_timing("core_execute", request_key=payload.request_key, user_id=owner):
                    if interpreted.intent.kind is IntentKind.LEAD_FUNNEL_CALCULATION:
                        # No dispatch here. Even after a pause, retain the scoped local result.
                        await check_request_scope()
                    else:
                        await check_provider_admission()
                    options = {"telegram_brand": telegram_brand} if telegram_brand else {}
                    if workspace_scope is not None:
                        options["workspace_scope"] = workspace_scope
                    result = await self.copilot.execute(request, interpreted=interpreted, **options)
                if result.kind is ResultKind.CONVERSATION and workspace_chat:
                    return await self._workspace_reply(payload, brand, conversation, dialogue)
        except StartIdentityConflict as exc:
            raise CopilotAPIError(409, "request_conflict") from exc
        except ExecutorOutputError as exc:
            if workspace_scope is not None:
                raise _WorkspaceReplyRejected() from exc
            raise ExecutionInvalid() from exc
        except Exception as exc:
            if not expected_provider_failure(exc):
                raise
            raise ProviderUnavailable() from exc
        owned = owned_result(acquired, candidates=result.kind is ResultKind.NEEDS_INPUT) if acquired else None
        if result.kind is ResultKind.CONVERSATION:
            response = dto.ConversationResponse(owned_site=owned)
        elif result.kind is ResultKind.DIRECT_RESULT:
            response = dto.DirectResponse(calculation=calculation_presentation(result.direct_result), owned_site=owned)
        elif result.kind is ResultKind.MODULE_RESULT:
            response = dto.ModuleResponse(result=module_presentation(result.module_result, message=payload.message), owned_site=owned)
        elif result.kind is ResultKind.WORKFLOW_STARTED:
            rid = result.workflow.run_id
            response = dto.StartedResponse(run_id=rid, status_url=f"/copilot/runs/{rid}", owned_site=owned)
        else:
            clarification = result.clarification
            if clarification.code == "provider_unavailable":
                raise ProviderUnavailable()
            response = dto.NeedsInputResponse(code=clarification.code,
                alternatives=[list(group) for group in clarification.alternatives],
                actions=clarification_actions(clarification, payload.message),
                owned_site=owned)
        log.info("Copilot request user_id=%s request_key=%s kind=%s run_id=%s duration_ms=%s",
                 owner, payload.request_key, response.kind, getattr(response, "run_id", None),
                 int((time.monotonic() - started) * 1000))
        return response

    async def _workspace_reply(self, payload, brand, business_context, dialogue, *, continued_format=None):
        if not workspace_dialogue_enabled():
            raise ProviderUnavailable()
        await check_provider_admission()
        if excludes_saved_brand(payload.message, document_edit=is_document_edit_request(payload.message)):
            brand, business_context, dialogue = (), (), ()
        fields = {item.semantic_key: item.fact.value for item in (*business_context, *brand)}
        fields.update({item.semantic_key: item.fact.value for item in (
            entry(key, value) for key, value in payload.context.model_dump(exclude_unset=True).items()
        )})
        facts = {key: redact_provider_text(value) for key, value in fields.items() if isinstance(value, str)}
        if settings.authenticated_dialogue_enabled() and (edit := document_edit_parts(payload.message)):
            if not settings.WEB_DOCUMENTS_ENABLED:
                raise CopilotAPIError(403, "feature_disabled")
            instruction, source = edit
            audience = {k: v for k, v in facts.items() if k == "target_or_target_hypothesis"}
            result = await edit_workspace_selection(
                instruction, redact_provider_text(source), audience if instruction.startswith("Адаптируй") else {},
            )
        else:
            result = await self.chat_response.generate(
                user_message=redact_provider_text(payload.message), summary="", facts_json=facts,
                last_messages=provider_history(dialogue), workspace_dialogue=True,
                **({"continued_format": continued_format} if continued_format else {}),
            )
        reply = result.get("reply")
        if not isinstance(reply, str) or not reply.strip():
            raise _WorkspaceReplyRejected()
        try:
            return WebChatReply(reply=reply, follow_up_question=result.get("follow_up_question"))
        except ValidationError:
            raise _WorkspaceReplyRejected() from None
