from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies.auth import assert_farmer_access, require_roles
from app.models import User
from app.services.farmer_matching import (
    get_scheme_match_detail,
    list_farmer_notification_events,
    run_farmer_matching,
)

router = APIRouter(prefix="/api/matching", tags=["matching"])


class MatchingResultItem(BaseModel):
    scheme_id: int
    scheme_code: str
    scheme_name: str
    government_level: str
    state: str
    department: str
    category: str
    operational_status: str
    eligibility_outcome: str
    match_category: str
    is_preliminary_only: bool
    official_approval_disclaimer: str
    explanation: str
    matched_criteria: list[dict[str, Any]]
    unmet_criteria: list[dict[str, Any]]
    unknown_criteria: list[dict[str, Any]]
    missing_farmer_information: list[dict[str, Any]]
    document_readiness: dict[str, Any]
    benefits: dict[str, Any]
    max_benefit_inr: int
    application_url: str | None
    official_source_url: str | None
    scheme_version: int
    rule_version: str | None
    assessed_at: datetime | None
    is_newly_matched: bool
    kdca_crop_context: dict[str, Any] = Field(default_factory=dict)


class FarmerMatchingResponse(BaseModel):
    farmer_id: int
    farmer_code: str
    state: str
    district: str
    kdca_crop_context: dict[str, Any] = Field(default_factory=dict)
    total_matched_schemes: int
    notifications_created_count: int
    results: list[MatchingResultItem]


class NotificationEventResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    farmer_id: int
    scheme_id: int
    event_type: str
    idempotency_key: str
    previous_outcome: str | None
    new_outcome: str | None
    scheme_version: int
    rule_version: str | None
    payload: dict[str, Any]
    status: str
    is_read: bool
    created_at: datetime


@router.post("/farmers/{farmer_id}/run", response_model=FarmerMatchingResponse)
def run_matching_endpoint(
    farmer_id: int,
    current_user: User = Depends(require_roles("farmer", "admin")),
    db: Session = Depends(get_db),
) -> FarmerMatchingResponse:
    assert_farmer_access(current_user, farmer_id)
    try:
        payload = run_farmer_matching(db=db, farmer_id=farmer_id, persist=True)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return FarmerMatchingResponse(**payload)


@router.post("/farmers/{farmer_id}/refresh", response_model=FarmerMatchingResponse)
def refresh_matching_endpoint(
    farmer_id: int,
    current_user: User = Depends(require_roles("farmer", "admin")),
    db: Session = Depends(get_db),
) -> FarmerMatchingResponse:
    assert_farmer_access(current_user, farmer_id)
    try:
        payload = run_farmer_matching(db=db, farmer_id=farmer_id, persist=True)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return FarmerMatchingResponse(**payload)


@router.get("/farmers/{farmer_id}", response_model=FarmerMatchingResponse)
def list_matching_results_endpoint(
    farmer_id: int,
    current_user: User = Depends(require_roles("farmer", "admin")),
    db: Session = Depends(get_db),
) -> FarmerMatchingResponse:
    assert_farmer_access(current_user, farmer_id)
    try:
        payload = run_farmer_matching(db=db, farmer_id=farmer_id, persist=False)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return FarmerMatchingResponse(**payload)


@router.get("/farmers/{farmer_id}/schemes/{scheme_id}", response_model=MatchingResultItem)
def get_matching_detail_endpoint(
    farmer_id: int,
    scheme_id: int,
    current_user: User = Depends(require_roles("farmer", "admin")),
    db: Session = Depends(get_db),
) -> MatchingResultItem:
    assert_farmer_access(current_user, farmer_id)
    try:
        item = get_scheme_match_detail(db=db, farmer_id=farmer_id, scheme_id=scheme_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return MatchingResultItem(**item)


@router.get("/farmers/{farmer_id}/notifications", response_model=list[NotificationEventResponse])
def list_farmer_notifications_endpoint(
    farmer_id: int,
    current_user: User = Depends(require_roles("farmer", "admin")),
    db: Session = Depends(get_db),
) -> list[NotificationEventResponse]:
    assert_farmer_access(current_user, farmer_id)
    try:
        events = list_farmer_notification_events(db=db, farmer_id=farmer_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return [NotificationEventResponse.model_validate(e) for e in events]
