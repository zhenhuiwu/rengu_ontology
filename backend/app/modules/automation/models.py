from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, CodeMixin, IdMixin, MutableTableMixin, OntologyVersionMixin
from app.db.types import JsonType


class Automation(CodeMixin, MutableTableMixin, Base):
    __tablename__ = "automation"

    name: Mapped[str] = mapped_column(String(120), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    enabled: Mapped[bool] = mapped_column(nullable=False, default=True)
    definition: Mapped[dict] = mapped_column(JsonType, nullable=False)


class AutomationRun(CodeMixin, MutableTableMixin, OntologyVersionMixin, Base):
    __tablename__ = "automation_run"
    __table_args__ = (
        UniqueConstraint("request_key"),
        Index("ix_automation_run_scope_state_id", "ontology_id", "state", "id"),
    )

    automation_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("automation.id"), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    actor: Mapped[str] = mapped_column(String(64), nullable=False)
    data_purpose: Mapped[str | None] = mapped_column(String(64))
    request_key: Mapped[str] = mapped_column(String(128), nullable=False)
    state: Mapped[str] = mapped_column(String(32), nullable=False, default="running")
    phase: Mapped[str] = mapped_column(String(16), nullable=False, default="forward")
    definition: Mapped[dict] = mapped_column(JsonType, nullable=False)
    inputs: Mapped[dict] = mapped_column(JsonType, nullable=False)
    origin: Mapped[dict] = mapped_column(JsonType, nullable=False)
    cursor: Mapped[str | None] = mapped_column(String(40))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(80))
    error_message: Mapped[str | None] = mapped_column(Text)


class AutomationStepRun(IdMixin, MutableTableMixin, Base):
    __tablename__ = "automation_step_run"
    __table_args__ = (UniqueConstraint("run_id", "step_key", "phase"),)

    run_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("automation_run.id"), nullable=False, index=True)
    step_key: Mapped[str] = mapped_column(String(40), nullable=False)
    phase: Mapped[str] = mapped_column(String(16), nullable=False, default="forward")
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    state: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    inputs: Mapped[dict | None] = mapped_column(JsonType)
    result: Mapped[dict | None] = mapped_column(JsonType)
    history: Mapped[list] = mapped_column(JsonType, nullable=False, default=list)
    action_run_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("action_run.id"), index=True)
    function_job_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("fn_job.id"), index=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(80))
    error_message: Mapped[str | None] = mapped_column(Text)
