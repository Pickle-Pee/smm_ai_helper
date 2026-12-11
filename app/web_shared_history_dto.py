"""Bot-safe projections of a saved Workspace conversation."""

from typing import Literal
from uuid import UUID

from pydantic import Field, StrictBool

from app.web_session_dto import DTO, Versioned
from app.web_workspace_dto import RequestState


class TelegramShareState(Versioned):
    active: bool


class SharedThread(DTO):
    id: UUID
    title: str
    source_channel: Literal["web", "telegram"] = "web"


class SharedThreadPage(DTO):
    items: list[SharedThread]
    next_offset: int | None


class SharedMessage(DTO):
    seq: int
    role: Literal["user", "assistant"]
    text: str | None
    result_kind: str | None = None
    source_channel: Literal["web", "telegram"] = "web"


class SharedMessagePage(DTO):
    thread: SharedThread
    items: list[SharedMessage]
    prev_before_seq: int | None


class TelegramMessageInput(DTO):
    telegram_message_id: int = Field(strict=True, gt=0, lt=2**63)
    text: str = Field(min_length=1, max_length=12000, pattern=r"\S")


class TelegramMessageState(DTO):
    message_id: UUID
    state: RequestState
    text: str | None


class TelegramOrigin(Versioned):
    id: UUID
    origin_channel: Literal["telegram"] = "telegram"


class TelegramOriginAuthor(DTO):
    id: int
    display_name: str | None


class TelegramOriginMessage(DTO):
    id: int
    role: Literal["user", "assistant"]
    text: str


class TelegramOriginPage(Versioned):
    thread_id: UUID
    source_public_id: str
    source_author: TelegramOriginAuthor
    items: list[TelegramOriginMessage]
    previous_before_id: int | None


class TelegramOriginInput(DTO):
    source_public_id: str = Field(max_length=24)
    confirm: StrictBool


class TelegramOriginEligibility(Versioned):
    eligible: Literal[True] = True
    thread_id: UUID | None
