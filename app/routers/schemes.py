from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies.auth import assert_farmer_access, require_roles
from app.models import User
from app.services.scheme_discovery import (
    discover_schemes_for_farmer,
    get_scheme_by_id,
    get_scheme_categories,
    get_status_warning,
    list_schemes,
)

router = APIRouter(prefix="/api/schemes", tags=["schemes"])


class SchemeResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    scheme_code: str
    scheme_name: str
    description: str
    department: str
    category: str
    benefit_type: str
    max_benefit_inr: int
    benefits: dict[str, Any]
    eligibility_summary: str
    required_documents: list[str]
    application_url: str | None
    official_source_url: str | None
    operational_status: str
    state: str
    applicable_districts: list[str]
    last_verified_at: datetime | None
    is_synthetic: bool
    is_active: bool
    status_warning: str | None = None


class DiscoveredSchemeItem(BaseModel):
    scheme: SchemeResponse
    status_warning: str | None
    eligibility_status: str
    match_category: str
    rule_version: str | None
    matched_criteria: list[dict[str, Any]]
    unmet_criteria: list[dict[str, Any]]
    unknown_criteria: list[dict[str, Any]]
    explanation: str


class FarmerSchemeDiscoveryResponse(BaseModel):
    farmer_id: int
    farmer_code: str
    state: str
    district: str
    schemes: list[DiscoveredSchemeItem]


def _to_scheme_response(scheme: Any) -> SchemeResponse:
    item = SchemeResponse.model_validate(scheme)
    item.status_warning = get_status_warning(scheme)
    return item


@router.get("", response_model=list[SchemeResponse])
def list_schemes_endpoint(
    state: str | None = Query(default=None),
    district: str | None = Query(default=None),
    category: str | None = Query(default=None),
    operational_status: str | None = Query(default=None),
    include_expired: bool = Query(default=False),
    include_unconfirmed: bool = Query(default=True),
    include_synthetic: bool = Query(default=True),
    db: Session = Depends(get_db),
) -> list[SchemeResponse]:
    schemes = list_schemes(
        db=db,
        state=state,
        district=district,
        category=category,
        operational_status=operational_status,
        include_expired=include_expired,
        include_unconfirmed=include_unconfirmed,
        include_synthetic=include_synthetic,
    )
    return [_to_scheme_response(s) for s in schemes]


@router.get("/categories", response_model=list[str])
def list_scheme_categories_endpoint(
    include_synthetic: bool = Query(default=True),
    db: Session = Depends(get_db),
) -> list[str]:
    return get_scheme_categories(db=db, include_synthetic=include_synthetic)


@router.get("/discover/{farmer_id}", response_model=FarmerSchemeDiscoveryResponse)
def discover_schemes_endpoint(
    farmer_id: int,
    category: str | None = Query(default=None),
    include_unconfirmed: bool = Query(default=True),
    include_synthetic: bool = Query(default=False),
    current_user: User = Depends(require_roles("farmer", "admin")),
    db: Session = Depends(get_db),
) -> FarmerSchemeDiscoveryResponse:
    assert_farmer_access(current_user, farmer_id)
    try:
        result = discover_schemes_for_farmer(
            db=db,
            farmer_id=farmer_id,
            category=category,
            include_unconfirmed=include_unconfirmed,
            include_synthetic=include_synthetic,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    return FarmerSchemeDiscoveryResponse(
        farmer_id=result["farmer_id"],
        farmer_code=result["farmer_code"],
        state=result["state"],
        district=result["district"],
        schemes=[
            DiscoveredSchemeItem(
                scheme=_to_scheme_response(item["scheme"]),
                status_warning=item["status_warning"],
                eligibility_status=item["eligibility_status"],
                match_category=item["match_category"],
                rule_version=item["rule_version"],
                matched_criteria=item["matched_criteria"],
                unmet_criteria=item["unmet_criteria"],
                unknown_criteria=item["unknown_criteria"],
                explanation=item["explanation"],
            )
            for item in result["schemes"]
        ],
    )


@router.get("/{scheme_id}", response_model=SchemeResponse)
def get_scheme_endpoint(
    scheme_id: int,
    db: Session = Depends(get_db),
) -> SchemeResponse:
    try:
        scheme = get_scheme_by_id(db=db, scheme_id=scheme_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return _to_scheme_response(scheme)
