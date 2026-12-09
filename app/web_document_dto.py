"""Versioned project document projections and write contracts."""
import re
from typing import Annotated
from uuid import UUID

from pydantic import AwareDatetime, Field, StringConstraints, field_validator, model_validator

from app.web_session_dto import DTO, Versioned

Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Markdown = Annotated[str, Field(max_length=100_000, repr=False)]
Version = Annotated[int, Field(strict=True, ge=1, le=2**53 - 1)]
INVALID_TEXT = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


class DocumentFields(DTO):
    title: Title
    markdown: Markdown = ""

    @field_validator("title", "markdown")
    @classmethod
    def validate_text(cls, value: str) -> str:
        if INVALID_TEXT.search(value):
            raise ValueError("Invalid text")
        return value


class DocumentCreate(DocumentFields):
    source_result_id: UUID | None = None

    @model_validator(mode="after")
    def require_source_content(self):
        if self.source_result_id is not None and not self.markdown.strip():
            raise ValueError("A document from a result requires content")
        return self


class DocumentSave(DocumentFields):
    expected_version: Version
    markdown: Markdown


class DocumentRestore(DTO):
    expected_version: Version


class DocumentSummary(Versioned):
    id: UUID
    org_id: UUID
    project_id: UUID
    title: Title
    version: Version
    created_by: int
    created_at: AwareDatetime
    updated_at: AwareDatetime
    can_edit: bool
    source_result_id: UUID | None
    source_payload_sha256: str | None


class Document(DocumentSummary):
    markdown: Markdown


class DocumentList(Versioned):
    items: list[DocumentSummary]
    next_cursor: str | None


class RevisionSummary(Versioned):
    version: Version
    title: Title
    created_by: int
    created_at: AwareDatetime
    restored_from: Version | None


class Revision(RevisionSummary):
    markdown: Markdown


class RevisionList(Versioned):
    items: list[RevisionSummary]
    next_before: Version | None
