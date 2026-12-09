"""Per-thread opt-in under one verified Telegram account link."""

from uuid import UUID

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class WorkspaceTelegramShare(Base):
    __tablename__ = "workspace_telegram_shares"

    thread_id: Mapped[UUID] = mapped_column(ForeignKey("workspace_threads.id", ondelete="CASCADE"), primary_key=True)
    owner_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"))
    proof_key: Mapped[str] = mapped_column(String(100))
    write_grant_version: Mapped[UUID | None]


class WorkspaceTelegramDelivery(Base):
    """One trusted private-chat message can create only one canonical Workspace request."""

    __tablename__ = "workspace_telegram_deliveries"
    __table_args__ = (
        CheckConstraint("telegram_actor_id > 0 AND telegram_message_id > 0", name="ck_workspace_telegram_delivery_identity"),
    )

    telegram_actor_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    telegram_message_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    message_id: Mapped[UUID] = mapped_column(ForeignKey("workspace_messages.id", ondelete="CASCADE"), unique=True)


class WorkspaceTelegramOrigin(Base):
    """Stable pointer to accepted, source-owned Telegram messages."""

    __tablename__ = "workspace_telegram_origins"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    thread_id: Mapped[UUID] = mapped_column(ForeignKey("workspace_threads.id", ondelete="CASCADE"), unique=True)
    source_conversation_id: Mapped[str] = mapped_column(String(128), ForeignKey("conversations.user_id", ondelete="CASCADE"))
    source_public_id: Mapped[str] = mapped_column(String(24))
    source_author_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    write_grant_version: Mapped[UUID]
    accepted_through_id: Mapped[int]
