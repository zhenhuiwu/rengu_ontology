"""ORM models for Unified Writeback Overlay & Bi-Temporal Object Instance Ledger."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, IdMixin
from app.db.types import JsonType


class OntologyWritebackOverlay(IdMixin, Base):
    """Active field-level writeback overlay per (ontology_id, object_code, object_pk).

    Provides unified queryable state across both local governed tables (`local`) and
    user-editable external mirrors (`mirror` with `ConflictStrategy.user_edit_wins`).
    """

    __tablename__ = "ontology_writeback_overlay"
    __table_args__ = (UniqueConstraint("object_code", "object_pk"),)

    object_code: Mapped[str] = mapped_column(String(64), nullable=False)
    object_pk: Mapped[str] = mapped_column(String(256), nullable=False)
    storage_kind: Mapped[str] = mapped_column(String(24), nullable=False, default="local")
    op: Mapped[str] = mapped_column(String(24), nullable=False)
    field_values: Mapped[dict] = mapped_column(JsonType, nullable=False)
    base_values: Mapped[dict] = mapped_column(JsonType, nullable=False)
    action_type_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    action_run_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    actor_code: Mapped[str | None] = mapped_column(String(128), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class OntologyBitemporalVersion(IdMixin, Base):
    """Append-only bi-temporal instance version ledger (`[valid_from, valid_to)` + `recorded_at`).

    Supports exact point-in-time (`asOf`) OBDA SQL pushdown unfolding and full before/after
    audit provenance across governed and mirror writebacks.
    """

    __tablename__ = "ontology_bitemporal_version"

    object_code: Mapped[str] = mapped_column(String(64), nullable=False)
    object_pk: Mapped[str] = mapped_column(String(256), nullable=False)
    payload: Mapped[dict] = mapped_column(JsonType, nullable=False)
    changed_fields: Mapped[dict] = mapped_column(JsonType, nullable=False)
    is_deleted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    valid_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    source_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    op: Mapped[str] = mapped_column(String(24), nullable=False)
    action_type_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source_ref: Mapped[str | None] = mapped_column(String(128), nullable=True)
    actor_code: Mapped[str | None] = mapped_column(String(128), nullable=True)
