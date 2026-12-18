from datetime import date, datetime, timezone
from typing import TYPE_CHECKING

from sqlalchemy import Date, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

if TYPE_CHECKING:
    from app.models.farmer import Farmer
    from app.models.scheme import Scheme


class Application(Base):
    __tablename__ = "applications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    application_number: Mapped[str] = mapped_column(
        String(40),
        unique=True,
        nullable=False,
        index=True,
    )
    reference_number: Mapped[str | None] = mapped_column(String(80), nullable=True)
    farmer_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("farmers.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    scheme_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("schemes.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    requested_amount_inr: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    remarks: Mapped[str] = mapped_column(Text, nullable=False, default="")
    farmer_notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    official_portal_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    status_source: Mapped[str] = mapped_column(
        String(32), nullable=False, default="self_reported"
    )
    application_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    farmer: Mapped["Farmer"] = relationship(back_populates="applications")
    scheme: Mapped["Scheme"] = relationship(back_populates="applications")
    history: Mapped[list["ApplicationHistory"]] = relationship(
        back_populates="application",
        cascade="all, delete-orphan",
        order_by="ApplicationHistory.event_date.asc(), ApplicationHistory.id.asc()",
    )

    def __repr__(self) -> str:
        return (
            f"<Application(id={self.id}, application_number={self.application_number!r}, "
            f"status={self.status!r})>"
        )


class ApplicationHistory(Base):
    __tablename__ = "application_history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    application_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("applications.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    previous_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    new_status: Mapped[str] = mapped_column(String(32), nullable=False)
    event_date: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    status_source: Mapped[str] = mapped_column(
        String(32), nullable=False, default="self_reported"
    )

    application: Mapped["Application"] = relationship(back_populates="history")

    def __repr__(self) -> str:
        return (
            f"<ApplicationHistory(id={self.id}, application_id={self.application_id}, "
            f"new_status={self.new_status!r})>"
        )
