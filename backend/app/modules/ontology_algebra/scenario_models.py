from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, CodeMixin, MutableTableMixin
from app.db.types import JsonType


class VirtualScenario(CodeMixin, MutableTableMixin, Base):
    __tablename__ = "qa_virtual_scenario"
    __table_args__ = (Index("ix_qa_virtual_scenario_owner", "ontology_id", "owner_code", "updated_at"),)

    owner_code: Mapped[str] = mapped_column(String(64))
    tenant_id: Mapped[str] = mapped_column(String(64))
    data_purpose: Mapped[str] = mapped_column(String(128), default="")
    name: Mapped[str] = mapped_column(String(100))
    steps: Mapped[list] = mapped_column(JsonType, default=list)
    result: Mapped[dict | None] = mapped_column(JsonType)
    result_access: Mapped[str | None] = mapped_column(String(64))


class VirtualScenarioBatch(CodeMixin, MutableTableMixin, Base):
    __tablename__ = "qa_virtual_scenario_batch"
    __table_args__ = (
        UniqueConstraint("scenario_id", "request_key"),
        UniqueConstraint("scenario_id", "scenario_version"),
        Index("ix_qa_virtual_scenario_batch_due", "ontology_id", "state", "next_poll_at"),
    )

    scenario_id: Mapped[int] = mapped_column(ForeignKey("qa_virtual_scenario.id", ondelete="CASCADE"))
    scenario_version: Mapped[int]
    request_key: Mapped[str] = mapped_column(String(36))
    release_version: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(24))
    next_poll_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    steps: Mapped[list] = mapped_column(JsonType)
