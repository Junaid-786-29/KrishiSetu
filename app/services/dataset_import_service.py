from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.models import (
    DatasetImportRecord,
    DatasetImportRun,
    EligibilityAssessment,
    Farmer,
    FarmerCropRecord,
    User,
)
from app.services.admin_agent_service import redact_sensitive_text
from app.services.dataset_mapping import (
    DatasetValidationResult,
    validate_and_map_fruits_rows,
    validate_and_map_kdca_rows,
)
from app.services.dataset_parser import DatasetParseError, parse_dataset_bytes

ALLOWED_DATASET_TYPES = frozenset({"fruits", "kdca"})
ALLOWED_EXTENSIONS = frozenset({".csv", ".xlsx"})

FRUITS_MATERIAL_FIELDS: tuple[str, ...] = (
    "full_name",
    "age_years",
    "gender",
    "social_category",
    "state",
    "district",
    "taluk",
    "village",
    "pin_code",
    "landholding_acres",
    "cultivation_role",
    "land_ownership_verified",
    "fruits_id_registered",
)

KDCA_MATERIAL_FIELDS: tuple[str, ...] = (
    "fruits_id",
    "survey_number",
    "hissa_number",
    "crop_year",
    "season",
    "crop_name",
    "cultivated_area_acres",
    "irrigation_type",
    "sowing_month",
    "cultivation_status",
    "assessment_date",
)


class DatasetImportError(ValueError):
    pass


def get_max_dataset_bytes() -> int:
    return max(1024, int(os.getenv("KRISHISETU_DATASET_MAX_BYTES", str(10 * 1024 * 1024))))


def _validate_upload_bytes(raw_bytes: bytes, filename: str) -> str:
    safe_name = Path(filename or "").name
    ext = Path(safe_name).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise DatasetImportError(f"Unsupported file extension {ext!r}. Allowed: .csv, .xlsx.")
    if not raw_bytes:
        raise DatasetImportError("Uploaded dataset file is empty.")
    max_bytes = get_max_dataset_bytes()
    if len(raw_bytes) > max_bytes:
        raise DatasetImportError(f"Dataset file exceeds maximum allowed size of {max_bytes} bytes.")
    if ext == ".xlsx" and not raw_bytes.startswith(b"PK\x03\x04"):
        raise DatasetImportError("Invalid XLSX file content signature.")
    if ext == ".csv":
        if b"\x00" in raw_bytes or raw_bytes.startswith(b"PK\x03\x04") or raw_bytes.startswith(b"%PDF-"):
            raise DatasetImportError("Invalid CSV file content.")
    return safe_name


def _normalize_id(value: str) -> str:
    return value.strip().upper()


def _compute_material_diffs(
    existing_obj: Any,
    proposed: dict[str, Any],
    fields: tuple[str, ...],
) -> dict[str, dict[str, Any]]:
    diffs: dict[str, dict[str, Any]] = {}
    for field in fields:
        if field not in proposed:
            continue
        new_val = proposed[field]
        old_val = getattr(existing_obj, field, None)
        if old_val != new_val:
            diffs[field] = {"existing": old_val, "incoming": new_val}
    return diffs


