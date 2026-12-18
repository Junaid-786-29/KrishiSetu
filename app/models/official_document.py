from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

if TYPE_CHECKING:
    from app.models.discovery import SchemeDiscovery
    from app.models.extraction import SchemeExtraction
    from app.models.scheme import Scheme


class OfficialDocument(Base):
    __tablename__ = "official_documents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    discovery_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("scheme_discoveries.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    source_url: Mapped[str] = mapped_column(String(500), nullable=False, index=True)
    stored_filename: Mapped[str] = mapped_column(String(120), nullable=False)
    storage_path: Mapped[str] = mapped_column(String(500), nullable=False)
    detected_format: Mapped[str] = mapped_column(String(20), nullable=False, default="unknown")
    content_type: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    file_size_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sha256_checksum: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    processing_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="pending", index=True
    )
    ocr_required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    extracted_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    structured_segments: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    error_message: Mapped[str] = mapped_column(Text, nullable=False, default="")
    downloaded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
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

    discovery: Mapped["SchemeDiscovery | None"] = relationship()


class SchemeVersion(Base):
    __tablename__ = "scheme_versions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    scheme_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("schemes.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    extraction_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("scheme_extractions.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    proposal_type: Mapped[str] = mapped_column(String(32), nullable=False)
    approval_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="pending_approval", index=True
    )
    version_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    previous_values: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    proposed_values: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    source_document_ids: Mapped[list[int]] = mapped_column(JSON, nullable=False, default=list)
    proposed_by_user_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    reviewed_by_user_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    change_notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    review_notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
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

    scheme: Mapped["Scheme | None"] = relationship()
    extraction: Mapped["SchemeExtraction | None"] = relationship()


class ProposedEligibilityRule(Base):
    __tablename__ = "proposed_eligibility_rules"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    scheme_version_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("scheme_versions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    scheme_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("schemes.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    rule_version: Mapped[str] = mapped_column(String(32), nullable=False, default="1.0.0")
    criteria_payload: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="pending_review", index=True
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    reviewed_by_user_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    review_notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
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

    scheme_version: Mapped["SchemeVersion"] = relationship()
