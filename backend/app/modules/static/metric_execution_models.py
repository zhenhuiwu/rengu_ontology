"""Encrypted, immutable inputs captured by an actual metric execution."""

from datetime import datetime

from sqlalchemy import DateTime, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.types import JsonType


class MetricInputSnapshot(Base):
    __tablename__ = "metric_input_snapshot"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    metric_code: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    metric_version: Mapped[str] = mapped_column(String(32), nullable=False)
    actor_id: Mapped[str] = mapped_column(String(128), nullable=False)
    purpose: Mapped[str | None] = mapped_column(String(128))
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    input_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_cipher: Mapped[str] = mapped_column(Text, nullable=False)
    proof: Mapped[dict] = mapped_column(JsonType, nullable=False)
