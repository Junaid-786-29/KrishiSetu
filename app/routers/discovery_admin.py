from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies.auth import require_roles
from app.models import User
from app.services.discovery_scheduler import discovery_scheduler
from app.services.scheme_discovery_agent import (
    get_discovery_candidate,
    list_discovery_candidates,
    list_discovery_runs,
    run_discovery_cycle,
    update_candidate_review_status,
)
from app.services.source_registry import list_sources, set_source_enabled

router = APIRouter(prefix="/api/admin/scheme-discovery", tags=["scheme-discovery-admin"])

ReviewStatusType = Literal["pending", "reviewed", "rejected", "duplicate"]


class SchemeSourceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    source_key: str
    name: str
    government_level: str
    department: str
    source_url: str
    source_type: str
    is_enabled: bool
    last_checked_at: datetime | None
    last_successful_check_at: datetime | None
    last_error: str | None
    created_at: datetime
    updated_at: datetime


class SourceUpdateRequest(BaseModel):
    is_enabled: bool


class SchemeDiscoveryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    source_id: int | None
    title: str
    normalized_title: str
    summary: str
    government_level: str
    department: str
    source_url: str
    published_at: datetime | None
    discovered_at: datetime
    source_excerpt: str
    content_hash: str
    discovery_type: str
    review_status: str
    linked_scheme_id: int | None
    last_seen_at: datetime
    created_at: datetime
    updated_at: datetime


class CandidateReviewUpdateRequest(BaseModel):
    review_status: ReviewStatusType


class DiscoveryRunResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    trigger_type: str
    status: str
    started_at: datetime
    completed_at: datetime | None
    sources_checked: int
    sources_failed: int
    candidates_created: int
    candidates_updated: int
    duplicates_skipped: int
    error_summary: str
    created_at: datetime


class DiscoveryRunsWithSchedulerResponse(BaseModel):
    scheduler: dict[str, str | bool | None]
    runs: list[DiscoveryRunResponse]


@router.post("/run", response_model=DiscoveryRunResponse)
def trigger_discovery_run_endpoint(
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> DiscoveryRunResponse:
    try:
        run = run_discovery_cycle(db=db, trigger_type="manual")
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return DiscoveryRunResponse.model_validate(run)


@router.get("/candidates", response_model=list[SchemeDiscoveryResponse])
def list_discovery_candidates_endpoint(
    review_status: str | None = Query(default=None),
    discovery_type: str | None = Query(default=None),
    government_level: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> list[SchemeDiscoveryResponse]:
    items = list_discovery_candidates(
        db=db,
        review_status=review_status,
        discovery_type=discovery_type,
        government_level=government_level,
        limit=limit,
        offset=offset,
    )
    return [SchemeDiscoveryResponse.model_validate(item) for item in items]


@router.get("/candidates/{candidate_id}", response_model=SchemeDiscoveryResponse)
def get_discovery_candidate_endpoint(
    candidate_id: int,
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> SchemeDiscoveryResponse:
    try:
        item = get_discovery_candidate(db=db, candidate_id=candidate_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return SchemeDiscoveryResponse.model_validate(item)


@router.patch("/candidates/{candidate_id}", response_model=SchemeDiscoveryResponse)
def update_candidate_review_endpoint(
    candidate_id: int,
    payload: CandidateReviewUpdateRequest,
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> SchemeDiscoveryResponse:
    try:
        item = update_candidate_review_status(
            db=db, candidate_id=candidate_id, review_status=payload.review_status
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return SchemeDiscoveryResponse.model_validate(item)


@router.get("/sources", response_model=list[SchemeSourceResponse])
def list_discovery_sources_endpoint(
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> list[SchemeSourceResponse]:
    return [SchemeSourceResponse.model_validate(s) for s in list_sources(db)]


@router.patch("/sources/{source_id}", response_model=SchemeSourceResponse)
def update_discovery_source_endpoint(
    source_id: int,
    payload: SourceUpdateRequest,
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> SchemeSourceResponse:
    try:
        source = set_source_enabled(db=db, source_id=source_id, is_enabled=payload.is_enabled)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return SchemeSourceResponse.model_validate(source)


@router.get("/runs", response_model=DiscoveryRunsWithSchedulerResponse)
def list_discovery_runs_endpoint(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> DiscoveryRunsWithSchedulerResponse:
    runs = list_discovery_runs(db=db, limit=limit, offset=offset)
    return DiscoveryRunsWithSchedulerResponse(
        scheduler=discovery_scheduler.status(),
        runs=[DiscoveryRunResponse.model_validate(r) for r in runs],
    )