def preview_dataset_import(
    db: Session,
    dataset_type: str,
    raw_bytes: bytes,
    filename: str,
) -> dict[str, Any]:
    dtype = dataset_type.strip().lower()
    if dtype not in ALLOWED_DATASET_TYPES:
        raise DatasetImportError(f"Unsupported dataset_type: {dataset_type!r}")

    safe_name = _validate_upload_bytes(raw_bytes, filename)
    try:
        parsed = parse_dataset_bytes(raw_bytes, safe_name)
    except DatasetParseError as exc:
        raise DatasetImportError(str(exc)) from exc

    if dtype == "fruits":
        validation: DatasetValidationResult = validate_and_map_fruits_rows(parsed)
        existing_farmers = {
            _normalize_id(f.fruits_id_number): f
            for f in db.scalars(
                select(Farmer).where(Farmer.fruits_id_number.is_not(None))
            ).all()
            if f.fruits_id_number
        }
        would_insert = 0
        would_skip = 0
        would_conflict = 0
        sample_conflicts: list[dict[str, Any]] = []
        for rec in validation.mapped_fruits_records:
            fid = _normalize_id(rec.fruits_id)
            existing = existing_farmers.get(fid)
            if existing is None:
                would_insert += 1
            else:
                diffs = _compute_material_diffs(existing, rec.farmer_fields, FRUITS_MATERIAL_FIELDS)
                if diffs:
                    would_conflict += 1
                    if len(sample_conflicts) < 10:
                        sample_conflicts.append(
                            {
                                "row_number": rec.row_number,
                                "source_identifier": fid,
                                "conflict_fields": sorted(diffs.keys()),
                            }
                        )
                else:
                    would_skip += 1
    else:
        validation = validate_and_map_kdca_rows(parsed, known_fruits_ids=None)
        known_fids = {
            _normalize_id(f)
            for f in db.scalars(
                select(Farmer.fruits_id_number).where(Farmer.fruits_id_number.is_not(None))
            ).all()
            if f
        }
        existing_crops = {
            _normalize_id(c.kdca_record_id): c
            for c in db.scalars(select(FarmerCropRecord)).all()
        }
        would_insert = 0
        would_skip = 0
        would_conflict = 0
        sample_conflicts = []
        for rec in validation.mapped_kdca_records:
            fid = _normalize_id(rec.fruits_id)
            kid = _normalize_id(rec.kdca_record_id)
            if fid not in known_fids:
                would_conflict += 1
                if len(sample_conflicts) < 10:
                    sample_conflicts.append(
                        {
                            "row_number": rec.row_number,
                            "source_identifier": kid,
                            "reason": "unmatched_fruits_id",
                        }
                    )
                continue
            existing_crop = existing_crops.get(kid)
            if existing_crop is None:
                would_insert += 1
            else:
                diffs = _compute_material_diffs(existing_crop, rec.crop_record_fields, KDCA_MATERIAL_FIELDS)
                if diffs:
                    would_conflict += 1
                    if len(sample_conflicts) < 10:
                        sample_conflicts.append(
                            {
                                "row_number": rec.row_number,
                                "source_identifier": kid,
                                "conflict_fields": sorted(diffs.keys()),
                            }
                        )
                else:
                    would_skip += 1

    return {
        "dataset_type": dtype,
        "filename": safe_name,
        "file_sha256": hashlib.sha256(raw_bytes).hexdigest(),
        "total_rows": validation.total_rows,
        "valid_count": validation.valid_count,
        "invalid_count": validation.invalid_count,
        "would_insert_count": would_insert,
        "would_skip_count": would_skip,
        "would_conflict_count": would_conflict,
        "missing_required_columns": validation.missing_required_columns,
        "unknown_columns": validation.unknown_columns,
        "sample_issues": [i.model_dump() for i in validation.issues[:20]],
        "sample_conflicts": sample_conflicts,
    }


def _record_import_row_safe(
    db: Session,
    run: DatasetImportRun,
    row_number: int,
    source_identifier: str | None,
    row_hash: str,
    farmer_id: int | None,
    outcome: str,
    conflict_details: dict[str, Any] | None = None,
    error_message: str = "",
) -> bool:
    if source_identifier is not None:
        dup = db.scalar(
            select(DatasetImportRecord.id).where(
                DatasetImportRecord.dataset_type == run.dataset_type,
                DatasetImportRecord.source_identifier == source_identifier,
                DatasetImportRecord.row_hash == row_hash,
            )
        )
        if dup is not None:
            return False

    rec = DatasetImportRecord(
        import_run_id=run.id,
        dataset_type=run.dataset_type,
        row_number=row_number,
        source_identifier=source_identifier,
        row_hash=row_hash,
        farmer_id=farmer_id,
        outcome=outcome,
        conflict_details=conflict_details or {},
        error_message=redact_sensitive_text(error_message),
    )
    try:
        with db.begin_nested():
            db.add(rec)
            db.flush()
        return True
    except IntegrityError:
        return False


