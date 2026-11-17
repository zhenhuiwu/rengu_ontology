from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, CodeMixin, CreatedColumnsMixin, IdMixin, MutableTableMixin
from app.db.types import JsonType


class BusinessCondition(CodeMixin, MutableTableMixin, Base):
    __tablename__ = "business_condition"
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    object_code: Mapped[str] = mapped_column(String(64), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    retired: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    published_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    draft: Mapped[dict] = mapped_column(JsonType, nullable=False)


class BusinessConditionVersion(IdMixin, Base):
    __tablename__ = "business_condition_version"
    __table_args__ = (UniqueConstraint("condition_id", "version"),)
    condition_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("business_condition.id"), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    definition: Mapped[dict] = mapped_column(JsonType, nullable=False)
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    published_by: Mapped[str] = mapped_column(String(64), nullable=False)


class ConditionObservation(CodeMixin, Base):
    __tablename__ = "condition_observation"
    __table_args__ = (
        Index("ix_condition_observation_subject", "ontology_id", "object_code", "object_id", "id"),
        Index("ix_observation_global_live", text("(result->'globalDependencyObjectTypes')"), postgresql_using="gin", postgresql_where=text("invalidated_at IS NULL")),
        Index("ix_observation_fields_live", text("(result->'facts')"), postgresql_using="gin", postgresql_where=text("invalidated_at IS NULL")),
    )
    condition_code: Mapped[str] = mapped_column(String(64), nullable=False)
    condition_version: Mapped[int] = mapped_column(Integer, nullable=False)
    object_code: Mapped[str] = mapped_column(String(64), nullable=False)
    object_id: Mapped[str] = mapped_column(String(128), nullable=False)
    actor: Mapped[str] = mapped_column(String(64), nullable=False)
    purpose: Mapped[str | None] = mapped_column(String(64))
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    invalidated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    invalidation_reason: Mapped[str | None] = mapped_column(String(160))
    result: Mapped[dict] = mapped_column(JsonType, nullable=False)


class FactMaintenance(CreatedColumnsMixin, IdMixin, Base):
    __tablename__ = "condition_fact_maintenance"
    __table_args__ = (UniqueConstraint("actor", "purpose_key"),
        Index("ix_fact_maintenance_due", "ontology_id", "next_run_at", "id", postgresql_where=text("enabled IS TRUE")))
    actor: Mapped[str] = mapped_column(String(64), nullable=False)
    lock_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    tenant_id: Mapped[str | None] = mapped_column(String(64))
    purpose: Mapped[str | None] = mapped_column(String(64))
    purpose_key: Mapped[str] = mapped_column(String(64), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    access_signature: Mapped[str] = mapped_column(String(64), nullable=False)
    condition_cursor: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    object_cursor: Mapped[str | None] = mapped_column(String(128))
    scan_complete: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    next_scan_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    next_run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(String(256))


class MaintainedFact(CodeMixin, Base):
    __tablename__ = "condition_maintained_fact"
    __table_args__ = (
        UniqueConstraint("maintenance_id", "condition_code", "object_id"),
        Index("ix_condition_fact_due", "ontology_id", "maintenance_id", "due_at", "id"),
        Index("ix_condition_fact_subject", "ontology_id", "object_code", "object_id"),
        Index("ix_fact_by_observation", "ontology_id", "observation_id"),
    )
    maintenance_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("condition_fact_maintenance.id"), nullable=False)
    condition_code: Mapped[str] = mapped_column(String(64), nullable=False)
    condition_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    object_code: Mapped[str] = mapped_column(String(64), nullable=False)
    object_id: Mapped[str] = mapped_column(String(128), nullable=False)
    state: Mapped[str] = mapped_column(String(24), nullable=False, default="pending")
    observation_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("condition_observation.id"))
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(String(256))


class FactDependency(IdMixin, Base):
    __tablename__ = "condition_fact_dependency"
    __table_args__ = (Index("ix_condition_fact_dependency_lookup", "ontology_id", "kind", "resource_code", "object_id", "id"),
        Index("ix_fact_dependency_fields", "fields", postgresql_using="gin"),
        Index("ix_fact_dependency_by_fact", "ontology_id", "fact_id"),
        Index("ix_fact_dependency_selector", "ontology_id", "kind", "resource_code", "selector_field", "selector_token", "id"))
    fact_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("condition_maintained_fact.id", ondelete="CASCADE"), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    resource_code: Mapped[str] = mapped_column(String(64), nullable=False)
    object_id: Mapped[str] = mapped_column(String(128), nullable=False, default="*")
    fields: Mapped[list] = mapped_column(JsonType, nullable=False)
    selector: Mapped[dict] = mapped_column(JsonType, nullable=False)
    selector_field: Mapped[str | None] = mapped_column(String(128))
    selector_token: Mapped[str | None] = mapped_column(String(32))
