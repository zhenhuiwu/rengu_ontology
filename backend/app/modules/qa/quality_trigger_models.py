"""Owned event bindings and durable event-to-quality-task receipts."""

from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, CodeMixin, IdMixin, MutableTableMixin
from app.db.types import JsonType


class QualityGoalTrigger(CodeMixin, MutableTableMixin, Base):
    __tablename__ = "qa_quality_trigger"
    owner_code: Mapped[str] = mapped_column(String(64), nullable=False)
    tenant_id: Mapped[str | None] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    event_type_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("event_type.id"), nullable=False)
    config: Mapped[dict] = mapped_column(JsonType, nullable=False)
    contract_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    release_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("ontology_release.id"), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    enabled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    data_purpose: Mapped[str | None] = mapped_column(String(64))
    last_error: Mapped[str | None] = mapped_column(Text)


class QualityGoalEvent(IdMixin, MutableTableMixin, Base):
    __tablename__ = "qa_quality_event"
    __table_args__ = (
        UniqueConstraint("trigger_id", "event_id"),
        Index("ix_qa_quality_event_task", "task_id"),
    )
    trigger_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("qa_quality_trigger.id"), nullable=False)
    event_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("event.id"), nullable=False)
    task_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("qa_task.id"))
    state: Mapped[str] = mapped_column(String(24), nullable=False)
    error: Mapped[str | None] = mapped_column(Text)