def execute_dataset_import(
    db: Session,
    dataset_type: str,
    raw_bytes: bytes,
    filename: str,
    admin_user: User,
) -> tuple[DatasetImportRun, bool]:
    if admin_user.role != "admin":
        raise PermissionError("Only an administrator can execute dataset imports.")

    dtype = dataset_type.strip().lower()
    if dtype not in ALLOWED_DATASET_TYPES:
        raise DatasetImportError(f"Unsupported dataset_type: {dataset_type!r}")

    safe_name = _validate_upload_bytes(raw_bytes, filename)
    file_sha256 = hashlib.sha256(raw_bytes).hexdigest()

    existing_run = db.scalar(
        select(DatasetImportRun).where(DatasetImportRun.file_sha256 == file_sha256)
    )
    if existing_run is not None:
        return existing_run, True

    try:
        parsed = parse_dataset_bytes(raw_bytes, safe_name)
    except DatasetParseError as exc:
        raise DatasetImportError(str(exc)) from exc

    validation = (
        validate_and_map_fruits_rows(parsed)
        if dtype == "fruits"
        else validate_and_map_kdca_rows(parsed, known_fruits_ids=None)
    )
    if validation.missing_required_columns:
        raise DatasetImportError(
            f"Missing required {dtype.upper()} columns: {', '.join(validation.missing_required_columns)}"
        )

    now = datetime.now(timezone.utc)
    run = DatasetImportRun(
        dataset_type=dtype,
        filename=safe_name,
        file_sha256=file_sha256,
        status="running",
        total_rows=validation.total_rows,
        uploaded_by_user_id=admin_user.id,
        started_at=now,
    )
    db.add(run)
    db.commit()
    db.refresh(run)

    try:
        for issue in validation.issues:
            run.error_count += 1
            err_hash = hashlib.sha256(
                f"{file_sha256}:err:{issue.row_number}:{issue.error_code}".encode("utf-8")
            ).hexdigest()
            _record_import_row_safe(
                db=db,
                run=run,
                row_number=issue.row_number,
                source_identifier=issue.source_identifier,
                row_hash=err_hash,
                farmer_id=None,
                outcome="error",
                error_message=issue.message,
            )

        if dtype == "fruits":
            for rec in validation.mapped_fruits_records:
                fid = _normalize_id(rec.fruits_id)
                fields = dict(rec.farmer_fields)
                fields["fruits_id_number"] = fid
                # Keep synthetic records non-contactable regardless of incoming mobile handle
                if fields.get("is_synthetic"):
                    fields["phone"] = None

                existing_farmer = db.scalar(
                    select(Farmer).where(Farmer.fruits_id_number == fid)
                )
                if existing_farmer is None:
                    farmer_code = f"FRU-{fid[:24]}"
                    if db.scalar(select(Farmer.id).where(Farmer.farmer_code == farmer_code)) is not None:
                        farmer_code = f"FRU-{hashlib.sha256(fid.encode('utf-8')).hexdigest()[:12].upper()}"
                    farmer = Farmer(
                        farmer_code=farmer_code,
                        secondary_crops=[],
                        last_dataset_sync_at=now,
                        **fields,
                    )
                    db.add(farmer)
                    db.flush()
                    run.inserted_count += 1
                    _record_import_row_safe(
                        db=db,
                        run=run,
                        row_number=rec.row_number,
                        source_identifier=fid,
                        row_hash=rec.row_hash,
                        farmer_id=farmer.id,
                        outcome="inserted",
                        conflict_details={"metadata": rec.metadata, "unresolved_fields": rec.unresolved_fields},
                    )
                else:
                    diffs = _compute_material_diffs(existing_farmer, fields, FRUITS_MATERIAL_FIELDS)
                    if not diffs:
                        run.skipped_count += 1
                        _record_import_row_safe(
                            db=db,
                            run=run,
                            row_number=rec.row_number,
                            source_identifier=fid,
                            row_hash=rec.row_hash,
                            farmer_id=existing_farmer.id,
                            outcome="skipped",
                        )
                    else:
                        run.conflict_count += 1
                        safe_proposed = {k: fields[k] for k in diffs.keys() if k in fields}
                        _record_import_row_safe(
                            db=db,
                            run=run,
                            row_number=rec.row_number,
                            source_identifier=fid,
                            row_hash=rec.row_hash,
                            farmer_id=existing_farmer.id,
                            outcome="conflict",
                            conflict_details={
                                "reason": "material_profile_mismatch",
                                "resolution_status": "pending_review",
                                "diffs": diffs,
                                "proposed_fields": safe_proposed,
                            },
                        )
        else:
            for rec in validation.mapped_kdca_records:
                kid = _normalize_id(rec.kdca_record_id)
                fid = _normalize_id(rec.fruits_id)
                crop_fields = dict(rec.crop_record_fields)
                crop_fields["kdca_record_id"] = kid
                crop_fields["fruits_id"] = fid

                farmer = db.scalar(select(Farmer).where(Farmer.fruits_id_number == fid))
                if farmer is None:
                    run.conflict_count += 1
                    _record_import_row_safe(
                        db=db,
                        run=run,
                        row_number=rec.row_number,
                        source_identifier=kid,
                        row_hash=rec.row_hash,
                        farmer_id=None,
                        outcome="conflict",
                        conflict_details={
                            "reason": "unmatched_fruits_id",
                            "resolution_status": "pending_review",
                            "fruits_id": fid,
                        },
                    )
                    continue

                existing_crop = db.scalar(
                    select(FarmerCropRecord).where(FarmerCropRecord.kdca_record_id == kid)
                )
                if existing_crop is None:
                    db.add(FarmerCropRecord(farmer_id=farmer.id, **crop_fields))
                    db.flush()
                    run.inserted_count += 1
                    _record_import_row_safe(
                        db=db,
                        run=run,
                        row_number=rec.row_number,
                        source_identifier=kid,
                        row_hash=rec.row_hash,
                        farmer_id=farmer.id,
                        outcome="inserted",
                    )
                else:
                    diffs = _compute_material_diffs(existing_crop, crop_fields, KDCA_MATERIAL_FIELDS)
                    if not diffs:
                        run.skipped_count += 1
                        _record_import_row_safe(
                            db=db,
                            run=run,
                            row_number=rec.row_number,
                            source_identifier=kid,
                            row_hash=rec.row_hash,
                            farmer_id=farmer.id,
                            outcome="skipped",
                        )
                    else:
                        run.conflict_count += 1
                        _record_import_row_safe(
                            db=db,
                            run=run,
                            row_number=rec.row_number,
                            source_identifier=kid,
                            row_hash=rec.row_hash,
                            farmer_id=farmer.id,
                            outcome="conflict",
                            conflict_details={
                                "reason": "kdca_record_mismatch",
                                "resolution_status": "pending_review",
                                "diffs": diffs,
                            },
                        )

        run.completed_at = datetime.now(timezone.utc)
        run.status = (
            "completed_with_issues"
            if (run.error_count > 0 or run.conflict_count > 0)
            else "completed"
        )
        db.commit()
        db.refresh(run)
        return run, False
    except SQLAlchemyError as exc:
        db.rollback()
        run.status = "failed"
        run.error_summary = redact_sensitive_text(str(exc))
        run.completed_at = datetime.now(timezone.utc)
        db.add(run)
        db.commit()
        db.refresh(run)
        raise


