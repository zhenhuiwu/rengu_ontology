"""ORM models for Unified Model Hub, Routing Profiles, Derived Property Cache, and Function Evals."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import BigInteger, DateTime, Integer, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.types import JsonType


class ModelEndpoint(Base):
    __tablename__ = "ml_model_endpoint"
    __allow_null_ontology_id__ = True

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(64), nullable=False)
    model_key: Mapped[str] = mapped_column(String(128), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    scope: Mapped[str] = mapped_column(String(16), nullable=False, default="ontology")
    ontology_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    model_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    adapter_type: Mapped[str] = mapped_column(String(32), nullable=False)
    provider: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    base_url: Mapped[str] = mapped_column(String(512), nullable=False)
    model_name: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    capabilities_json: Mapped[dict[str, Any]] = mapped_column(JsonType, nullable=False, default=dict)
    adapter_config_json: Mapped[dict[str, Any]] = mapped_column(JsonType, nullable=False, default=dict)
    auth_type: Mapped[str] = mapped_column(String(32), nullable=False, default="none")
    auth_header: Mapped[str] = mapped_column(String(64), nullable=False, default="Authorization")
    auth_cipher: Mapped[str | None] = mapped_column(Text, nullable=True)
    network_allowlist_json: Mapped[list[str]] = mapped_column(JsonType, nullable=False, default=list)
    data_boundary: Mapped[str] = mapped_column(String(24), nullable=False, default="internal_only")
    fallback_model_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    health_status: Mapped[str] = mapped_column(String(16), nullable=False, default="unknown")
    last_latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(300), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    lock_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ModelRoute(Base):
    __tablename__ = "ml_model_route"
    __allow_null_ontology_id__ = True

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ontology_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    slot: Mapped[str] = mapped_column(String(32), nullable=False)
    primary_model_key: Mapped[str] = mapped_column(String(128), nullable=False)
    fallback_model_keys_json: Mapped[list[str]] = mapped_column(JsonType, nullable=False, default=list)
    policy_json: Mapped[dict[str, Any]] = mapped_column(JsonType, nullable=False, default=dict)
    lock_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ObjectDerivedValue(Base):
    __tablename__ = "object_derived_value"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ontology_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    object_type_code: Mapped[str] = mapped_column(String(64), nullable=False)
    object_pk: Mapped[str] = mapped_column(String(255), nullable=False)
    property_api: Mapped[str] = mapped_column(String(64), nullable=False)
    fn_code: Mapped[str] = mapped_column(String(64), nullable=False)
    fn_version: Mapped[str] = mapped_column(String(32), nullable=False)
    value_json: Mapped[Any] = mapped_column(JsonType, nullable=True)
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class FnEvalCase(Base):
    __tablename__ = "fn_eval_case"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ontology_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    function_code: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    input_json: Mapped[dict[str, Any]] = mapped_column(JsonType, nullable=False, default=dict)
    expected_json: Mapped[Any] = mapped_column(JsonType, nullable=True)
    assertion_rule_json: Mapped[dict[str, Any]] = mapped_column(JsonType, nullable=False, default=dict)
    tags_json: Mapped[list[str]] = mapped_column(JsonType, nullable=False, default=list)
    lock_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class FnEvalRun(Base):
    __tablename__ = "fn_eval_run"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ontology_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    code: Mapped[str] = mapped_column(String(64), nullable=False)
    function_code: Mapped[str] = mapped_column(String(64), nullable=False)
    function_version: Mapped[str] = mapped_column(String(32), nullable=False)
    model_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    total_cases: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    passed_cases: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    pass_rate: Mapped[Decimal] = mapped_column(Numeric(6, 4), nullable=False, default=Decimal("0"))
    avg_score: Mapped[Decimal] = mapped_column(Numeric(6, 4), nullable=False, default=Decimal("0"))
    p95_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    results_json: Mapped[list[Any]] = mapped_column(JsonType, nullable=False, default=list)
    created_by: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
