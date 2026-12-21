from __future__ import annotations

import uuid
from datetime import datetime
from enum import Enum
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Enum as SAEnum,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class JobStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class User(Base):
    """The single internal principal (``users.id``) for every channel.

    ``telegram_id`` is NULL for a future web-only user and is never invented.
    Once written it is immutable (database trigger, migration 20261114_0015).
    """
    __tablename__ = "users"
    __table_args__ = (
        UniqueConstraint("telegram_id", name="users_telegram_id_key"),
        # Target of the composite FK that pins a Telegram identity to this user's own id.
        UniqueConstraint("id", "telegram_id", name="uq_users_id_telegram_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    telegram_id: Mapped[int | None] = mapped_column(BigInteger, unique=True, index=True, nullable=True)
    username: Mapped[str | None] = mapped_column(String(255), nullable=True)
    first_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    last_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow
    )

    tasks: Mapped[list[Task]] = relationship(back_populates="user")
    brand_profile: Mapped[BrandProfile | None] = relationship(
        back_populates="user",
        uselist=False,
    )
    marketing_runs: Mapped[list[MarketingRun]] = relationship(back_populates="user")
    jobs: Mapped[list[Job]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class ExternalIdentity(Base):
    """A verified external identity bound to exactly one ``users.id``.

    Rows are verified-only (``verified_at`` is required). B1a writes Telegram
    rows exclusively from PostgreSQL: the migration backfill and the
    ``users_mirror_telegram_identity`` trigger on user insert. A Telegram row's
    ``(user_id, telegram_id)`` must equal its user's own ``(id, telegram_id)``.
    No ORM relationship is declared; nothing in the AI core navigates it.
    """
    __tablename__ = "external_identities"
    __table_args__ = (
        UniqueConstraint("provider", "subject", name="uq_external_identities_provider_subject"),
        ForeignKeyConstraint(
            ["user_id", "telegram_id"], ["users.id", "users.telegram_id"],
            name="fk_external_identities_user_telegram", ondelete="CASCADE",
        ),
        CheckConstraint(
            "provider ~ '^(telegram|email|oidc:[a-z0-9][a-z0-9._-]{0,58})$'",
            name="ck_external_identities_provider",
        ),
        CheckConstraint(
            "CASE WHEN provider = 'telegram' "
            "THEN telegram_id IS NOT NULL AND telegram_id > 0 AND subject = telegram_id::text "
            "ELSE telegram_id IS NULL AND length(subject) BETWEEN 1 AND 255 AND subject = btrim(subject) END",
            name="ck_external_identities_subject",
        ),
        Index("ix_external_identities_user_id", "user_id"),
        Index("uq_external_identities_email_user", "user_id", unique=True, postgresql_where=text("provider = 'email'")),
        CheckConstraint(
            """provider <> 'email' OR (subject COLLATE "C" ~ '^[!-~]{3,254}$' AND subject = lower(subject COLLATE "C"))""",
            name="ck_external_identities_email_subject",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE", name="fk_external_identities_user_id"), nullable=False,
    )
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    subject: Mapped[str] = mapped_column(String(255), nullable=False)
    telegram_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    verified_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class EmailCredential(Base):
    """Password credential for an existing, verified canonical email identity."""

    __tablename__ = "email_credentials"
    __table_args__ = (
        ForeignKeyConstraint(
            ["identity_provider", "email"], ["external_identities.provider", "external_identities.subject"],
            name="fk_email_credentials_verified_identity", ondelete="CASCADE",
        ),
        CheckConstraint("identity_provider = 'email'", name="ck_email_credentials_provider"),
        CheckConstraint("password_hash LIKE '$argon2id$%'", name="ck_email_credentials_argon2id"),
    )

    email: Mapped[str] = mapped_column(String(254), primary_key=True)
    identity_provider: Mapped[str] = mapped_column(String(64), server_default="email")
    password_hash: Mapped[str] = mapped_column(String(512))
    password_changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    telegram_attachment: Mapped[bool] = mapped_column(server_default=text("false"))


class EmailAuthProof(Base):
    __tablename__ = "email_auth_proofs"
    __table_args__ = (
        CheckConstraint(
            "(kind = 'verify' AND browser_hash IS NOT NULL AND display_name IS NOT NULL "
            "AND credential_at IS NULL AND telegram_session_id IS NULL) "
            "OR (kind = 'reset' AND browser_hash IS NULL AND display_name IS NULL "
            "AND credential_at IS NOT NULL AND telegram_session_id IS NULL) "
            "OR (kind = 'attach' AND browser_hash IS NULL AND display_name IS NULL "
            "AND credential_at IS NULL AND telegram_session_id IS NOT NULL)",
            name="ck_email_proof_purpose",
        ),
        CheckConstraint("created_at < expires_at AND expires_at <= created_at + interval '30 minutes'",
                        name="ck_email_proof_ttl"),
        Index("ix_email_auth_proof_expiry", "expires_at"),
    )

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str] = mapped_column(String(8))
    email: Mapped[str] = mapped_column(String(254))
    browser_hash: Mapped[str | None] = mapped_column(String(64))
    display_name: Mapped[str | None] = mapped_column(String(120))
    credential_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    telegram_session_id: Mapped[int | None] = mapped_column(
        ForeignKey("web_sessions.id", ondelete="CASCADE", name="fk_email_proof_telegram_session"), index=True,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class EmailDeliveryJob(Base):
    __tablename__ = "email_delivery_jobs"
    __table_args__ = (
        CheckConstraint(
            "(state = 'pending' AND ciphertext IS NOT NULL AND lease_until IS NULL) "
            "OR (state IN ('preparing', 'sending') AND ciphertext IS NOT NULL AND lease_until IS NOT NULL) "
            "OR (state IN ('accepted', 'rejected', 'unknown', 'expired', 'exhausted', 'suppressed') "
            "AND ciphertext IS NULL AND lease_until IS NULL)",
            name="ck_email_delivery_state",
        ),
        CheckConstraint("attempts BETWEEN 0 AND 4", name="ck_email_delivery_attempts"),
        Index("ix_email_delivery_due", "state", "available_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    proof_hash: Mapped[str] = mapped_column(
        ForeignKey("email_auth_proofs.token_hash", ondelete="CASCADE"), unique=True,
    )
    state: Mapped[str] = mapped_column(String(12))
    ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary)
    attempts: Mapped[int]
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failure: Mapped[str | None] = mapped_column(String(32))


class AccountLink(Base):
    """Audit record joining two existing owners. Their resources stay with them."""

    __tablename__ = "account_links"
    __table_args__ = (
        CheckConstraint("email_user_id <> telegram_user_id", name="ck_account_link_distinct_owners"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    email_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    telegram_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ActiveAccountLink(Base):
    """An owner can participate in only one active link, regardless of channel."""

    __tablename__ = "active_account_links"
    __table_args__ = (Index("ix_active_account_links_link", "link_id"),)

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True, autoincrement=False)
    link_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("account_links.id"))


class AccountLinkChallenge(Base):
    __tablename__ = "account_link_challenges"
    __table_args__ = (
        CheckConstraint("direction IN ('email', 'telegram')", name="ck_link_challenge_direction"),
        CheckConstraint("created_at < expires_at AND expires_at <= created_at + interval '10 minutes'",
                        name="ck_link_challenge_ttl"),
        CheckConstraint("(email_user_id IS NULL) = (email_session_id IS NULL) "
                        "AND (email_user_id IS NULL) = (password_at IS NULL)", name="ck_link_challenge_email_proof"),
        CheckConstraint("first_telegram_actor IS NULL OR (direction = 'email' AND first_telegram_actor > 0 "
                        "AND telegram_user_id IS NULL AND email_user_id IS NOT NULL)",
                        name="ck_link_challenge_first_telegram"),
        Index("ix_account_link_challenges_expiry", "expires_at"),
    )

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    direction: Mapped[str] = mapped_column(String(8))
    email_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    telegram_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    first_telegram_actor: Mapped[int | None] = mapped_column(BigInteger)
    email_session_id: Mapped[int | None] = mapped_column(ForeignKey("web_sessions.id", ondelete="CASCADE"))
    password_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    previewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class FirstTelegramAttachment(Base):
    __tablename__ = "first_telegram_attachments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["user_id", "telegram_id"], ["users.id", "users.telegram_id"],
            name="fk_first_telegram_attachment_owner", ondelete="CASCADE", deferrable=True, initially="DEFERRED",
        ),
        CheckConstraint("telegram_id > 0", name="ck_first_telegram_attachment_actor"),
    )

    user_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    telegram_id: Mapped[int] = mapped_column(BigInteger, unique=True)
    activated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class OwnedProductSnapshotRecord(Base):
    """Immutable server-generated evidence awaiting explicit caller confirmation."""
    __tablename__ = "owned_product_snapshots"
    __table_args__ = (CheckConstraint("jsonb_typeof(snapshot_json) = 'object'",
                                     name="ck_owned_snapshot_object"),)

    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    request_key: Mapped[str] = mapped_column(String(128), primary_key=True)
    snapshot_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    owned_site_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    snapshot_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class InterpretedRequestRecord(Base):
    """First validated meaning wins for each immutable exact-message revision."""
    __tablename__ = "copilot_interpretations"
    __table_args__ = (
        CheckConstraint("jsonb_typeof(interpretation_json) = 'object'", name="ck_copilot_interpretation_object"),
        CheckConstraint("message_fingerprint ~ '^[0-9a-f]{64}$'", name="ck_copilot_message_fingerprint"),
    )

    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    request_key: Mapped[str] = mapped_column(String(128), primary_key=True)
    message_fingerprint: Mapped[str] = mapped_column(String(64), primary_key=True)
    interpretation_json: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Task(Base):
    __tablename__ = "tasks"
    __table_args__ = (Index("ix_tasks_owner_created", "user_id", "created_at", "id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    agent_type: Mapped[str] = mapped_column(String(50), index=True)
    task_description: Mapped[str] = mapped_column(Text)
    answers: Mapped[Any | None] = mapped_column(JSONB, nullable=True)
    result: Mapped[Any | None] = mapped_column(JSONB, nullable=True)
    web_brand_reference: Mapped[Any | None] = mapped_column(JSONB(none_as_null=True))
    status: Mapped[str] = mapped_column(
        String(32), default="done"
    )  # done / error / running
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=datetime.utcnow
    )

    user: Mapped[User | None] = relationship(back_populates="tasks")


class UserPreferredName(Base):
    __tablename__ = "user_preferred_names"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    display_name: Mapped[str] = mapped_column(String(100))
    last_onboarding_message_id: Mapped[int | None] = mapped_column(BigInteger)


class BrandProfile(Base):
    __tablename__ = "brand_profiles"
    __table_args__ = (UniqueConstraint("user_id", name="brand_profiles_user_id_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id"),
        unique=True,
        index=True,
    )
    brand_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    product_description: Mapped[str | None] = mapped_column(Text, nullable=True)
    audience: Mapped[str | None] = mapped_column(Text, nullable=True)
    tone: Mapped[str | None] = mapped_column(Text, nullable=True)
    goals: Mapped[Any | None] = mapped_column(JSONB, nullable=True)
    channels: Mapped[Any | None] = mapped_column(JSONB, nullable=True)
    extra_json: Mapped[Any | None] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
    )

    user: Mapped[User] = relationship(back_populates="brand_profile")


class NativeMarkerKey(Base):
    """Pin the HMAC key to this database without storing it."""
    __tablename__ = "native_marker_key"
    __table_args__ = (CheckConstraint("id = 1", name="ck_native_marker_key_singleton"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    verifier: Mapped[bytes] = mapped_column(LargeBinary)


class NativeOperationMarker(Base):
    __tablename__ = "native_operation_markers"
    __table_args__ = (Index("ix_native_operation_markers_expiry", "expires_at"),)

    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    tag: Mapped[bytes] = mapped_column(LargeBinary, primary_key=True)
    key_id: Mapped[int] = mapped_column(ForeignKey("native_marker_key.id"))
    expires_at: Mapped[datetime] = mapped_column(DateTime)


class MarketingRun(Base):
    __tablename__ = "marketing_runs"
    __table_args__ = (
        Index("ix_marketing_runs_owner_type_activity", "user_id", "workflow_type", "updated_at", "run_id"),
        Index("ix_marketing_runs_type_created", "workflow_type", "created_at"),
    )

    run_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id"),
        nullable=True,
        index=True,
    )
    workflow_type: Mapped[str] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(32), default="created", index=True)
    current_step: Mapped[str | None] = mapped_column(String(64), nullable=True)
    input_json: Mapped[Any | None] = mapped_column(JSONB, nullable=True)
    state_json: Mapped[Any | None] = mapped_column(JSONB, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
    )

    user: Mapped[User | None] = relationship(back_populates="marketing_runs")
    artifacts: Mapped[list[MarketingArtifact]] = relationship(
        back_populates="run",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    jobs: Mapped[list[Job]] = relationship(
        back_populates="marketing_run",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )


class MarketingArtifact(Base):
    __tablename__ = "marketing_artifacts"
    __table_args__ = (
        UniqueConstraint(
            "run_id",
            "artifact_key",
            name="uq_marketing_artifacts_run_key",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("marketing_runs.run_id", ondelete="CASCADE"),
        index=True,
    )
    artifact_key: Mapped[str] = mapped_column(String(128))
    artifact_type: Mapped[str] = mapped_column(String(64), index=True)
    step: Mapped[str | None] = mapped_column(String(64), nullable=True)
    payload_json: Mapped[Any] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
    )

    run: Mapped[MarketingRun] = relationship(back_populates="artifacts")


class OrchestrationPlanRecord(Base):
    """Immutable execution document; lifecycle state stays in runs/jobs/artifacts."""
    __tablename__ = "orchestration_plans"
    __table_args__ = (
        CheckConstraint("revision > 0", name="ck_orchestration_revision"),
        CheckConstraint("status IN ('active', 'superseded')", name="ck_orchestration_plan_status"),
        CheckConstraint("jsonb_typeof(compiled_plan_json) = 'object'", name="ck_orchestration_plan_object"),
        UniqueConstraint("run_id", "source_plan_id", name="uq_orchestration_source"),
        UniqueConstraint("run_id", "compiled_plan_fingerprint", name="uq_orchestration_fingerprint"),
        Index("uq_orchestration_active", "run_id", unique=True, postgresql_where=text("status = 'active'")),
    )
    run_id: Mapped[str] = mapped_column(String(64), ForeignKey("marketing_runs.run_id", ondelete="CASCADE"), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_plan_id: Mapped[str] = mapped_column(String(64))
    compiled_plan_fingerprint: Mapped[str] = mapped_column(String(64))
    registry_version: Mapped[str] = mapped_column(String(32))
    compiled_plan_json: Mapped[Any] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        CheckConstraint(
            "job_id ~ '^[0-9a-f]{32}$'",
            name="ck_jobs_job_id_format",
        ),
        CheckConstraint(
            "kind ~ '^[a-z][a-z0-9_.-]{0,63}$'",
            name="ck_jobs_kind_format",
        ),
        CheckConstraint(
            "workflow_step IS NULL "
            "OR workflow_step ~ '^[a-z][a-z0-9_.-]{0,63}$'",
            name="ck_jobs_workflow_step_format",
        ),
        CheckConstraint(
            "marketing_run_id IS NULL OR user_id IS NULL",
            name="ck_jobs_exclusive_owner",
        ),
        CheckConstraint(
            "workflow_step IS NULL OR marketing_run_id IS NOT NULL",
            name="ck_jobs_step_requires_run",
        ),
        CheckConstraint(
            "status IN ('pending', 'running', 'succeeded', 'failed')",
            name="ck_jobs_status",
        ),
        CheckConstraint(
            "version >= 0",
            name="ck_jobs_version_nonnegative",
        ),
        CheckConstraint(
            "jsonb_typeof(payload_json) = 'object'",
            name="ck_jobs_payload_object",
        ),
        CheckConstraint(
            "result_json IS NULL OR jsonb_typeof(result_json) = 'object'",
            name="ck_jobs_result_object",
        ),
        CheckConstraint(
            r"""
            (
                status = 'pending'
                AND started_at IS NULL
                AND completed_at IS NULL
                AND result_json IS NULL
                AND error IS NULL
            )
            OR (
                status = 'running'
                AND started_at IS NOT NULL
                AND completed_at IS NULL
                AND result_json IS NULL
                AND error IS NULL
            )
            OR (
                status = 'succeeded'
                AND started_at IS NOT NULL
                AND completed_at IS NOT NULL
                AND result_json IS NOT NULL
                AND error IS NULL
            )
            OR (
                status = 'failed'
                AND started_at IS NOT NULL
                AND completed_at IS NOT NULL
                AND result_json IS NULL
                AND error IS NOT NULL
                AND btrim(error, E'\x09\x0A\x0B\x0C\x0D\x20') <> ''
            )
            """,
            name="ck_jobs_lifecycle",
        ),
        CheckConstraint(
            """
            updated_at >= created_at
            AND (started_at IS NULL OR started_at >= created_at)
            AND (
                completed_at IS NULL
                OR (
                    started_at IS NOT NULL
                    AND completed_at >= started_at
                )
            )
            AND (
                (status = 'pending' AND updated_at = created_at)
                OR (status = 'running' AND updated_at = started_at)
                OR (
                    status IN ('succeeded', 'failed')
                    AND updated_at = completed_at
                )
            )
            """,
            name="ck_jobs_timestamp_order",
        ),
        Index(
            "ix_jobs_run_created_job",
            "marketing_run_id",
            "created_at",
            "job_id",
        ),
        Index(
            "ix_jobs_status_created_job",
            "status",
            "created_at",
            "job_id",
        ),
    )

    job_id: Mapped[str] = mapped_column(
        String(32),
        primary_key=True,
        default=lambda: uuid.uuid4().hex,
    )
    user_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=True,
    )
    marketing_run_id: Mapped[str | None] = mapped_column(
        String(64),
        ForeignKey("marketing_runs.run_id", ondelete="CASCADE"),
        nullable=True,
    )
    workflow_step: Mapped[str | None] = mapped_column(String(64), nullable=True)
    kind: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[JobStatus] = mapped_column(
        SAEnum(
            JobStatus,
            native_enum=False,
            create_constraint=False,
            validate_strings=True,
            values_callable=lambda values: [value.value for value in values],
            length=32,
        ),
        nullable=False,
        default=JobStatus.PENDING,
        server_default=text("'pending'"),
    )
    version: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default=text("0"),
    )
    payload_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    result_json: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB(none_as_null=True),
        nullable=True,
    )
    error: Mapped[str | None] = mapped_column(String(4000), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    user: Mapped[User | None] = relationship(back_populates="jobs")
    marketing_run: Mapped[MarketingRun | None] = relationship(
        back_populates="jobs"
    )


class TaskSessionRecord(Base):
    __tablename__ = "task_sessions"
    __table_args__ = (
        CheckConstraint(
            "(finalization_token IS NULL) = (finalization_lease_until IS NULL)",
            name="ck_task_session_claim_pair",
        ),
        CheckConstraint(
            "completed_response IS NULL OR finalization_token IS NULL",
            name="ck_task_session_completed_unclaimed",
        ),
    )

    completed_response: Mapped[Any | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
    finalization_token: Mapped[str | None] = mapped_column(String(32), nullable=True)
    finalization_lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    session_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(128), index=True, default="anonymous")
    agent_type: Mapped[str] = mapped_column(String(50), index=True)
    task_description: Mapped[str] = mapped_column(Text)
    mode: Mapped[str] = mapped_column(String(32), default="text")
    answers: Mapped[Any | None] = mapped_column(JSONB, nullable=True)
    web_brand_reference: Mapped[Any | None] = mapped_column(JSONB(none_as_null=True))
    questions_asked: Mapped[int] = mapped_column(Integer, default=0)
    request_id: Mapped[str] = mapped_column(String(64), default="-")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
    )


