"""Bot-safe projections of a saved Workspace conversation."""

from typing import Literal
from uuid import UUID

from app.web_session_dto import DTO, Versioned


class TelegramShareState(Versioned):
    active: bool


class SharedThread(DTO):
    id: UUID
    title: str
    source_channel: Literal["web"] = "web"


class SharedThreadPage(DTO):
    items: list[SharedThread]
    next_offset: int | None


class SharedMessage(DTO):
    seq: int
    role: Literal["user", "assistant"]
    text: str | None
    result_kind: str | None = None
    source_channel: Literal["web"] = "web"


class SharedMessagePage(DTO):
    thread: SharedThread
    items: list[SharedMessage]
    prev_before_seq: int | None
