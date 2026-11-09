from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, CodeMixin, MutableTableMixin
from app.db.types import JsonType


class ObjectCollection(CodeMixin, MutableTableMixin, Base):
    __tablename__ = "object_collection"

    name: Mapped[str] = mapped_column(String(120), nullable=False)
    object_type: Mapped[str] = mapped_column(String(64), nullable=False)
    definition: Mapped[dict] = mapped_column(JsonType, nullable=False)


class DefinitionBranch(CodeMixin, MutableTableMixin, Base):
    __tablename__ = "definition_branch"

    name: Mapped[str] = mapped_column(String(120), nullable=False)
    state: Mapped[str] = mapped_column(String(24), nullable=False, default="open")
    base: Mapped[dict] = mapped_column(JsonType, nullable=False)
    changes: Mapped[dict] = mapped_column(JsonType, nullable=False, default=dict)
    receipt: Mapped[dict | None] = mapped_column(JsonType)


class PackageInstall(CodeMixin, MutableTableMixin, Base):
    __tablename__ = "definition_package_install"

    name: Mapped[str] = mapped_column(String(120), nullable=False)
    state: Mapped[str] = mapped_column(String(24), nullable=False, default="pending")
    manifest: Mapped[dict] = mapped_column(JsonType, nullable=False)
    mapping: Mapped[dict] = mapped_column(JsonType, nullable=False)
    receipts: Mapped[dict] = mapped_column(JsonType, nullable=False, default=dict)
    error: Mapped[dict | None] = mapped_column(JsonType)
