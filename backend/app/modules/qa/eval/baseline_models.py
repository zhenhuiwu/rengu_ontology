from datetime import datetime

from sqlalchemy import DateTime, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, IdMixin
from app.db.types import JsonType


class BaselineRevision(IdMixin, Base):
    __tablename__ = "qa_baseline_revision"
    __table_args__ = (UniqueConstraint("ontology_id", "code", "version"),)
    code: Mapped[str] = mapped_column(String(64))
    version: Mapped[int] = mapped_column(Integer)
    definition: Mapped[dict] = mapped_column(JsonType)
    digest: Mapped[str] = mapped_column(String(64))
    actor: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class BaselineRun(IdMixin, Base):
    __tablename__ = "qa_baseline_run"
    __table_args__ = (UniqueConstraint("ontology_id", "code"), UniqueConstraint("ontology_id", "actor", "request_key"))
    code: Mapped[str] = mapped_column(String(64))
    baseline_code: Mapped[str] = mapped_column(String(64))
    version: Mapped[int] = mapped_column(Integer)
    actor: Mapped[str] = mapped_column(String(64))
    purpose: Mapped[str | None] = mapped_column(String(64))
    request_key: Mapped[str] = mapped_column(String(64))
    request_digest: Mapped[str] = mapped_column(String(64))
    receipt: Mapped[dict] = mapped_column(JsonType)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
