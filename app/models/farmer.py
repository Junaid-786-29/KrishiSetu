from datetime import datetime, timezone
from typing import TYPE_CHECKING

from sqlalchemy import JSON, Boolean, DateTime, Float, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

if TYPE_CHECKING:
    from app.models.application import Application
    from app.models.eligibility import EligibilityAssessment


class Farmer(Base):
    __tablename__ = "farmers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    farmer_code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False, index=True)
    full_name: Mapped[str] = mapped_column(String(120), nullable=False)
    age_years: Mapped[int | None] = mapped_column(Integer, nullable=True)
    gender: Mapped[str | None] = mapped_column(String(32), nullable=True)
    phone: Mapped[str | None] = mapped_column(String(20), nullable=True)
    email: Mapped[str | None] = mapped_column(String(160), nullable=True, index=True)
    state: Mapped[str] = mapped_column(String(64), nullable=False, default="Karnataka")
    district: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    taluk: Mapped[str | None] = mapped_column(String(64), nullable=True)
    village: Mapped[str | None] = mapped_column(String(80), nullable=True)
    pin_code: Mapped[str | None] = mapped_column(String(6), nullable=True)
    landholding_acres: Mapped[float | None] = mapped_column(Float, nullable=True)
    cultivation_role: Mapped[str | None] = mapped_column(String(40), nullable=True)
    irrigation_type: Mapped[str | None] = mapped_column(String(40), nullable=True)
    primary_crop: Mapped[str | None] = mapped_column(String(64), nullable=True)
    secondary_crops: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    farming_activity: Mapped[str | None] = mapped_column(String(64), nullable=True)
    social_category: Mapped[str | None] = mapped_column(String(32), nullable=True)
    annual_income_inr: Mapped[int | None] = mapped_column(Integer, nullable=True)
    annual_income_range: Mapped[str | None] = mapped_column(String(64), nullable=True)
    food_processing_activity: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    business_intent: Mapped[str | None] = mapped_column(String(160), nullable=True)
    plant_machinery_investment_inr: Mapped[int | None] = mapped_column(Integer, nullable=True)
    annual_turnover_inr: Mapped[int | None] = mapped_column(Integer, nullable=True)
    odop_aligned: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    fruits_id_registered: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    fruits_id_number: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    kdca_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    last_dataset_sync_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    land_ownership_verified: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    verification_source: Mapped[str] = mapped_column(
        String(40), nullable=False, default="self_reported"
    )
    is_synthetic: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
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

    eligibility_assessments: Mapped[list["EligibilityAssessment"]] = relationship(
        back_populates="farmer",
        cascade="all, delete-orphan",
    )
    applications: Mapped[list["Application"]] = relationship(
        back_populates="farmer",
        cascade="all, delete-orphan",
    )

    def __repr__(self) -> str:
        return f"<Farmer(id={self.id}, farmer_code={self.farmer_code!r}, district={self.district!r})>"
