"""Incremental discovery pointers; authoritative definitions and permissions stay in their services."""

from sqlalchemy import BigInteger, Boolean, Index, String, Text, UniqueConstraint, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, IdMixin


class ResourceIndex(IdMixin, Base):
    __tablename__ = "ontology_resource_index"
    __table_args__ = (
        UniqueConstraint("kind", "code"),
        Index("ix_resource_search_scope", "ontology_id", "kind", "retired", "id"),
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    code: Mapped[str] = mapped_column(String(64), nullable=False)
    label: Mapped[str] = mapped_column(String(256), nullable=False)
    search_text: Mapped[str] = mapped_column(Text, nullable=False)
    revision: Mapped[int] = mapped_column(BigInteger, nullable=False, default=1)
    retired: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class CatalogRevision(IdMixin, Base):
    __tablename__ = "ontology_catalog_revision"
    __table_args__ = (UniqueConstraint("ontology_id"),)
    revision: Mapped[int] = mapped_column(BigInteger, nullable=False, default=1)


Index("ix_resource_search_terms", func.lower(ResourceIndex.search_text).label("search_text_lower"),
    postgresql_using="gin", postgresql_ops={"search_text_lower": "gin_trgm_ops"}, postgresql_where=text("retired IS FALSE"))
