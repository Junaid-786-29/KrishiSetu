from datetime import datetime, timezone
from typing import TYPE_CHECKING

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

if TYPE_CHECKING:
    from app.models.farmer import Farmer
    from app.models.scheme import Scheme


class FarmerDocument(Base):
    __tablename__ = "farmer_documents"
    __table_args__ = (
        UniqueConstraint(
            "farmer_id",
            "document_type",
            "scheme_id",
            name="uq_farmer_doc_type_scheme",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    farmer_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("farmers.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    document_type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    document_status: Mapped[str] = mapped_column(String(32), nullable=False, default="unknown")
    scheme_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("schemes.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    farmer: Mapped["Farmer"] = relationship()
    scheme: Mapped["Scheme | None"] = relationship()

    def __repr__(self) -> str:
        return (
            f"<FarmerDocument(id={self.id}, farmer_id={self.farmer_id}, "
            f"document_type={self.document_type!r}, document_status={self.document_status!r})>"
        )
