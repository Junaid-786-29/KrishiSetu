from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

if TYPE_CHECKING:
    from app.models.discovery import SchemeDiscovery
    from app.models.user import User


class SchemeExtraction(Base):
    __tablename__ = "scheme_extractions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    discovery_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("scheme_discoveries.id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
        index=True,
    )
    provider_name: Mapped[str] = mapped_column(String(64), nullable=False)
    model_name: Mapped[str] = mapped_column(String(100), nullable=False)
    extraction_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="pending", index=True
    )
    extracted_data: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    evidence_map: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    unknown_fields: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    conflicting_information: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    confidence_score: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    verification_issues: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    is_officially_verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    source_url: Mapped[str] = mapped_column(String(500), nullable=False)
    source_text_snapshot: Mapped[str] = mapped_column(Text, nullable=False, default="")
    error_message: Mapped[str] = mapped_column(Text, nullable=False, default="")
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    reviewed_by_user_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    review_notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    extracted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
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

    discovery: Mapped["SchemeDiscovery"] = relationship()
    reviewed_by: Mapped["User | None"] = relationship()
    audit_logs: Mapped[list["ExtractionAuditLog"]] = relationship(
        back_populates="extraction",
        cascade="all, delete-orphan",
        order_by="ExtractionAuditLog.created_at.asc(), ExtractionAuditLog.id.asc()",
    )


class ExtractionAuditLog(Base):
    __tablename__ = "extraction_audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    extraction_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("scheme_extractions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    action: Mapped[str] = mapped_column(String(40), nullable=False)
    previous_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    new_status: Mapped[str] = mapped_column(String(32), nullable=False)
    actor_user_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    details: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )

    extraction: Mapped["SchemeExtraction"] = relationship(back_populates="audit_logs")
