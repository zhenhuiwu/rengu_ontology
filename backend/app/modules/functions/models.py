"""Function versions are separate from ontology release snapshots."""

from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, Boolean, CheckConstraint, DateTime, Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import AppendOnlyTableMixin, Base, CodeMixin, IdMixin, MutableTableMixin
from app.db.types import JsonType


class Function(CodeMixin, MutableTableMixin, Base):
    __tablename__ = "function"

    name: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    title: Mapped[str] = mapped_column(String(128), nullable=False)
    runtime: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    owner_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("sys_user.id"), nullable=False)
    timeout_s: Mapped[int] = mapped_column(Integer, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    code_text: Mapped[str] = mapped_column(Text, nullable=False)
    sample_in: Mapped[dict[str, Any]] = mapped_column(JsonType, nullable=False)
    sample_out: Mapped[Any | None] = mapped_column(JsonType)
    avg_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    calls_7d: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")


class FnParam(IdMixin, MutableTableMixin, Base):
    __tablename__ = "fn_param"
    __table_args__ = (UniqueConstraint("function_id", "direction", "seq"),)

    function_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("function.id"), nullable=False, index=True
    )
    direction: Mapped[str] = mapped_column(String(3), nullable=False)
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    type: Mapped[str] = mapped_column(String(128), nullable=False)
    obj_type: Mapped[str | None] = mapped_column(String(128))
    desc: Mapped[str] = mapped_column(Text, nullable=False)


class FnUse(IdMixin, MutableTableMixin, Base):
    __tablename__ = "fn_use"

    function_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("function.id"), nullable=False, index=True
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)


class FnVersion(IdMixin, AppendOnlyTableMixin, Base):
    __tablename__ = "fn_version"
    __table_args__ = (UniqueConstraint("function_id", "ver"),)

    function_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("function.id"), nullable=False, index=True
    )
    ver: Mapped[str] = mapped_column(String(32), nullable=False)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    author_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("sys_user.id"), nullable=False)
    note: Mapped[str] = mapped_column(Text, nullable=False)
    snapshot: Mapped[dict[str, Any]] = mapped_column(JsonType, nullable=False)


class FnInvocation(CodeMixin, MutableTableMixin, Base):
    """Durable attempt receipts; payload values and exception text are never retained."""
    __tablename__ = "fn_invocation"
    __table_args__ = (
        Index("ix_fn_invocation_recent", "ontology_id", "function_code", "started_at"),
        CheckConstraint("status IN ('running','succeeded','failed','unknown')", name="invocation_status"),
        CheckConstraint("call_count > 0 AND success_count >= 0 AND failure_count >= 0 AND success_count + failure_count <= call_count", name="invocation_counts"),
    )

    function_code: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    version: Mapped[str] = mapped_column(String(32), nullable=False)
    runtime_mode: Mapped[str] = mapped_column(String(32), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    origin: Mapped[dict[str, Any]] = mapped_column(JsonType, nullable=False)
    actor: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    elapsed_ms: Mapped[int | None] = mapped_column(Integer)
    call_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    success_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    failure_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    input_summary: Mapped[dict[str, Any]] = mapped_column(JsonType, nullable=False)
    result_summary: Mapped[dict[str, Any] | None] = mapped_column(JsonType)
    error_code: Mapped[str | None] = mapped_column(String(64))


class FnJob(CodeMixin, MutableTableMixin, Base):
    __tablename__ = "fn_job"
    __table_args__ = (
        UniqueConstraint("request_key"),
        Index("ix_fn_job_due", "ontology_id", "state", "next_poll_at"),
        CheckConstraint("state IN ('queued','submitting','running','cancel_requested','succeeded','failed','cancelled','unknown')", name="job_state"),
        CheckConstraint("progress IS NULL OR (progress >= 0 AND progress <= 100)", name="job_progress"),
    )

    function_code: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    version: Mapped[str] = mapped_column(String(32), nullable=False)
    snapshot: Mapped[dict] = mapped_column(JsonType, nullable=False)
    actor: Mapped[str] = mapped_column(String(64), nullable=False)
    api_key_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("api_key.id"))
    data_purpose: Mapped[str | None] = mapped_column(String(64))
    origin: Mapped[dict] = mapped_column(JsonType, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    request_key: Mapped[str] = mapped_column(String(64), nullable=False)
    input_enc: Mapped[str] = mapped_column(Text, nullable=False)
    output_enc: Mapped[str | None] = mapped_column(Text)
    invocation_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("fn_invocation.id"), nullable=False)
    invocation: Mapped[FnInvocation] = relationship(lazy="joined")
    state: Mapped[str] = mapped_column(String(32), nullable=False)
    remote_job_id: Mapped[str | None] = mapped_column(String(128))
    progress: Mapped[float | None] = mapped_column(Float)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    claim_token: Mapped[str | None] = mapped_column(String(32))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_poll_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deadline_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(64))
    control_evidence: Mapped[dict] = mapped_column(JsonType,nullable=False,default=dict,server_default=text("'{}'"))
