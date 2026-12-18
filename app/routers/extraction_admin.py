from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies.auth import require_roles
from app.models import User
from app.services.ai_provider import AIProviderError
from app.services.scheme_extraction import (
    get_extraction_by_id,
    list_extractions,
    review_extraction,
    run_candidate_extraction,
)

router = APIRouter(prefix="/api/admin/scheme-extractions", tags=["scheme-extraction-admin"])

ReviewDecisionType = Literal["verified", "rejected", "needs_review"]


class ExtractionAuditLogResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    action: str
    previous_status: str | None
    new_status: str
    actor_user_id: int | None
    notes: str
    details: dict[str, Any]
    created_at: datetime


class SchemeExtractionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    discovery_id: int
    provider_name: str
    model_name: str
    extraction_status: str
    extracted_data: dict[str, Any]
    evidence_map: dict[str, Any]
    unknown_fields: list[str]
    conflicting_information: list[str]
    confidence_score: float
    verification_issues: list[str]
    is_officially_verified: bool
    source_url: str
    source_text_snapshot: str
    error_message: str
    attempt_count: int
    reviewed_by_user_id: int | None
    reviewed_at: datetime | None
    review_notes: str
    extracted_at: datetime | None
    created_at: datetime
    updated_at: datetime
    audit_logs: list[ExtractionAuditLogResponse] = Field(default_factory=list)


class ExtractionReviewRequest(BaseModel):
    decision: ReviewDecisionType
    review_notes: str = Field(default="", max_length=1000)


@router.post(
    "/candidates/{discovery_id}/extract",
    response_model=SchemeExtractionResponse,
)
def start_extraction_endpoint(
    discovery_id: int,
    admin_user: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> SchemeExtractionResponse:
    try:
        record = run_candidate_extraction(
            db=db,
            discovery_id=discovery_id,
            actor_user=admin_user,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except AIProviderError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    return SchemeExtractionResponse.model_validate(record)


@router.get("", response_model=list[SchemeExtractionResponse])
def list_extractions_endpoint(
    extraction_status: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> list[SchemeExtractionResponse]:
    items = list_extractions(
        db=db,
        extraction_status=extraction_status,
        limit=limit,
        offset=offset,
    )
    return [SchemeExtractionResponse.model_validate(item) for item in items]


@router.get("/{extraction_id}", response_model=SchemeExtractionResponse)
def get_extraction_endpoint(
    extraction_id: int,
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> SchemeExtractionResponse:
    try:
        record = get_extraction_by_id(db=db, extraction_id=extraction_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return SchemeExtractionResponse.model_validate(record)


@router.post("/{extraction_id}/review", response_model=SchemeExtractionResponse)
def review_extraction_endpoint(
    extraction_id: int,
    payload: ExtractionReviewRequest,
    admin_user: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> SchemeExtractionResponse:
    try:
        record = review_extraction(
            db=db,
            extraction_id=extraction_id,
            decision=payload.decision,
            admin_user=admin_user,
            review_notes=payload.review_notes,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return SchemeExtractionResponse.model_validate(record)
