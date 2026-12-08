"""Public thread DTOs for the initial Web Workspace storage slice."""
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field, field_serializer, field_validator

from app.marketing_copilot.api_contracts import BusinessContext, Confirmation, MarketSource, StrictDTO, Url
from app.web_project_dto import UserRef
from app.web_session_dto import Versioned

ThreadKind = Literal["copilot", "chat"]
Title = Annotated[str, Field(min_length=1, max_length=200)]
RequestKey = Annotated[str, Field(pattern=r"^w-[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")]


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


class Thread(Versioned):
    id: UUID
    org_id: UUID
    project_id: UUID
    kind: ThreadKind
    title: Title
    created_by: UserRef
    created_at: AwareDatetime
    updated_at: AwareDatetime
    last_seq: int
    in_flight: None = None
    permissions: ThreadPermissions = Field(default_factory=ThreadPermissions)


class ThreadList(Versioned):
    items: list[Thread]
    next_cursor: str | None


class SubmittedInput(StrictDTO):
    message: Annotated[str, Field(min_length=1, max_length=12000)]
    context: BusinessContext = Field(default_factory=BusinessContext)
    owned_site_url: Url | None = None
    competitor_urls: list[Url] = Field(default_factory=list, max_length=3)
    market_source_urls: list[Url] = Field(default_factory=list, max_length=3)
    market_sources: list[MarketSource] = Field(default_factory=list, max_length=8)
    confirmation: Confirmation | None = None


class UserMessage(StrictDTO):
    id: UUID
    thread_id: UUID
    seq: int
    role: Literal["user"] = "user"
    created_at: AwareDatetime
    author: UserRef
    request_key: RequestKey
    revision: int
    is_latest_revision: bool
    text: str
    input: SubmittedInput
    state: Literal["pending"] = "pending"
    state_reason: None = None

    @field_serializer("input")
    def submitted_fields(self, value):
        return value.model_dump(mode="json", exclude_unset=True)


class ThreadMessagesPage(Versioned):
    thread: Thread
    items: list[UserMessage]
    prev_before_seq: int | None
