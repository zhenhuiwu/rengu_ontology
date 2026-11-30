"""Owned bounded task checkpoints, separate from direct QA."""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, CodeMixin, IdMixin, MutableTableMixin
from app.db.types import JsonType


class QaTask(CodeMixin, MutableTableMixin, Base):
    __tablename__ = "qa_task"
    __table_args__ = (
        UniqueConstraint("owner_id", "request_key"),
        CheckConstraint(
            "state IN ('queued','running','waiting_input','blocked','budget_exhausted',"
            "'completed','failed','cancelled','paused','waiting_confirmation','waiting_action','unknown')",
            name="qa_task_state",
        ),
        CheckConstraint(
            "(task_type='relationship-integrity-v1' AND reads_used BETWEEN 0 AND 8) OR "
            "(task_type='goal-agent-v1' AND reads_used >= 0 AND (context ? 'goalRuntime' OR reads_used <= 24))",
            name="qa_task_reads",
        ),
        CheckConstraint(
            "model_calls_used >= 0 AND (context ? 'goalRuntime' OR model_calls_used <= 12)",
            name="qa_task_models",
        ),
        CheckConstraint(
            "tool_calls_used >= 0 AND (context ? 'goalRuntime' OR tool_calls_used <= 12)",
            name="qa_task_tools",
        ),
        Index("ix_qa_task_owner_created", "ontology_id", "owner_id", "id"),
        Index("ix_qa_task_claim", "ontology_id", "state", "lease_until", "id"),
        Index("ix_qa_task_wake", "ontology_id", "state", "next_wake_at", "id"),
    )

    owner_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("sys_user.id"), nullable=False)
    owner_code: Mapped[str] = mapped_column(String(64), nullable=False)
    tenant_id: Mapped[str | None] = mapped_column(String(64))
    goal: Mapped[str] = mapped_column(Text, nullable=False)
    task_type: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="relationship-integrity-v1",
        server_default="relationship-integrity-v1",
    )
    goal_revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    context: Mapped[dict] = mapped_column(JsonType, nullable=False, default=dict, server_default="{}")
    relation_id: Mapped[str | None] = mapped_column(String(64))
    read_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="current")
    request_key: Mapped[str] = mapped_column(String(64), nullable=False)
    request_payload: Mapped[dict] = mapped_column(JsonType, nullable=False)
    data_purpose: Mapped[str | None] = mapped_column(String(64))
    contract: Mapped[dict | None] = mapped_column(JsonType)
    state: Mapped[str] = mapped_column(String(32), nullable=False)
    question_id: Mapped[str | None] = mapped_column(String(40))
    reads_used: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    operation_windows: Mapped[dict[str, list[list[int]]]] = mapped_column(
        JsonType, nullable=False, default=dict, server_default="{}",
    )
    model_calls_used: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default="0")
    tool_calls_used: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0, server_default="0")
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_token: Mapped[str | None] = mapped_column(String(32))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_wake_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(80))
    error_message: Mapped[str | None] = mapped_column(Text)


class QaTaskStep(IdMixin, MutableTableMixin, Base):
    __tablename__ = "qa_task_step"
    __table_args__ = (UniqueConstraint("task_id", "kind"),)

    task_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("qa_task.id"), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    operation: Mapped[str | None] = mapped_column(String(32))
    params: Mapped[dict | None] = mapped_column(JsonType)
    goal_revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    state: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    result: Mapped[dict | None] = mapped_column(JsonType)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(80))
    error_message: Mapped[str | None] = mapped_column(Text)