def resolve_import_conflict(
    db: Session,
    record_id: int,
    decision: str,
    admin_user: User,
    review_notes: str = "",
) -> DatasetImportRecord:
    if admin_user.role != "admin":
        raise PermissionError("Only an administrator can resolve dataset import conflicts.")
    if decision not in {"apply_imported", "keep_existing"}:
        raise DatasetImportError(f"Unsupported conflict decision: {decision!r}")

    rec = db.get(DatasetImportRecord, record_id)
    if rec is None:
        raise LookupError(f"DatasetImportRecord with id={record_id} not found.")
    if rec.outcome != "conflict":
        raise DatasetImportError(f"Record {record_id} is not in conflict state.")

    details = dict(rec.conflict_details or {})
    if details.get("resolution_status") not in {None, "pending_review"}:
        raise DatasetImportError(f"Conflict {record_id} is already resolved.")

    now = datetime.now(timezone.utc)
    if decision == "apply_imported":
        if rec.dataset_type != "fruits" or rec.farmer_id is None:
            raise DatasetImportError(
                "Only FRUITS conflicts linked to an existing Farmer can be applied directly."
            )
        farmer = db.get(Farmer, rec.farmer_id)
        if farmer is None:
            raise LookupError(f"Linked Farmer id={rec.farmer_id} not found.")
        proposed = details.get("proposed_fields") or {}
        for field in FRUITS_MATERIAL_FIELDS:
            if field in proposed:
                setattr(farmer, field, proposed[field])
        farmer.last_dataset_sync_at = now
        farmer.updated_at = now
        db.execute(
            update(EligibilityAssessment)
            .where(EligibilityAssessment.farmer_id == farmer.id)
            .values(is_current=False)
        )
        details["resolution_status"] = "resolved_applied"
    else:
        details["resolution_status"] = "resolved_keep_existing"

    details["resolved_by_user_id"] = admin_user.id
    details["resolved_at"] = now.isoformat()
    details["review_notes"] = review_notes
    rec.conflict_details = details
    db.commit()
    db.refresh(rec)
    return rec
