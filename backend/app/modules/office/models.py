from datetime import datetime

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Index, String, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, CodeMixin, IdMixin, MutableTableMixin
from app.db.types import JsonType


class OfficeProfile(IdMixin, MutableTableMixin, Base):
    __tablename__ = "office_profile"
    __table_args__ = (UniqueConstraint("ontology_id"),)


class OfficeAsset(CodeMixin, MutableTableMixin, Base):
    __tablename__ = "office_asset"
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    location: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    health: Mapped[str] = mapped_column(String(16), nullable=False, default="unknown")
    note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    archived: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class OfficeTicket(CodeMixin, MutableTableMixin, Base):
    __tablename__ = "office_ticket"
    __table_args__ = (
        Index(
            "uq_office_ticket_active_asset",
            "ontology_id",
            "asset_id",
            unique=True,
            postgresql_where=text("status NOT IN ('closed','cancelled')"),
        ),
    )
    asset_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("office_asset.id"), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    priority: Mapped[str] = mapped_column(String(16), nullable=False, default="normal")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="open")
    assignee: Mapped[str | None] = mapped_column(String(64))
    repair_report: Mapped[str] = mapped_column(Text, nullable=False, default="")
    reported_by: Mapped[str | None] = mapped_column(String(64))
    accepted_by: Mapped[str | None] = mapped_column(String(64))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class OfficeOperation(CodeMixin, MutableTableMixin, Base):
    __tablename__ = "office_operation"
    __table_args__ = (UniqueConstraint("request_key"),)
    request_key: Mapped[str] = mapped_column(String(64), nullable=False)
    actor: Mapped[str] = mapped_column(String(64), nullable=False)
    operation: Mapped[str] = mapped_column(String(32), nullable=False)
    request: Mapped[dict] = mapped_column(JsonType, nullable=False)
    result: Mapped[dict] = mapped_column(JsonType, nullable=False)
