import asyncio
import unicodedata

import pytest
from argon2 import PasswordHasher
from pydantic import ValidationError

from app.services import email_auth
from app.services.password_policy import BlockedPassword, require_allowed_password
from app.web_email_dto import FinishProof, LoginRequest


@pytest.mark.parametrize("password", ["x" * 14, "x" * 257, "a" * 15 + "\ud800"])
def test_new_password_rejects_bad_length_and_invalid_unicode(password):
    with pytest.raises(ValidationError):
        FinishProof(token="A" * 43, password=password)


def test_known_compromised_password_is_rejected_by_the_local_policy():
    with pytest.raises(BlockedPassword):
        require_allowed_password("1234567890123456")


def test_login_input_accepts_short_legacy_passwords_and_new_policy_accepts_long_passwords():
    legacy = LoginRequest(email="fixture@example.test", password="old password")
    assert legacy.password.get_secret_value() == "old password"
    password = "shelter café trumpet stand " * 9
    new = FinishProof(token="A" * 43, password=password)
    assert new.password.get_secret_value() == password
    assert FinishProof.model_json_schema()["properties"]["password"]["minLength"] == 15


def test_argon2id_preserves_legacy_unicode_and_salts_new_hashes():
    new_password = "shelter café trumpet stand"
    decomposed = unicodedata.normalize("NFD", new_password)
    short_legacy = "cafe\u0301 legacy"
    old_hasher = PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1)
    legacy_hash = old_hasher.hash(short_legacy)

    async def run():
        first = await email_auth.hash_password(decomposed)
        second = await email_auth.hash_password(new_password)
        assert first != second
        assert first.startswith("$argon2id$")
        assert await email_auth.check_password(first, decomposed) == (True, None)
        valid, replacement = await email_auth.check_password(legacy_hash, short_legacy)
        assert valid and replacement and replacement != legacy_hash
        assert await email_auth.check_password(replacement, short_legacy) == (True, None)
        assert await email_auth.check_password(None, decomposed) == (False, None)
        assert await email_auth.check_password(first, new_password + "!") == (False, None)

    asyncio.run(run())
