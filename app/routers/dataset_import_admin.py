import base64
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies.auth import require_roles
from app.models import DatasetImportRecord, DatasetImportRun, User
from app.services.dataset_import_service import (
    DatasetImportError,
    execute_dataset_import,
    preview_dataset_import,
    resolve_import_conflict,
)

router = APIRouter(prefix="/api/admin/dataset-imports", tags=["dataset-imports-admin"])

ConflictDecisionType = Literal["apply_imported", "keep_existing"]


class DatasetUploadPayload(BaseModel):
    filename: str = Field(min_length=5, max_length=255)
    content_base64: str = Field(min_length=1)


class DatasetImportRunResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    dataset_type: str
    filename: str
    file_sha256: str
    status: str
    total_rows: int
    inserted_count: int
    updated_count: int
    skipped_count: int
    conflict_count: int
    error_count: int
    uploaded_by_user_id: int | None
    error_summary: str
    started_at: datetime
    completed_at: datetime | None


class DatasetImportExecutionResponse(BaseModel):
    already_imported: bool
    run: DatasetImportRunResponse


class DatasetImportRecordResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    import_run_id: int
    dataset_type: str
    row_number: int
    source_identifier: str | None
    row_hash: str
    farmer_id: int | None
    outcome: str
    conflict_details: dict[str, Any]
    error_message: str
    created_at: datetime


class ConflictResolveRequest(BaseModel):
    decision: ConflictDecisionType
    review_notes: str = Field(default="", max_length=1000)


def _decode_base64_payload(content_base64: str) -> bytes:
    try:
        return base64.b64decode(content_base64, validate=True)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid base64 dataset payload.",
        ) from exc


@router.post("/fruits/preview")
def preview_fruits_dataset_endpoint(
    payload: DatasetUploadPayload,
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    raw_bytes = _decode_base64_payload(payload.content_base64)
    try:
        return preview_dataset_import(db, "fruits", raw_bytes, payload.filename)
    except DatasetImportError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/kdca/preview")
def preview_kdca_dataset_endpoint(
    payload: DatasetUploadPayload,
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    raw_bytes = _decode_base64_payload(payload.content_base64)
    try:
        return preview_dataset_import(db, "kdca", raw_bytes, payload.filename)
    except DatasetImportError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/fruits/import", response_model=DatasetImportExecutionResponse)
def import_fruits_dataset_endpoint(
    payload: DatasetUploadPayload,
    admin_user: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> DatasetImportExecutionResponse:
    raw_bytes = _decode_base64_payload(payload.content_base64)
    try:
        run, already = execute_dataset_import(db, "fruits", raw_bytes, payload.filename, admin_user)
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except DatasetImportError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return DatasetImportExecutionResponse(
        already_imported=already,
        run=DatasetImportRunResponse.model_validate(run),
    )


@router.post("/kdca/import", response_model=DatasetImportExecutionResponse)
def import_kdca_dataset_endpoint(
    payload: DatasetUploadPayload,
    admin_user: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> DatasetImportExecutionResponse:
    raw_bytes = _decode_base64_payload(payload.content_base64)
    try:
        run, already = execute_dataset_import(db, "kdca", raw_bytes, payload.filename, admin_user)
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except DatasetImportError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return DatasetImportExecutionResponse(
        already_imported=already,
        run=DatasetImportRunResponse.model_validate(run),
    )


@router.get("/runs", response_model=list[DatasetImportRunResponse])
def list_import_runs_endpoint(
    dataset_type: str | None = Query(default=None),
    limit: int = Query(default=30, ge=1, le=200),
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> list[DatasetImportRunResponse]:
    stmt = select(DatasetImportRun).order_by(DatasetImportRun.id.desc()).limit(limit)
    if dataset_type:
        stmt = stmt.where(DatasetImportRun.dataset_type == dataset_type.strip().lower())
    rows = list(db.scalars(stmt).all())
    return [DatasetImportRunResponse.model_validate(r) for r in rows]


@router.get("/runs/{run_id}")
def get_import_run_details_endpoint(
    run_id: int,
    outcome: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    run = db.get(DatasetImportRun, run_id)
    if run is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Import run {run_id} not found.")
    stmt = (
        select(DatasetImportRecord)
        .where(DatasetImportRecord.import_run_id == run_id)
        .order_by(DatasetImportRecord.row_number.asc())
        .limit(limit)
    )
    if outcome:
        stmt = stmt.where(DatasetImportRecord.outcome == outcome.strip().lower())
    records = list(db.scalars(stmt).all())
    return {
        "run": DatasetImportRunResponse.model_validate(run),
        "records": [DatasetImportRecordResponse.model_validate(r) for r in records],
    }


@router.get("/issues", response_model=list[DatasetImportRecordResponse])
def list_unresolved_conflicts_and_errors_endpoint(
    outcome: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> list[DatasetImportRecordResponse]:
    stmt = (
        select(DatasetImportRecord)
        .where(DatasetImportRecord.outcome.in_(["conflict", "error"]))
        .order_by(DatasetImportRecord.id.desc())
        .limit(limit)
    )
    if outcome in {"conflict", "error"}:
        stmt = (
            select(DatasetImportRecord)
            .where(DatasetImportRecord.outcome == outcome)
            .order_by(DatasetImportRecord.id.desc())
            .limit(limit)
        )
    rows = list(db.scalars(stmt).all())
    return [DatasetImportRecordResponse.model_validate(r) for r in rows]


@router.post("/records/{record_id}/resolve", response_model=DatasetImportRecordResponse)
def resolve_import_conflict_endpoint(
    record_id: int,
    payload: ConflictResolveRequest,
    admin_user: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> DatasetImportRecordResponse:
    try:
        rec = resolve_import_conflict(
            db=db,
            record_id=record_id,
            decision=payload.decision,
            admin_user=admin_user,
            review_notes=payload.review_notes,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except DatasetImportError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return DatasetImportRecordResponse.model_validate(rec)
