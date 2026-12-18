from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

if TYPE_CHECKING:
    from app.models.farmer import Farmer
    from app.models.user import User


class DatasetImportRun(Base):
    __tablename__ = "dataset_import_runs"
    __table_args__ = (
        UniqueConstraint("file_sha256", name="uq_dataset_import_runs_file_sha256"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    dataset_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    file_sha256: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending", index=True)
    total_rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    inserted_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    skipped_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    conflict_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    uploaded_by_user_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    error_summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )

    uploaded_by: Mapped["User | None"] = relationship()
    records: Mapped[list["DatasetImportRecord"]] = relationship(
        back_populates="import_run",
        cascade="all, delete-orphan",
    )


class DatasetImportRecord(Base):
    __tablename__ = "dataset_import_records"
    __table_args__ = (
        UniqueConstraint(
            "import_run_id",
            "row_number",
            name="uq_dataset_import_records_run_row",
        ),
        UniqueConstraint(
            "dataset_type",
            "source_identifier",
            "row_hash",
            name="uq_dataset_import_records_idempotency",
        ),
        Index("ix_dataset_import_records_source_id", "dataset_type", "source_identifier"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    import_run_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("dataset_import_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    dataset_type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    row_number: Mapped[int] = mapped_column(Integer, nullable=False)
    source_identifier: Mapped[str | None] = mapped_column(String(128), nullable=True)
    row_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    farmer_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("farmers.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    outcome: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    conflict_details: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    error_message: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )

    import_run: Mapped["DatasetImportRun"] = relationship(back_populates="records")
    farmer: Mapped["Farmer | None"] = relationship()


class FarmerCropRecord(Base):
    __tablename__ = "farmer_crop_records"
    __table_args__ = (
        UniqueConstraint("kdca_record_id", name="uq_farmer_crop_records_kdca_record_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    farmer_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("farmers.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    kdca_record_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    fruits_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    survey_number: Mapped[str | None] = mapped_column(String(64), nullable=True)
    hissa_number: Mapped[str | None] = mapped_column(String(64), nullable=True)
    crop_year: Mapped[str] = mapped_column(String(16), nullable=False)
    season: Mapped[str] = mapped_column(String(24), nullable=False)
    crop_name: Mapped[str] = mapped_column(String(80), nullable=False)
    cultivated_area_acres: Mapped[float | None] = mapped_column(Float, nullable=True)
    irrigation_type: Mapped[str | None] = mapped_column(String(40), nullable=True)
    sowing_month: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cultivation_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    assessment_date: Mapped[str | None] = mapped_column(String(32), nullable=True)
    record_source: Mapped[str] = mapped_column(String(64), nullable=False, default="SYNTHETIC_KDCA_DEMO")
    is_synthetic: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )

    farmer: Mapped["Farmer"] = relationship()
