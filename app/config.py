from hashlib import sha256
import re
from typing import Annotated, Literal
from urllib.parse import unquote, urlsplit

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings

BotScope = Literal["actor", "identity", "delivery"]
StagingInputDigest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
_PLACEHOLDER_PREFIXES = ("your_", "change-me", "changeme", "replace-me", "test-", "fixture-", "offline-", "dummy-")
_DEFAULT_PASSWORDS = {"password", "smm_pass", "postgres", "redis", "secret", "admin"}


def placeholder(value: str) -> bool:
    lowered = value.strip().casefold()
    return lowered in _DEFAULT_PASSWORDS or lowered.startswith(_PLACEHOLDER_PREFIXES)


StagingAllowance = Annotated[int, Field(strict=True, ge=0, le=1_000_000_000)]


class Settings(BaseSettings):
    DEPLOYMENT_ENV: Literal["development", "staging", "production"] = "development"
    DATABASE_URL: str
    TELEGRAM_BOT_TOKEN: str
    API_BASE_URL: str = "http://localhost:8000"
    BOT_BACKEND_TOKEN: str = ""
    BOT_IDENTITY_TOKEN: SecretStr = SecretStr("")
    BOT_DELIVERY_TOKEN: SecretStr = SecretStr("")
    BOT_SCOPED_AUTH_REQUIRED: bool = False
    RELEASE_BARRIER_STATE_FILE: str = ""
    RELEASE_BARRIER_TOKEN: SecretStr = SecretStr("")
    TELEGRAM_ONBOARDING_ENABLED: bool = False
    TELEGRAM_ONBOARDING_MODE: Literal["cohort", "all-users"] = "cohort"
    TELEGRAM_ONBOARDING_COHORT: frozenset[Annotated[int, Field(strict=True, gt=0, lt=2**63)]] = frozenset()
    WEB_API_ENABLED: bool = False
    WEB_DOCUMENTS_ENABLED: bool = False
    WEB_WORKSPACE_ENABLED: bool = False
    WEB_SHARED_HISTORY_ENABLED: bool = False
    WEB_SHARED_HISTORY_WRITES_ENABLED: bool = False
    WEB_TELEGRAM_ORIGIN_BRIDGE_ENABLED: bool = False
    WEB_WORKSPACE_AUTHENTICATED_DIALOGUE_ENABLED: bool = False
    WEB_WORKSPACE_SYNTHETIC_CONVERSATION_ENABLED: bool = False
    WEB_WORKSPACE_LIVE_SYNTHETIC_STAGING: bool = False
    WEB_WORKSPACE_STAGING_MODELS: frozenset[str] = frozenset()
    WEB_WORKSPACE_STAGING_PAYLOAD_SHA256: frozenset[Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]] = frozenset()
    # No call or monetary allowance is implied by enabling staging.
    WEB_WORKSPACE_STAGING_INPUT_SHA256: frozenset[StagingInputDigest] = frozenset()
    # Required for dynamic staging. Additional ceilings by approved source digest (text, image, microUSD).
    # No operation can authorize a payload, model or spend on its own.
    WEB_WORKSPACE_STAGING_OPERATION_LIMITS: dict[
        StagingInputDigest, tuple[StagingAllowance, StagingAllowance, StagingAllowance]
    ] | None = None
    WEB_WORKSPACE_STAGING_PRIOR_MENTOR_CORPORA: tuple[frozenset[StagingInputDigest], ...] = ()
    WEB_WORKSPACE_STAGING_TEXT_POST_LIMIT: int | None = Field(default=None, ge=0, le=1_000_000)
    WEB_WORKSPACE_STAGING_IMAGE_POST_LIMIT: int | None = Field(default=None, ge=0, le=1_000_000)
    WEB_WORKSPACE_STAGING_SPEND_LIMIT_MICROUSD: int | None = Field(default=None, gt=0, le=1_000_000_000)
    WEB_WORKSPACE_STAGING_MAX_POST_MICROUSD: dict[str, Annotated[int, Field(gt=0, le=1_000_000_000)]] = Field(default_factory=dict)
    WEB_WORKSPACE_IMAGES_ENABLED: bool = False
    WEB_USAGE_ENABLED: bool = False
    WEB_WORKSPACE_DAILY_LIMIT: int = 50
    WEB_TELEGRAM_LOGIN_ENABLED: bool = False
    WEB_EMAIL_AUTH_ENABLED: bool = False
    WEB_ACCOUNT_LINKING_ENABLED: bool = False
    WEB_TELEGRAM_BRAND_SELECTION_ENABLED: bool = False
    WEB_TELEGRAM_BRAND_GENERATION_ENABLED: bool = False
    WEB_EMAIL_ATTACHMENT_ENABLED: bool = False
    WEB_FIRST_TELEGRAM_ATTACHMENT_ENABLED: bool = False
    WEB_EMAIL_SMTP_CA_FILE: str | None = None
    WEB_EMAIL_SMTP_HOST: str = ""
    WEB_EMAIL_SMTP_PORT: int = Field(default=465, ge=1, le=65535)
    WEB_EMAIL_SMTP_USER: SecretStr = SecretStr("")
    WEB_EMAIL_SMTP_PASSWORD: SecretStr = SecretStr("")
    WEB_EMAIL_OUTBOX_KEY: SecretStr = SecretStr("")
    WEB_EMAIL_SENDER: str = ""
    WEB_APP_ORIGIN: str = ""
    WEB_CSRF_SECRET: SecretStr = SecretStr("")
    WEB_AUTH_RATE_LIMIT_SECRET: SecretStr = SecretStr("")
    FORWARDED_ALLOW_IPS: str = ""
    REDIS_URL: str = "redis://redis:6379/0"
    WORKER_CONCURRENCY: int = Field(default=2, ge=1, le=8)
    # Legacy WORKER_CONCURRENCY remains the fixed lane count only.
    GRAPH_WORKER_CONCURRENCY: int = Field(default=1, ge=1, le=8)
    GRAPH_TIMEOUT_SECONDS: int = Field(default=300, ge=5, le=900)
    GRAPH_LEASE_SECONDS: int = Field(default=330, ge=6, le=960)
    GRAPH_CHECKPOINT_ENABLED: bool = False
    GRAPH_CHECKPOINT_KEYS: SecretStr = SecretStr("")
    GRAPH_CHECKPOINT_ACTIVE_KEY: str = ""
    GRAPH_CHECKPOINT_TTL_SECONDS: int = Field(default=3600, ge=1, le=86400)
    RESPONSES_WORKFLOW_GOVERNANCE_ENABLED: bool = False
    RESPONSES_WORKFLOW_MAX_OUTPUT_TOKENS: int = Field(default=192000, ge=1, le=1000000)
    WORKFLOW_TIMEOUT_SECONDS: int = Field(default=240, ge=5, le=900)
    TASK_FINALIZATION_TIMEOUT_SECONDS: int = Field(default=240, ge=5, le=900)

    OPENAI_API_KEY: str = Field(..., min_length=1)
    OPENAI_BASE_URL: str = "https://api.openai.com/v1"
    NATIVE_OPERATION_MARKERS_ENABLED: bool = False
    NATIVE_OPERATION_MARKER_KEY: SecretStr = SecretStr("")
    PROVIDER_DISPATCH_ENABLED: bool = True
    PROVIDER_DISPATCH_STATE_FILE: str = ""
    PROVIDER_JOURNAL_PATH: str = ""
    PROVIDER_JOURNAL_PIN: str = ""
    PROVIDER_RECOVERY_EPOCH: int = Field(default=0, ge=0)
    PROVIDER_SPEND_GUARD_ENABLED: bool = False
    PROVIDER_TEXT_RATES_MICROUSD_PER_MILLION: dict[str, tuple[int, int]] = Field(default_factory=dict)
    PROVIDER_IMAGE_MAX_POST_MICROUSD: dict[str, int] = Field(default_factory=dict)
    WEB_PRIVACY_ERASURE_JOURNAL: str = ""
    WEB_PRIVACY_ERASURE_JOURNAL_KEY: SecretStr = SecretStr("")
    WEB_PRIVACY_ERASURE_MIRROR_SOCKET: str = ""

    # Rollout gate: original server schemas and disabled-by-default provider projection.
    POSITIONING_SCHEMA_PROJECTION_ENABLED: bool = False
    POSITIONING_MINIMAL_PROVIDER_SCHEMA_ENABLED: bool = False
    POSITIONING_PRODUCT_SUPPORT_WIRE_ENABLED: bool = False
    POSITIONING_DURABLE_VERIFICATION_ENABLED: bool = False
    POSITIONING_SUPPORT_SELECTION_WIRE_ENABLED: bool = False
    EXPERIMENTS_SCHEMA_PROJECTION_ENABLED: bool = False
    EXPERIMENTS_STRATEGIC_PARENT_WIRE_ENABLED: bool = False
    EXPERIMENTS_SUPPORT_SELECTION_WIRE_ENABLED: bool = False
    VIRTUAL_CMO_NUMERIC_QUOTE_CATALOG_ENABLED: bool = False
    VIRTUAL_CMO_SUPPORT_SELECTION_WIRE_ENABLED: bool = False
    # AI Core 1.0 release gate: false plans new strategy graphs without the EXPERIMENTS node
    # and records the explicit limitation experiments_disabled. Started graphs keep their plan.
    COPILOT_EXPERIMENTS_ENABLED: bool = True
    COPILOT_MENTOR_STRUCTURED_GROUNDING_ENABLED: bool = Field(
        default_factory=lambda data: data.get("DEPLOYMENT_ENV") == "production",
    )

    DEFAULT_TEXT_MODEL_LIGHT: str = "gpt-6-luna"
    DEFAULT_TEXT_MODEL_HARD: str = "gpt-6-luna"
    GPT6_LUNA_MARKET_REASONING_EFFORT: Literal["low", "medium"] = "medium"
    GPT6_LUNA_POSITIONING_VERIFIER_REASONING_EFFORT: Literal["low", "medium"] = "low"
    DEFAULT_IMAGE_MODEL: str = "gpt-image-2.5-flare"
    FALLBACK_IMAGE_MODEL: str = ""

    IMAGE_STORAGE_PATH: str = "/data/images"
    IMAGE_MAX_ITERS: int = 2

    HTTP_TIMEOUT: float = 60.0
    HTTP_RETRIES: int = 2
    HTTP_BACKOFF: float = 0.5

    def workspace_telegram_sharing_enabled(self) -> bool:
        return (self.WEB_API_ENABLED and self.WEB_EMAIL_AUTH_ENABLED and self.WEB_ACCOUNT_LINKING_ENABLED
                and self.WEB_WORKSPACE_ENABLED and self.WEB_SHARED_HISTORY_ENABLED)

    def workspace_telegram_continuation_enabled(self) -> bool:
        return self.workspace_telegram_sharing_enabled() and self.WEB_SHARED_HISTORY_WRITES_ENABLED

    def workspace_telegram_origin_enabled(self) -> bool:
        return self.workspace_telegram_continuation_enabled() and self.WEB_TELEGRAM_ORIGIN_BRIDGE_ENABLED

    def telegram_onboarding_enabled_for(self, actor: int) -> bool:
        return self.TELEGRAM_ONBOARDING_ENABLED and (
            self.TELEGRAM_ONBOARDING_MODE == "all-users" or actor in self.TELEGRAM_ONBOARDING_COHORT
        )

    def telegram_onboarding_signature(self) -> str:
        if not self.TELEGRAM_ONBOARDING_ENABLED:
            return "disabled"
        if self.TELEGRAM_ONBOARDING_MODE == "all-users":
            return "all-users"
        cohort = ",".join(map(str, sorted(self.TELEGRAM_ONBOARDING_COHORT)))
        return "cohort:" + sha256(cohort.encode()).hexdigest()

    def bot_token(self, scope: BotScope) -> str:
        identity = self.BOT_IDENTITY_TOKEN.get_secret_value()
        delivery = self.BOT_DELIVERY_TOKEN.get_secret_value()
        if self.BOT_SCOPED_AUTH_REQUIRED or identity or delivery:
            return {"actor": self.BOT_BACKEND_TOKEN, "identity": identity, "delivery": delivery}[scope]
        return self.BOT_BACKEND_TOKEN

    @model_validator(mode="after")
    def validate_scoped_bot_credentials(self):
        identity = self.BOT_IDENTITY_TOKEN.get_secret_value()
        delivery = self.BOT_DELIVERY_TOKEN.get_secret_value()
        if self.BOT_SCOPED_AUTH_REQUIRED or identity or delivery:
            bot_tokens = (self.BOT_BACKEND_TOKEN, identity, delivery)
            other_credentials = {
                self.RELEASE_BARRIER_TOKEN.get_secret_value(), self.WEB_CSRF_SECRET.get_secret_value(),
                self.WEB_EMAIL_OUTBOX_KEY.get_secret_value(), self.OPENAI_API_KEY, self.TELEGRAM_BOT_TOKEN,
            }
            if (not all(re.fullmatch(r"[A-Za-z0-9_-]{32,128}", token) for token in bot_tokens)
                    or len(set(bot_tokens)) != len(bot_tokens) or other_credentials.intersection(bot_tokens)):
                raise ValueError("Scoped bot authentication requires three independent credentials")
        return self

    @model_validator(mode="after")
    def graph_execution_window(self):
        if not 0 < self.HTTP_TIMEOUT < self.GRAPH_TIMEOUT_SECONDS < self.GRAPH_LEASE_SECONDS:
            raise ValueError("Require 0 < HTTP_TIMEOUT < GRAPH_TIMEOUT_SECONDS < GRAPH_LEASE_SECONDS")
        return self

    def authenticated_dialogue_enabled(self) -> bool:
        return (self.WEB_WORKSPACE_AUTHENTICATED_DIALOGUE_ENABLED and self.WEB_API_ENABLED
                and self.WEB_WORKSPACE_ENABLED and self.PROVIDER_SPEND_GUARD_ENABLED
                and not self.WEB_WORKSPACE_SYNTHETIC_CONVERSATION_ENABLED
                and not self.WEB_WORKSPACE_LIVE_SYNTHETIC_STAGING)

    @model_validator(mode="after")
    def dialogue_mode(self):
        if self.WEB_WORKSPACE_AUTHENTICATED_DIALOGUE_ENABLED and not self.authenticated_dialogue_enabled():
            raise ValueError("Authenticated dialogue requires Web, Workspace, SQL guard and no synthetic mode")
        if self.DEPLOYMENT_ENV == "production" and (
            self.WEB_WORKSPACE_SYNTHETIC_CONVERSATION_ENABLED or self.WEB_WORKSPACE_LIVE_SYNTHETIC_STAGING
        ):
            raise ValueError("Synthetic dialogue is unavailable in production")
        return self

    @model_validator(mode="after")
    def production_secret_validation(self):
        if self.DEPLOYMENT_ENV != "production":
            return self
        required = {"OPENAI_API_KEY": self.OPENAI_API_KEY, "TELEGRAM_BOT_TOKEN": self.TELEGRAM_BOT_TOKEN}
        if self.BOT_BACKEND_TOKEN:
            required["BOT_BACKEND_TOKEN"] = self.BOT_BACKEND_TOKEN
        for name in ("BOT_IDENTITY_TOKEN", "BOT_DELIVERY_TOKEN"):
            token = getattr(self, name).get_secret_value()
            if token:
                required[name] = token
        if self.WEB_API_ENABLED:
            required["WEB_CSRF_SECRET"] = self.WEB_CSRF_SECRET.get_secret_value()
        if self.WEB_API_ENABLED and self.WEB_EMAIL_AUTH_ENABLED:
            required["WEB_EMAIL_OUTBOX_KEY"] = self.WEB_EMAIL_OUTBOX_KEY.get_secret_value()
        for name, value in required.items():
            if len(value.encode()) < 24 or placeholder(value) or value != value.strip():
                raise ValueError(f"{name} must be a production credential")
        if len(set(required.values())) != len(required):
            raise ValueError("Production credentials must be independent")
        for name, value in (("DATABASE_URL", self.DATABASE_URL), ("REDIS_URL", self.REDIS_URL)):
            try:
                password = urlsplit(value).password
            except ValueError:
                raise ValueError(f"Invalid production {name}") from None
            if password is not None and placeholder(unquote(password)):
                raise ValueError(f"{name} contains a default password")
        return self

    class Config:
        env_file = ".env"
        hide_input_in_errors = True

settings = Settings()


TOKEN_BUDGETS: dict[str, int] = {
    "default": 1200,
    "summary": 1200,
    "facts_json": 1500,
    "qc_json": 1200,
    "image_brief": 1500,
    "copy": 1400,
    "strategy": 2500,
    "analysis": 2500,
    "url_insights_json": 2200,
}

MAX_OUTPUT_TOKENS_CAP: int = 4000
