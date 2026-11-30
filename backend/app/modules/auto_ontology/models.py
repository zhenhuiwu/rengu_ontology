"""Workspace-scoped, author-owned review and application ledger."""

from datetime import datetime
from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import AppendOnlyTableMixin, Base, CodeMixin, IdMixin, MutableTableMixin
from app.db.types import JsonType


class BuildPlan(CodeMixin, MutableTableMixin, Base):
    __tablename__ = "ontology_build_plan"
    __table_args__ = (Index("ix_ontology_build_plan_scope_author", "ontology_id", "created_by", "id"),)

    title: Mapped[str] = mapped_column(String(120), nullable=False)
    state: Mapped[str] = mapped_column(String(24), nullable=False, default="pending")
    steps: Mapped[list] = mapped_column(JsonType, nullable=False)
    specification: Mapped[dict] = mapped_column(JsonType, nullable=False, default=dict, server_default="{}")


class BuildConversation(CodeMixin, MutableTableMixin, Base):
    __tablename__ = "ontology_build_conversation"
    __table_args__ = (UniqueConstraint("created_by", "client_key"),
        Index("ix_build_conversation_author", "ontology_id", "created_by", "id"))

    title: Mapped[str] = mapped_column(String(120), nullable=False)
    client_key: Mapped[str] = mapped_column(String(64), nullable=False)
    create_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    tenant_id: Mapped[str | None] = mapped_column(String(64))
    data_purpose: Mapped[str | None] = mapped_column(String(64))
    plan_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("ontology_build_plan.id"))
    message_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    required_targets: Mapped[list] = mapped_column(JsonType, nullable=False, default=list)
    origin: Mapped[dict] = mapped_column(JsonType, nullable=False, default=dict, server_default="{}")


class BuildMessage(IdMixin, AppendOnlyTableMixin, Base):
    __tablename__ = "ontology_build_message"
    __table_args__ = (UniqueConstraint("conversation_id", "seq"),
        UniqueConstraint("conversation_id", "request_key", "role"),
        Index("ix_build_message_plan", "ontology_id", "plan_id", "conversation_id"))

    conversation_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("ontology_build_conversation.id", ondelete="CASCADE"), nullable=False)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    role: Mapped[str] = mapped_column(String(12), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(String(20), nullable=False, default="chat")
    request_key: Mapped[str] = mapped_column(String(64), nullable=False)
    request_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    plan_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("ontology_build_plan.id"))
    error: Mapped[dict | None] = mapped_column(JsonType)
    trace: Mapped[dict | None] = mapped_column(JsonType, nullable=True)


class BuildJob(CodeMixin, MutableTableMixin, Base):
    __tablename__ = "ontology_build_job"
    __table_args__ = (
        UniqueConstraint("created_by", "request_key"),
        Index("ix_build_job_due", "ontology_id", "state", "next_run_at", "id"),
        Index("uq_build_job_active", "ontology_id", "plan_id", unique=True,
              postgresql_where=text("state IN ('queued','running','cancel_requested')")),
    )
    plan_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("ontology_build_plan.id"), nullable=False)
    tenant_id: Mapped[str | None] = mapped_column(String(64))
    data_purpose: Mapped[str | None] = mapped_column(String(64))
    request_key: Mapped[str] = mapped_column(String(64), nullable=False)
    submitted_version: Mapped[int] = mapped_column(Integer, nullable=False)
    expected_plan_version: Mapped[int] = mapped_column(Integer, nullable=False)
    contract_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    snapshot: Mapped[list] = mapped_column(JsonType, nullable=False)
    state: Mapped[str] = mapped_column(String(24), nullable=False, default="queued")
    epoch: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    completed_steps: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    current_step: Mapped[str | None] = mapped_column(String(40))
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    lease_token: Mapped[str | None] = mapped_column(String(64))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[dict | None] = mapped_column(JsonType)


class BuildJobEvent(IdMixin, AppendOnlyTableMixin, Base):
    __tablename__ = "ontology_build_job_event"
    __table_args__ = (
        Index("ix_build_job_event_job", "ontology_id", "job_id", "id"),
        Index("uq_build_job_cancel_epoch", "ontology_id", "job_id", "epoch", unique=True,
              postgresql_where=text("kind = 'cancel_requested'")),
    )
    job_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("ontology_build_job.id"), nullable=False)
    epoch: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    step_key: Mapped[str | None] = mapped_column(String(40))
    message: Mapped[str] = mapped_column(String(512), nullable=False)
    error: Mapped[dict | None] = mapped_column(JsonType)
