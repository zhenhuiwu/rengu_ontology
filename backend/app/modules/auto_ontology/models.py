"""Workspace-scoped, author-owned review and application ledger."""

from sqlalchemy import Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, CodeMixin, MutableTableMixin
from app.db.types import JsonType


class BuildPlan(CodeMixin, MutableTableMixin, Base):
    __tablename__ = "ontology_build_plan"
    __table_args__ = (Index("ix_ontology_build_plan_scope_author", "ontology_id", "created_by", "id"),)

    title: Mapped[str] = mapped_column(String(120), nullable=False)
    state: Mapped[str] = mapped_column(String(24), nullable=False, default="pending")
    steps: Mapped[list] = mapped_column(JsonType, nullable=False)
