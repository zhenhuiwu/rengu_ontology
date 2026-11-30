"""Persisted user messages and observable assistant operations."""
from datetime import datetime
from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from app.db.base import Base, CodeMixin, IdMixin, MutableTableMixin
from app.db.types import JsonType


class AssistantMessage(CodeMixin, MutableTableMixin, Base):
    __tablename__ = "assistant_message_queue"
    __table_args__ = (UniqueConstraint("created_by", "request_key"), Index("ix_assistant_queue_thread", "ontology_id", "created_by", "channel", "conversation_id", "id"))
    channel: Mapped[str] = mapped_column(String(16), nullable=False)
    conversation_id: Mapped[str] = mapped_column(String(64), nullable=False)
    tenant_id: Mapped[str | None] = mapped_column(String(64))
    data_purpose: Mapped[str | None] = mapped_column(String(64))
    request_key: Mapped[str] = mapped_column(String(64), nullable=False)
    request_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    mode: Mapped[str] = mapped_column(String(16), nullable=False, default="plan")
    state: Mapped[str] = mapped_column(String(24), nullable=False, default="queued")
    execution: Mapped[dict] = mapped_column(JsonType, nullable=False, default=dict)
    result: Mapped[dict] = mapped_column(JsonType, nullable=False, default=dict)
    error: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AssistantProgress(IdMixin, Base):
    __tablename__ = "assistant_message_progress"
    __table_args__ = (Index("ix_assistant_progress_message", "ontology_id", "message_id", "id"),)
    message_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("assistant_message_queue.id", ondelete="CASCADE"), nullable=False)
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    label: Mapped[str] = mapped_column(String(300), nullable=False)
    detail: Mapped[dict | None] = mapped_column(JsonType, nullable=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
