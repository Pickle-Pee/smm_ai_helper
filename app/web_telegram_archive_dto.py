from typing import Literal

from pydantic import AwareDatetime, Field

from app.web_session_dto import DTO, Versioned

SourceType = Literal["graph", "workflow", "task", "receipt", "legacy", "conversation"]


class ArchiveItem(DTO):
    public_id: str = Field(min_length=3, max_length=80)
    source_type: SourceType
    title: str = Field(min_length=1, max_length=200)
    short_description: str | None = Field(max_length=240)
    status: str = Field(min_length=1, max_length=40)
    created_at: AwareDatetime
    last_activity_at: AwareDatetime


class ArchivePage(Versioned):
    items: list[ArchiveItem] = Field(max_length=50)
    next_offset: int | None = Field(ge=0, le=10000)


class ArchiveMessage(DTO):
    role: Literal["user", "assistant"]
    text: str = Field(max_length=4000)


class ArchiveConversation(Versioned):
    messages: list[ArchiveMessage] = Field(max_length=50)
    older_messages_omitted: bool
