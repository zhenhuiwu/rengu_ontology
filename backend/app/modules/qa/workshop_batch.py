"""The user-confirmed selection and per-row execution receipts for a Workshop batch."""
from sqlalchemy import String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, IdMixin
from app.db.types import JsonType


class QaWorkshopBatch(IdMixin, Base):
    __tablename__ = "qa_workshop_batch"
    __table_args__ = (UniqueConstraint("ontology_id", "actor", "request_id"),)

    actor: Mapped[str] = mapped_column(String(128))
    request_id: Mapped[str] = mapped_column(String(36))
    page_code: Mapped[str] = mapped_column(String(80))
    request_digest: Mapped[str] = mapped_column(String(64))
    receipts: Mapped[dict] = mapped_column(JsonType, default=dict)
