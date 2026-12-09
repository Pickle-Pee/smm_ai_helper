"""Tenant usage summary for the current rolling window."""
from typing import Literal
from uuid import UUID

from pydantic import AwareDatetime

from app.web_session_dto import DTO, Versioned


class Allowance(DTO):
    plan: str
    access_enabled: bool
    subscription_state: Literal["active", "paused", "ended"] | None
    member_request_limit: int
    organization_request_limit: int | None
    organization_image_limit: int | None


class Totals(DTO):
    requests: int
    image_requests: int
    calls: int
    unresolved_calls: int
    image_outputs: int | None
    projects_created: int
    documents_created: int
    responses_saved: int
    input_tokens: int | None
    output_tokens: int | None
    cached_input_tokens: int | None


class ModelTotals(DTO):
    model: str | None
    calls: int
    input_tokens: int | None
    output_tokens: int | None


class Usage(Versioned):
    org_id: UUID
    since: AwareDatetime
    as_of: AwareDatetime
    allowance: Allowance
    totals: Totals
    models: list[ModelTotals]
