"""Workspace scoped interface definitions; JSON stores public stable codes only."""

from sqlalchemy import String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, CodeMixin, MutableTableMixin
from app.db.types import JsonType


class SharedProperty(CodeMixin, MutableTableMixin, Base):
    __tablename__ = "shared_property"

    name: Mapped[str] = mapped_column(String(128), nullable=False)
    type: Mapped[str] = mapped_column(String(32), nullable=False)
    unit: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")


class ObjectInterface(CodeMixin, MutableTableMixin, Base):
    __tablename__ = "object_interface"

    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    parents: Mapped[list] = mapped_column(JsonType, nullable=False, default=list)
    properties: Mapped[list] = mapped_column(JsonType, nullable=False, default=list)
    implementations: Mapped[list] = mapped_column(JsonType, nullable=False, default=list)
    rules: Mapped[list] = mapped_column(JsonType, nullable=False, default=list)
