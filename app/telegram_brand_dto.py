from typing import Literal
from uuid import UUID

from pydantic import Field

from app.web_session_dto import DTO


class WebBrandChoice(DTO):
    project_id: UUID
    name: str = Field(min_length=1, max_length=120)
    brand_name: str | None = Field(max_length=255)
    brand_version: int = Field(ge=1)
    ready: bool


class WebBrandChoices(DTO):
    account_name: str | None = Field(max_length=120)
    items: list[WebBrandChoice] = Field(max_length=10)
    selected_project_id: UUID | None
    next_offset: int | None


class ConfirmWebBrand(DTO):
    project_id: UUID
    brand_version: int = Field(ge=1, le=2**63 - 1)
    confirm: Literal[True]