class Conversation(Base):
    __tablename__ = "conversations"

    user_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    facts_json: Mapped[Any | None] = mapped_column(JSONB, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    messages: Mapped[list[Message]] = relationship(back_populates="conversation")


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(128), ForeignKey("conversations.user_id"), index=True
    )
    role: Mapped[str] = mapped_column(String(32))
    text: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    conversation: Mapped[Conversation] = relationship(back_populates="messages")


class UrlCache(Base):
    __tablename__ = "url_cache"

    url: Mapped[str] = mapped_column(String(2048), primary_key=True)
    extracted_text_hash: Mapped[str] = mapped_column(String(128))
    summary_json: Mapped[Any | None] = mapped_column(JSONB, nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class GraphResponseCheckpoint(Base):
    __tablename__ = "graph_response_checkpoints"
    __table_args__ = (
        CheckConstraint("expires_at > created_at", name="ck_graph_checkpoint_expiry"),
        CheckConstraint("octet_length(ciphertext) BETWEEN 17 AND 524304", name="ck_graph_checkpoint_size"),
    )

    job_id: Mapped[str] = mapped_column(ForeignKey("jobs.job_id", ondelete="CASCADE"), primary_key=True)
    call_id: Mapped[str] = mapped_column(String(32), unique=True)
    codec: Mapped[int] = mapped_column(Integer)
    key_id: Mapped[str] = mapped_column(String(48))
    nonce: Mapped[bytes] = mapped_column(LargeBinary(12))
    ciphertext: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class PositioningVerification(Base):
    __tablename__ = "positioning_verifications"

    job_id: Mapped[str] = mapped_column(
        ForeignKey("jobs.job_id", ondelete="CASCADE"), primary_key=True,
    )
    state: Mapped[str] = mapped_column(String(24), nullable=False)
    checkpoint: Mapped[dict] = mapped_column(JSONB, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class JobExecution(Base):
    """Lease/retry metadata for the fixed workflow, separate from Job lifecycle."""
    __tablename__ = "job_executions"
    __table_args__ = (
        CheckConstraint("attempts >= 0", name="ck_execution_attempts"),
        CheckConstraint("(claim_token IS NULL) = (lease_until IS NULL)", name="ck_execution_lease"),
        Index("ix_execution_due", "available_at", "lease_until"),
    )
    job_id: Mapped[str] = mapped_column(ForeignKey("jobs.job_id", ondelete="CASCADE"), primary_key=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    claim_token: Mapped[str | None] = mapped_column(String(32), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class WorkerAdmission(Base):
    """One durable admission barrier shared by both worker lanes."""
    __tablename__ = "worker_admission"
    __table_args__ = (
        CheckConstraint("id = 'workers'", name="ck_worker_admission_singleton"),
        CheckConstraint("epoch >= 0", name="ck_worker_admission_epoch"),
    )
    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    paused: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    epoch: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")


class WorkerAttempt(Base):
    """Retained until this attempt unwinds, even if its Job lease is replaced."""
    __tablename__ = "worker_attempts"
    job_id: Mapped[str] = mapped_column(ForeignKey("jobs.job_id", ondelete="CASCADE"), primary_key=True)
    claim_token: Mapped[str] = mapped_column(String(32), primary_key=True)


class WorkflowDelivery(Base):
    __tablename__ = "workflow_deliveries"
    __table_args__ = (
        UniqueConstraint("job_id", "part", name="uq_delivery_job_part"),
        CheckConstraint("status IN ('pending', 'sending', 'delivered', 'failed')", name="ck_delivery_status"),
        CheckConstraint("attempts >= 0 AND part >= 0", name="ck_delivery_counters"),
        CheckConstraint("(claim_token IS NULL) = (lease_until IS NULL)", name="ck_delivery_lease"),
        Index("ix_delivery_due", "status", "available_at"),
    )
    delivery_id: Mapped[str] = mapped_column(String(32), primary_key=True, default=lambda: uuid.uuid4().hex)
    job_id: Mapped[str] = mapped_column(ForeignKey("jobs.job_id", ondelete="CASCADE"), index=True)
    part: Mapped[int] = mapped_column(Integer)
    payload_json: Mapped[Any] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(16), default="pending", server_default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    claim_token: Mapped[str | None] = mapped_column(String(32), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    telegram_message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    error: Mapped[str | None] = mapped_column(String(255), nullable=True)


class ProjectSession(Base):
    """A source-owned discussion thread; source artifacts remain authoritative."""
    __tablename__ = "project_sessions"
    __table_args__ = (
        UniqueConstraint("owner_id", "public_id", name="uq_project_session_owner_source"),
        CheckConstraint("mode IN ('mentor', 'project_chat')", name="ck_project_session_mode"),
    )
    session_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    public_id: Mapped[str] = mapped_column(String(80))
    source_type: Mapped[str] = mapped_column(String(16))
    source_id: Mapped[str] = mapped_column(String(128))
    title: Mapped[str] = mapped_column(String(255))
    mode: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_activity_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ActiveProjectBinding(Base):
    """CAS version is retained on deactivation so old buttons never regain authority."""
    __tablename__ = "active_project_bindings"
    __table_args__ = (
        CheckConstraint("version >= 0", name="ck_active_project_version"),
        CheckConstraint("actor_id = chat_id AND actor_id > 0", name="ck_active_project_private"),
    )
    actor_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    chat_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    session_id: Mapped[str | None] = mapped_column(ForeignKey("project_sessions.session_id", ondelete="SET NULL"), nullable=True)
    version: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    last_activity_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ProjectDiscussionTurn(Base):
    """Committed execution identity survives restarts; unknown outcomes fail closed."""
    __tablename__ = "project_discussion_turns"
    __table_args__ = (
        UniqueConstraint("actor_id", "request_key", name="uq_project_turn_actor_request"),
        CheckConstraint("status IN ('running', 'completed', 'unknown')", name="ck_project_turn_status"),
        CheckConstraint("(status = 'completed') = (reply IS NOT NULL)", name="ck_project_turn_result"),
        Index("ix_project_turn_session_created", "session_id", "created_at", "turn_id"),
    )
    turn_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("project_sessions.session_id", ondelete="CASCADE"))
    actor_id: Mapped[int] = mapped_column(BigInteger)
    request_key: Mapped[str] = mapped_column(String(128))
    fingerprint: Mapped[str] = mapped_column(String(64))
    question: Mapped[str] = mapped_column(Text)
    reply: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

class LoginToken(Base):
    """Single-purpose Telegram web login. Only digests cross the DB boundary."""
    __tablename__ = "auth_tokens"
    __table_args__ = (
        CheckConstraint("created_at < expires_at AND expires_at <= created_at + interval '10 minutes'",
                        name="ck_auth_token_ttl"),
        Index("ix_auth_tokens_user_created", "user_id", "created_at"),
        Index("ix_auth_tokens_expiry", "expires_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class BrowserAttempt(Base):
    __tablename__ = "browser_attempts"

    token_id: Mapped[int] = mapped_column(ForeignKey("auth_tokens.id", ondelete="CASCADE"),
                                          primary_key=True, autoincrement=False)
    cookie_hash: Mapped[str] = mapped_column(String(64), unique=True)
    code_hash: Mapped[str] = mapped_column(String(64), unique=True)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WebSession(Base):
    __tablename__ = "web_sessions"
    __table_args__ = (
        CheckConstraint("created_at < idle_expires_at AND idle_expires_at <= absolute_expires_at",
                        name="ck_web_session_ttl"),
        Index("ix_web_sessions_idle_expiry", "idle_expires_at"),
        Index("ix_web_sessions_user_id", "user_id"),
        CheckConstraint("proof_method IN ('telegram', 'email')", name="ck_web_session_proof_method"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    proof_method: Mapped[str] = mapped_column(String(8), server_default="telegram")
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    idle_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    absolute_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Organization(Base):
    __tablename__ = "organizations"
    __table_args__ = (
        UniqueConstraint("id", "personal_user_id", name="uq_org_personal_pair"),
        CheckConstraint("length(btrim(name)) > 0", name="organizations_name_check"),
        CheckConstraint("(kind = 'personal' AND personal_user_id IS NOT NULL) OR "
                        "(kind = 'team' AND personal_user_id IS NULL)", name="ck_organization_kind"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(8))
    personal_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Membership(Base):
    __tablename__ = "memberships"
    __table_args__ = (
        CheckConstraint("role IN ('owner','editor','viewer')", name="memberships_role_check"),
        CheckConstraint("version >= 1", name="memberships_version_check"),
        Index("ix_memberships_user_id", "user_id"),
    )

    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    role: Mapped[str] = mapped_column(String(8))
    version: Mapped[int] = mapped_column(BigInteger, server_default=text("1"))
    joined_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Project(Base):
    __tablename__ = "projects"
    __table_args__ = (
        UniqueConstraint("id", "org_id"),
        UniqueConstraint("created_by", "request_key"),
        ForeignKeyConstraint(["org_id", "default_for_user"], ["organizations.id", "organizations.personal_user_id"]),
        CheckConstraint("version > 0", name="projects_version_check"),
        CheckConstraint("status IN ('draft','active','archived')", name="projects_status_check"),
        CheckConstraint("color IN ('teal','violet','coral','amber','blue','green')", name="projects_color_check"),
        Index("ix_projects_org_updated", "org_id", "updated_at", "id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    default_for_user: Mapped[int | None] = mapped_column(unique=True)
    name: Mapped[str] = mapped_column(String(120))
    status: Mapped[str] = mapped_column(String(8), server_default="active")
    color: Mapped[str | None] = mapped_column(String(8))
    version: Mapped[int] = mapped_column(BigInteger, server_default=text("1"))
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id", deferrable=True, initially="DEFERRED"))
    request_key: Mapped[uuid.UUID | None]
    request_hash: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class WorkspaceThread(Base):
    __tablename__ = "workspace_threads"
    __table_args__ = (
        ForeignKeyConstraint(["project_id", "org_id"], ["projects.id", "projects.org_id"], ondelete="CASCADE"),
        UniqueConstraint("created_by", "request_key"),
        CheckConstraint("kind = 'copilot'", name="ck_workspace_thread_kind"),
        CheckConstraint("title IS NULL OR length(btrim(title)) > 0", name="ck_workspace_thread_title"),
        CheckConstraint("(request_key IS NULL) = (request_hash IS NULL)", name="ck_workspace_thread_request"),
        Index("ix_workspace_threads_project_updated", "project_id", text("updated_at DESC"), "id",
              postgresql_where=text("deleted_at IS NULL")),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    project_id: Mapped[uuid.UUID]
    org_id: Mapped[uuid.UUID]
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id", deferrable=True, initially="DEFERRED"))
    kind: Mapped[str] = mapped_column(String(8))
    title: Mapped[str | None] = mapped_column(String(200))
    request_key: Mapped[uuid.UUID | None]
    request_hash: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WorkspaceMessage(Base):
    __tablename__ = "workspace_messages"
    __table_args__ = (
        UniqueConstraint("thread_id", "seq"),
        UniqueConstraint("author_id", "request_key", "revision"),
        UniqueConstraint("id", "thread_id", name="uq_workspace_message_thread"),
        CheckConstraint("seq >= 1 AND revision BETWEEN 1 AND 20", name="ck_workspace_message_sequence"),
        CheckConstraint("jsonb_typeof(input_json) = 'object'", name="ck_workspace_message_input"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    thread_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspace_threads.id", ondelete="CASCADE"))
    author_id: Mapped[int] = mapped_column(ForeignKey("users.id", deferrable=True, initially="DEFERRED"))
    seq: Mapped[int] = mapped_column(BigInteger)
    request_key: Mapped[str] = mapped_column(String(38))
    revision: Mapped[int]
    input_json: Mapped[dict] = mapped_column(JSONB)
    generation_context: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    core_claimed: Mapped[bool] = mapped_column(server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())



class WorkspaceResultSnapshot(Base):
    __tablename__ = "workspace_result_snapshots"
    __table_args__ = (
        ForeignKeyConstraint(["request_id", "thread_id"], ["workspace_messages.id", "workspace_messages.thread_id"],
                             ondelete="CASCADE"),
        UniqueConstraint("thread_id", "seq"),
        CheckConstraint("seq >= 1", name="ck_workspace_snapshot_sequence"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    assistant_id: Mapped[uuid.UUID] = mapped_column(unique=True)
    request_id: Mapped[uuid.UUID] = mapped_column(unique=True)
    thread_id: Mapped[uuid.UUID]
    seq: Mapped[int] = mapped_column(BigInteger)
    state: Mapped[str] = mapped_column(String(32))
    kind: Mapped[str] = mapped_column(String(32))
    schema_version: Mapped[str] = mapped_column(String(64))
    writer_version: Mapped[str] = mapped_column(String(80))
    payload_hash: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict] = mapped_column(JSONB)
    run_id: Mapped[str | None] = mapped_column(String(64))
    source_completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LinkedTelegramBrandSelection(Base):
    __tablename__ = "linked_telegram_brand_selections"

    link_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("account_links.id", ondelete="CASCADE"), primary_key=True)
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)


class PrincipalTelegramBrandSelection(Base):
    __tablename__ = "principal_telegram_brand_selections"

    owner_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True, autoincrement=False)
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    proof_key: Mapped[str] = mapped_column(String(96))


class ProjectBrand(Base):
    __tablename__ = "project_brands"
    __table_args__ = (
        ForeignKeyConstraint(["project_id", "org_id"], ["projects.id", "projects.org_id"], ondelete="CASCADE"),
        CheckConstraint("version > 0", name="project_brands_version_check"),
        CheckConstraint("(imported_at IS NULL) = (imported_by IS NULL)", name="project_brands_check"),
    )

    project_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    org_id: Mapped[uuid.UUID]
    version: Mapped[int] = mapped_column(BigInteger, server_default=text("1"))
    brand_name: Mapped[str | None] = mapped_column(String(255))
    product_description: Mapped[str | None] = mapped_column(String(4000))
    audience: Mapped[str | None] = mapped_column(String(4000))
    tone: Mapped[str | None] = mapped_column(String(4000))
    goals: Mapped[list] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    channels: Mapped[list] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    extra_json: Mapped[dict] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    source_profile_id: Mapped[int | None]
    imported_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", deferrable=True, initially="DEFERRED"))
    imported_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", deferrable=True, initially="DEFERRED"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ProjectDocument(Base):
    __tablename__ = "project_documents"
    __table_args__ = (
        ForeignKeyConstraint(["project_id", "org_id"], ["projects.id", "projects.org_id"], ondelete="CASCADE"),
        UniqueConstraint("created_by", "request_key"),
        CheckConstraint("length(btrim(title)) > 0 AND version >= 1", name="ck_project_documents_current"),
        CheckConstraint("(source_result_id IS NULL) = (source_payload_sha256 IS NULL)",
                        name="ck_project_documents_source"),
        Index("ix_project_documents_project_updated", "project_id", text("updated_at DESC"), "id",
              postgresql_where=text("deleted_at IS NULL")),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    project_id: Mapped[uuid.UUID]
    org_id: Mapped[uuid.UUID]
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id", deferrable=True, initially="DEFERRED"))
    title: Mapped[str] = mapped_column(String(200))
    version: Mapped[int] = mapped_column(BigInteger, server_default=text("1"))
    request_key: Mapped[uuid.UUID]
    request_hash: Mapped[str] = mapped_column(String(64))
    source_result_id: Mapped[uuid.UUID | None]
    source_payload_sha256: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ProjectDocumentRevision(Base):
    __tablename__ = "project_document_revisions"
    __table_args__ = (
        ForeignKeyConstraint(["document_id", "restored_from"], ["project_document_revisions.document_id",
                             "project_document_revisions.version"]),
        CheckConstraint("version >= 1 AND (restored_from IS NULL OR restored_from < version)",
                        name="ck_project_document_revisions_version"),
        CheckConstraint("length(btrim(title)) > 0 AND length(markdown) <= 100000",
                        name="ck_project_document_revisions_content"),
    )

    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("project_documents.id", ondelete="CASCADE"),
                                                  primary_key=True)
    version: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    markdown: Mapped[str] = mapped_column(Text)
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id", deferrable=True, initially="DEFERRED"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    restored_from: Mapped[int | None] = mapped_column(BigInteger)


class OrganizationEntitlement(Base):
    __tablename__ = "organization_entitlements"
    __table_args__ = (
        CheckConstraint("daily_requests IS NULL OR daily_requests >= 0", name="ck_entitlement_requests"),
        CheckConstraint("daily_images IS NULL OR daily_images >= 0", name="ck_entitlement_images"),
    )

    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    daily_requests: Mapped[int | None]
    daily_images: Mapped[int | None]
    require_member_beta: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))


class ProviderSpendBudget(Base):
    """The operator-authorized spending envelope shared by all production lanes."""

    __tablename__ = "provider_spend_budgets"
    __table_args__ = (
        CheckConstraint(
            "id = 1 AND limit_microusd >= 0 AND held_microusd >= 0 AND charged_microusd >= 0",
            name="ck_provider_spend_budget_amounts",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    limit_microusd: Mapped[int] = mapped_column(BigInteger)
    held_microusd: Mapped[int] = mapped_column(BigInteger)
    charged_microusd: Mapped[int] = mapped_column(BigInteger)
    blocked: Mapped[bool]


class ProviderSpendReservation(Base):
    """One physical provider POST with its own immutable pricing snapshot."""

    __tablename__ = "provider_spend_reservations"
    __table_args__ = (
        CheckConstraint(
            "max_microusd > 0 AND (charged_microusd IS NULL OR charged_microusd >= 0)",
            name="ck_provider_spend_reservation_amounts",
        ),
    )

    call_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(5))
    model: Mapped[str] = mapped_column(String(120))
    max_microusd: Mapped[int] = mapped_column(BigInteger)
    input_rate: Mapped[int | None] = mapped_column(BigInteger)
    output_rate: Mapped[int | None] = mapped_column(BigInteger)
    charged_microusd: Mapped[int | None] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class WorkspaceProviderUsage(Base):
    __tablename__ = "workspace_provider_usage"
    __table_args__ = (
        ForeignKeyConstraint(["project_id", "org_id"], ["projects.id", "projects.org_id"], ondelete="CASCADE"),
        Index("ix_workspace_usage_org_started", "org_id", "started_at"),
        CheckConstraint("kind IN ('text','image')", name="ck_workspace_usage_kind"),
        CheckConstraint("origin_channel IN ('web', 'telegram')", name="ck_workspace_usage_channel"),
    )

    call_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    org_id: Mapped[uuid.UUID]
    project_id: Mapped[uuid.UUID]
    request_id: Mapped[uuid.UUID]
    user_id: Mapped[int]
    kind: Mapped[str] = mapped_column(String(8))
    origin_channel: Mapped[str] = mapped_column(String(8), server_default="web")
    execution_route: Mapped[str | None] = mapped_column(String(128))
    requested_model: Mapped[str | None] = mapped_column(String(128))
    actual_model: Mapped[str | None] = mapped_column(String(128))
    run_id: Mapped[str | None] = mapped_column(String(128))
    execution_id: Mapped[str | None] = mapped_column(String(128))
    input_tokens: Mapped[int | None]
    output_tokens: Mapped[int | None]
    cached_input_tokens: Mapped[int | None]
    image_outputs: Mapped[int | None]
    state: Mapped[str] = mapped_column(String(24), server_default="started")
    http_status: Mapped[int | None]
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class OrganizationSubscription(Base):
    __tablename__ = "organization_subscriptions"
    __table_args__ = (
        CheckConstraint("plan = 'beta'", name="ck_subscription_plan"),
        CheckConstraint("state IN ('active', 'paused', 'ended')", name="ck_subscription_state"),
        CheckConstraint("revision >= 1", name="ck_subscription_revision"),
    )

    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"), primary_key=True)
    plan: Mapped[str] = mapped_column(String(32))
    state: Mapped[str] = mapped_column(String(16))
    revision: Mapped[int] = mapped_column(BigInteger)
    last_command_id: Mapped[uuid.UUID]
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class OrganizationMemberBetaGrant(Base):
    __tablename__ = "organization_member_beta_grants"
    __table_args__ = (
        ForeignKeyConstraint(["org_id", "user_id"], ["memberships.org_id", "memberships.user_id"],
                             ondelete="CASCADE"),
        CheckConstraint("membership_version >= 1", name="ck_beta_grant_membership_version"),
    )

    org_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(primary_key=True)
    membership_version: Mapped[int] = mapped_column(BigInteger)
