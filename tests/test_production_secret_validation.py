import pytest
from pydantic import ValidationError

from app.config import Settings


CONFIG = {
    "OPENAI_API_KEY": "provider-configuration-fixture-" * 2,
    "TELEGRAM_BOT_TOKEN": "telegram-configuration-fixture-" * 2,
    "BOT_BACKEND_TOKEN": "bot-configuration-fixture-" * 2,
    "DATABASE_URL": "postgresql+asyncpg://brenvio@fixture.test/db",
    "REDIS_URL": "redis://fixture.test/0",
    "WEB_API_ENABLED": False,
}


@pytest.mark.parametrize("name, value", [
    ("OPENAI_API_KEY", "your_openai_key_here"), ("TELEGRAM_BOT_TOKEN", "test-" * 8),
    ("BOT_BACKEND_TOKEN", "change-me-" * 5), ("DATABASE_URL", "postgresql://test:smm_pass@fixture.test/db"),
])
def test_production_validation_rejects_placeholder_credentials_without_echo(name, value):
    with pytest.raises(ValidationError, match=name) as caught:
        Settings(_env_file=None, DEPLOYMENT_ENV="production", **(CONFIG | {name: value}))
    assert value not in str(caught.value)


def test_production_credentials_are_independent_and_local_fixtures_remain_supported():
    Settings(_env_file=None, DEPLOYMENT_ENV="production", **CONFIG)
    with pytest.raises(ValidationError, match="must be independent"):
        Settings(_env_file=None, DEPLOYMENT_ENV="production", **(CONFIG | {"BOT_BACKEND_TOKEN": CONFIG["OPENAI_API_KEY"]}))
    Settings(_env_file=None, DEPLOYMENT_ENV="development", **(CONFIG | {"OPENAI_API_KEY": "test-key"}))
