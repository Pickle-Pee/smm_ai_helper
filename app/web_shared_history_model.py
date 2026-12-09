"""Per-thread opt-in under one verified Telegram account link."""

from uuid import UUID

from sqlalchemy import BigInteger, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base


class WorkspaceTelegramShare(Base):
    __tablename__ = "workspace_telegram_shares"

    thread_id: Mapped[UUID] = mapped_column(ForeignKey("workspace_threads.id", ondelete="CASCADE"), primary_key=True)
    owner_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"))
    proof_key: Mapped[str] = mapped_column(String(100))
