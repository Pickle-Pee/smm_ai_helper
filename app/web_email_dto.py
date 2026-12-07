from typing import Annotated, Literal

from pydantic import Field, SecretStr, StringConstraints, field_validator

from app.services.email_identity import normalize_email
from app.web_session_dto import DTO, Versioned

Password = Annotated[SecretStr, Field(min_length=1, max_length=256)]
NewPassword = Annotated[SecretStr, Field(min_length=12, max_length=256)]
Token = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{43}$")]


class EmailRequest(DTO):
    email: str = Field(max_length=254, repr=False)

    @field_validator("email")
    @classmethod
    def canonical(cls, value: str) -> str:
        return normalize_email(value)


class RegisterRequest(EmailRequest):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    password: NewPassword


class LoginRequest(EmailRequest):
    password: Password


class FinishProof(DTO):
    token: Token = Field(repr=False)
    password: NewPassword


class ChangePassword(DTO):
    current_password: Password
    new_password: NewPassword


class ConfirmAttachment(FinishProof):
    confirm: Literal[True]


class UnlinkAttachment(DTO):
    password: Password


class Accepted(Versioned):
    pass
