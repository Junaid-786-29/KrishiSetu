from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies.auth import require_roles
from app.models import User
from app.services.farmer_matching import (
    list_imported_farmers,
    match_imported_farmer,
    run_batch_matching_for_imported_farmers,
)

router = APIRouter(prefix="/api/admin/matching", tags=["matching-admin"])


class BatchImportedMatchingRequest(BaseModel):
    import_run_id: int | None = None
    district: str | None = Field(default=None, max_length=64)
    fruits_registration_status: Literal["active", "inactive", "unknown"] | None = None
    limit: int = Field(default=50, ge=1, le=250)
    offset: int = Field(default=0, ge=0)
    persist: bool = True


@router.get("/imported-farmers")
def list_imported_farmers_endpoint(
    district: str | None = Query(default=None, max_length=64),
    import_run_id: int | None = Query(default=None, ge=1),
    fruits_registration_status: Literal["active", "inactive", "unknown"] | None = Query(
        default=None
    ),
    limit: int = Query(default=50, ge=1, le=250),
    offset: int = Query(default=0, ge=0),
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        return list_imported_farmers(
            db=db,
            district=district,
            import_run_id=import_run_id,
            fruits_registration_status=fruits_registration_status,
            limit=limit,
            offset=offset,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/imported-farmers/run")
def run_imported_farmers_batch_matching_endpoint(
    payload: BatchImportedMatchingRequest,
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        return run_batch_matching_for_imported_farmers(
            db=db,
            district=payload.district,
            import_run_id=payload.import_run_id,
            fruits_registration_status=payload.fruits_registration_status,
            limit=payload.limit,
            offset=payload.offset,
            persist=payload.persist,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/imported-farmers/{farmer_id}/run")
def run_single_imported_farmer_matching_endpoint(
    farmer_id: int,
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        return match_imported_farmer(db=db, farmer_id=farmer_id, persist=True)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get("/imported-farmers/{farmer_id}")
def get_imported_farmer_matching_results_endpoint(
    farmer_id: int,
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        return match_imported_farmer(db=db, farmer_id=farmer_id, persist=False)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
