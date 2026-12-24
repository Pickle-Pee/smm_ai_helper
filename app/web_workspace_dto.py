"""Public thread DTOs for the initial Web Workspace storage slice."""
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, field_serializer, field_validator

from app.marketing_copilot.api_contracts import BusinessContext, Confirmation, MarketSource, RunResponse, StrictDTO, Url
from app.marketing_copilot.mentor_contracts import MentorAnswer, MentorExplanation, MentorHistory, MentorQuestion
from app.web_project_dto import UserRef
from app.web_session_dto import Versioned

ThreadKind = Literal["copilot", "chat"]
Title = Annotated[str, Field(min_length=1, max_length=200)]
RequestKey = Annotated[str, Field(pattern=r"^w-[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")]


RequestState = Literal["pending", "queued", "running", "needs_input", "completed", "completed_with_limitations",
                       "blocked", "failed", "ambiguous", "expired", "unsupported"]
StateReason = Literal[
    "receipt_expired", "recovery_window_elapsed", "never_admitted", "provider_busy",
    "provider_budget_exhausted", "provider_journal_unavailable", "provider_spend_unknown",
    "provider_paused", "provider_refused", "cancelled", "context_changed",
]
NextAction = Literal["none", "poll", "resubmit_same_key", "answer_clarification", "start_new_request", "wait_for_author"]


class InFlight(StrictDTO):
    message_id: UUID
    request_key: RequestKey
    revision: int
    state: Literal["pending", "queued", "running"]
    started_at: AwareDatetime


class ThreadCreate(StrictDTO):
    kind: ThreadKind
    title: Title = Field(default=None)

    @field_validator("title")
    @classmethod
    def require_visible_title(cls, value):
        if not value.strip():
            raise ValueError("Blank title")
        return value


class ThreadPermissions(StrictDTO):
    can_submit: bool = False
    can_remove: bool = False
    can_rename: bool = False


class ThreadRename(StrictDTO):
    title: Title

    @field_validator("title")
    @classmethod
    def require_visible_title(cls, value):
        return ThreadCreate.require_visible_title(value.strip())


class Thread(Versioned):
    id: UUID
    org_id: UUID
    project_id: UUID
    kind: ThreadKind
    origin_channel: Literal["web", "telegram"] = "web"
    title: Title
    created_by: UserRef
    created_at: AwareDatetime
    updated_at: AwareDatetime
    last_seq: int
    in_flight: InFlight | None = None
    permissions: ThreadPermissions = Field(default_factory=ThreadPermissions)


class ThreadList(Versioned):
    items: list[Thread]
    next_cursor: str | None


class WebChatReply(StrictDTO):
    schema_version: Literal["web_chat.v1"] = "web_chat.v1"
    kind: Literal["CHAT_REPLY"] = "CHAT_REPLY"
    reply: Annotated[str, Field(min_length=1, max_length=16000)]
    follow_up_question: Annotated[str, Field(max_length=4000)] | None


class WorkspaceImageOptions(StrictDTO):
    platform: str = Field(default="auto", min_length=1, max_length=128)
    use_case: str = Field(default="auto", min_length=1, max_length=128)
    variants: int = Field(default=1, ge=1, le=3)


class SubmittedInput(StrictDTO):
    message: Annotated[str, Field(min_length=1, max_length=12000)]
    context: BusinessContext = Field(default_factory=BusinessContext)
    owned_site_url: Url | None = None
    competitor_urls: list[Url] = Field(default_factory=list, max_length=3)
    market_source_urls: list[Url] = Field(default_factory=list, max_length=3)
    market_sources: list[MarketSource] = Field(default_factory=list, max_length=8)
    confirmation: Confirmation | None = None
    image: WorkspaceImageOptions = Field(default=None)


class WorkspaceImageResult(Versioned):
    kind: Literal["IMAGE"] = "IMAGE"
    artifact_ids: list[Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]] = Field(min_length=1, max_length=3)
    preset_id: str
    size: str = Field(pattern=r"^[1-9][0-9]*x[1-9][0-9]*$")


class UserMessage(StrictDTO):
    id: UUID
    thread_id: UUID
    seq: int
    role: Literal["user"] = "user"
    source_channel: Literal["web", "telegram"] = "web"
    created_at: AwareDatetime
    author: UserRef
    request_key: RequestKey
    revision: int
    is_latest_revision: bool
    text: str
    input: SubmittedInput
    state: RequestState = "pending"
    state_reason: StateReason | None = None

    @field_serializer("input")
    def submitted_fields(self, value):
        return value.model_dump(mode="json", exclude_unset=True)


class SubmitMessage(SubmittedInput):
    request_key: RequestKey
    revision: Annotated[int, Field(ge=1, le=20)]


class AssistantMessage(StrictDTO):
    id: UUID
    thread_id: UUID
    seq: int
    role: Literal["assistant"] = "assistant"
    source_channel: Literal["web", "telegram"] = "web"
    created_at: AwareDatetime
    reply_to: UUID
    request_key: RequestKey
    revision: int
    result_status: Literal["available", "corrupted", "format_unsupported", "unreadable"]
    result: dict | None


class MessageResult(Versioned):
    thread_id: UUID
    project_id: UUID
    state: RequestState
    next_action: NextAction
    poll_after_ms: int | None
    running_overdue: bool
    user_message: UserMessage
    assistant_message: AssistantMessage | None = None
    live_run: RunResponse | None = None


class WorkspaceMentorQuestion(MentorQuestion):
    request_key: RequestKey


class MentorExplanationResult(Versioned):
    message_id: UUID
    can_ask: bool
    explanation: MentorExplanation


class MentorHistoryResult(Versioned):
    message_id: UUID
    can_ask: bool
    history: MentorHistory


class MentorAnswerResult(Versioned):
    message_id: UUID
    request_key: RequestKey
    answer: MentorAnswer


class ThreadMessagesPage(Versioned):
    thread: Thread
    items: list[UserMessage | AssistantMessage]
    prev_before_seq: int | None
