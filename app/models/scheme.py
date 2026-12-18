from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from sqlalchemy import JSON, Boolean, DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

if TYPE_CHECKING:
    from app.models.application import Application
    from app.models.eligibility import EligibilityAssessment


class Scheme(Base):
    __tablename__ = "schemes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    scheme_code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    department: Mapped[str] = mapped_column(String(120), nullable=False)
    category: Mapped[str] = mapped_column(String(80), nullable=False, default="General", index=True)
    benefit_type: Mapped[str] = mapped_column(String(64), nullable=False)
    max_benefit_inr: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    benefits: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    eligibility_summary: Mapped[str] = mapped_column(Text, nullable=False)
    required_documents: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    application_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    official_source_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    operational_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="unconfirmed", index=True
    )
    state: Mapped[str] = mapped_column(String(64), nullable=False, default="All India", index=True)
    applicable_districts: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    last_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    effective_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    effective_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    is_synthetic: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )

    eligibility_assessments: Mapped[list["EligibilityAssessment"]] = relationship(
        back_populates="scheme",
        cascade="all, delete-orphan",
    )
    applications: Mapped[list["Application"]] = relationship(
        back_populates="scheme",
        cascade="all, delete-orphan",
    )

    @property
    def scheme_name(self) -> str:
        return self.name

    def __repr__(self) -> str:
        return f"<Scheme(id={self.id}, scheme_code={self.scheme_code!r}, name={self.name!r})>"
