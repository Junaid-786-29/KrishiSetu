from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

if TYPE_CHECKING:
    from app.models.farmer import Farmer
    from app.models.scheme import Scheme


class EligibilityAssessment(Base):
    __tablename__ = "eligibility_assessments"
    __table_args__ = (
        UniqueConstraint(
            "farmer_id",
            "scheme_id",
            "rule_version",
            name="uq_eligibility_farmer_scheme_version",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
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
    rule_version: Mapped[str] = mapped_column(String(32), nullable=False, default="1.0.0")
    is_eligible: Mapped[bool] = mapped_column(Boolean, nullable=False)
    match_score: Mapped[float] = mapped_column(Float, nullable=False)
    assessment_status: Mapped[str] = mapped_column(String(40), nullable=False)
    matched_criteria: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    unmet_criteria: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    unknown_criteria: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    explanation: Mapped[str] = mapped_column(Text, nullable=False, default="")
    remarks: Mapped[str] = mapped_column(Text, nullable=False, default="")
    is_current: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    assessed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )

    farmer: Mapped["Farmer"] = relationship(back_populates="eligibility_assessments")
    scheme: Mapped["Scheme"] = relationship(back_populates="eligibility_assessments")

    def __repr__(self) -> str:
        return (
            f"<EligibilityAssessment(id={self.id}, farmer_id={self.farmer_id}, "
            f"scheme_id={self.scheme_id}, rule_version={self.rule_version!r}, "
            f"assessment_status={self.assessment_status!r})>"
        )
