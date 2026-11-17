from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, CodeMixin, IdMixin, MutableTableMixin
from app.db.types import JsonType


class GoalProfile(IdMixin, MutableTableMixin, Base):
    __tablename__ = "qa_goal_profile"
    __table_args__ = (UniqueConstraint("ontology_id"),)
    domain: Mapped[str] = mapped_column(String(32), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    definition: Mapped[dict] = mapped_column(JsonType, nullable=False)


class GoalTrigger(CodeMixin, MutableTableMixin, Base):
    __tablename__ = "qa_goal_trigger"
    owner_code: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    definition: Mapped[dict] = mapped_column(JsonType, nullable=False)
    contract: Mapped[dict] = mapped_column(JsonType, nullable=False)
    data_purpose: Mapped[str | None] = mapped_column(String(64))
    last_error: Mapped[str | None] = mapped_column(Text)


class GoalTriggerReceipt(IdMixin, MutableTableMixin, Base):
    __tablename__ = "qa_goal_trigger_receipt"
    __table_args__ = (
        UniqueConstraint("trigger_id", "event_key"),
        Index("ix_goal_trigger_business", "ontology_id", "trigger_id", "business_key", "id"),
    )
    trigger_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("qa_goal_trigger.id"), nullable=False)
    event_key: Mapped[str] = mapped_column(String(200), nullable=False)
    business_key: Mapped[str] = mapped_column(String(256), nullable=False)
    task_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("qa_task.id"))
    state: Mapped[str] = mapped_column(String(24), nullable=False)
    payload: Mapped[dict] = mapped_column(JsonType, nullable=False)
    error: Mapped[str | None] = mapped_column(Text)


class GoalEventCursor(IdMixin, Base):
    __tablename__ = "qa_goal_event_cursor"
    __table_args__ = (UniqueConstraint("source"),)
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    last_id: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)


class GoalEventSeen(IdMixin, Base):
    __tablename__ = "qa_goal_event_seen"
    __table_args__ = (UniqueConstraint("source","source_id"),)
    source: Mapped[str] = mapped_column(String(16),nullable=False)
    source_id: Mapped[int] = mapped_column(BigInteger,nullable=False)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True),nullable=False)
