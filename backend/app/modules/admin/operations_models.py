"""Shared operational metadata, without business inputs or transport credentials."""

from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, IdMixin
from app.db.types import JsonType


class OpsProcess(Base):
    __tablename__ = "ops_process"
    __table_args__ = (
        CheckConstraint("kind IN ('api','worker')", name="ops_process_kind"),
        CheckConstraint("concurrency >= 0", name="ops_process_concurrency"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    queues: Mapped[list] = mapped_column(JsonType, nullable=False)
    concurrency: Mapped[int] = mapped_column(Integer, nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    heartbeat_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    stopped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    metrics: Mapped[dict] = mapped_column(JsonType, nullable=False)
    pools: Mapped[dict] = mapped_column(JsonType, nullable=False)


class OpsSample(IdMixin, Base):
    __tablename__ = "ops_sample"
    __table_args__ = (
        UniqueConstraint("process_id", "bucket_at"),
        Index("ix_ops_sample_observed_at_id", "observed_at", "id"),
    )

    process_id: Mapped[str] = mapped_column(String(36), ForeignKey("ops_process.id", ondelete="CASCADE"), nullable=False)
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    bucket_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    metrics: Mapped[dict] = mapped_column(JsonType, nullable=False)
    pools: Mapped[dict] = mapped_column(JsonType, nullable=False)
    queues: Mapped[list] = mapped_column(JsonType, nullable=False)
