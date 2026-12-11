from typing import Annotated, Literal

from pydantic import AfterValidator, Field, SecretStr, StringConstraints, field_validator

from app.services.email_identity import normalize_email
from app.services.password_policy import (
    MAX_PASSWORD_LENGTH, MIN_PASSWORD_LENGTH, normalize_new_password, validate_password_input,
)
from app.web_session_dto import DTO, Versioned


def valid_password(value: SecretStr) -> SecretStr:
    validate_password_input(value.get_secret_value())
    return value


def valid_new_password(value: SecretStr) -> SecretStr:
    return SecretStr(normalize_new_password(value.get_secret_value()))


Password = Annotated[SecretStr, Field(min_length=1, max_length=MAX_PASSWORD_LENGTH), AfterValidator(valid_password)]
NewPassword = Annotated[
    SecretStr, Field(min_length=MIN_PASSWORD_LENGTH, max_length=MAX_PASSWORD_LENGTH),
    AfterValidator(valid_new_password),
]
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
