from datetime import datetime
import re
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies.auth import assert_farmer_access, require_roles
from app.models import User
from app.services.farmer_service import (
    create_farmer,
    delete_farmer,
    get_farmer_by_id,
    list_farmers,
    update_farmer,
)
from app.services.profile_completeness import calculate_profile_completeness

router = APIRouter(prefix="/api/farmers", tags=["farmers"])

PIN_CODE_RE = re.compile(r"^[1-9][0-9]{5}$")
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")

GenderType = Literal["male", "female", "other", "prefer_not_to_say"]
SocialCategoryType = Literal["General", "OBC", "SC", "ST", "Other"]
IrrigationType = Literal["Rainfed", "Canal", "Borewell", "Drip", "Sprinkler", "Tank", "Other"]
CultivationRoleType = Literal["owner_cultivator", "tenant_farmer", "sharecropper", "allied_sector"]
FarmingActivityType = Literal[
    "crop_cultivation", "horticulture", "dairy", "animal_husbandry", "fisheries", "mixed"
]


class FarmerBasePayload(BaseModel):
    age_years: int | None = Field(default=None, ge=18, le=120)
    gender: GenderType | None = None
    phone: str | None = Field(default=None, max_length=20)
    email: str | None = Field(default=None, max_length=160)
    taluk: str | None = Field(default=None, max_length=64)
    village: str | None = Field(default=None, max_length=80)
    pin_code: str | None = None
    landholding_acres: float | None = Field(default=None, ge=0.0, le=10000.0)
    cultivation_role: CultivationRoleType | None = None
    irrigation_type: IrrigationType | None = None
    primary_crop: str | None = Field(default=None, max_length=64)
    secondary_crops: list[str] | None = None
    farming_activity: FarmingActivityType | None = None
    social_category: SocialCategoryType | None = None
    annual_income_inr: int | None = Field(default=None, ge=0)
    annual_income_range: str | None = Field(default=None, max_length=64)
    food_processing_activity: bool | None = None
    business_intent: str | None = Field(default=None, max_length=160)
    plant_machinery_investment_inr: int | None = Field(default=None, ge=0)
    annual_turnover_inr: int | None = Field(default=None, ge=0)
    odop_aligned: bool | None = None
    fruits_id_registered: bool | None = None
    fruits_id_number: str | None = Field(default=None, max_length=64)
    land_ownership_verified: bool | None = None

    @field_validator("email")
    @classmethod
    def _validate_email(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip().lower()
        if not cleaned:
            return None
        if not EMAIL_RE.match(cleaned):
            raise ValueError("email must be a valid email address.")
        return cleaned

    @field_validator("pin_code")
    @classmethod
    def _validate_pin_code(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not PIN_CODE_RE.match(cleaned):
            raise ValueError("pin_code must be a valid 6-digit Indian PIN code.")
        return cleaned


class FarmerCreateRequest(FarmerBasePayload):
    farmer_code: str | None = Field(default=None, max_length=32)
    full_name: str = Field(min_length=2, max_length=120)
    state: str = Field(default="Karnataka", min_length=2, max_length=64)
    district: str = Field(min_length=2, max_length=64)


class FarmerUpdateRequest(FarmerBasePayload):
    full_name: str | None = Field(default=None, min_length=2, max_length=120)
    state: str | None = Field(default=None, min_length=2, max_length=64)
    district: str | None = Field(default=None, min_length=2, max_length=64)


class ProfileCompletenessResponse(BaseModel):
    farmer_id: int
    completed_fields: list[str]
    missing_required_fields: list[str]
    missing_optional_fields: list[str]
    completeness_percentage: float
    required_completeness_percentage: float
    scheme_missing_fields: dict[str, list[dict[str, Any]]]
    verification_status: str
    is_government_verified: bool


class FarmerProfileResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    farmer_code: str
    full_name: str
    email: str | None = None
    age_years: int | None
    gender: str | None
    state: str
    district: str
    taluk: str | None
    village: str | None
    pin_code: str | None
    landholding_acres: float | None
    cultivation_role: str | None
    irrigation_type: str | None
    primary_crop: str | None
    secondary_crops: list[str]
    farming_activity: str | None
    social_category: str | None
    annual_income_inr: int | None
    annual_income_range: str | None
    food_processing_activity: bool | None
    business_intent: str | None
    plant_machinery_investment_inr: int | None
    annual_turnover_inr: int | None
    odop_aligned: bool | None
    fruits_id_registered: bool | None
    land_ownership_verified: bool | None
    verification_source: str
    is_synthetic: bool
    created_at: datetime
    updated_at: datetime
    completeness: ProfileCompletenessResponse | None = None


class FarmerSummaryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    farmer_code: str
    full_name: str
    state: str
    district: str
    landholding_acres: float | None
    primary_crop: str | None
    irrigation_type: str | None
    verification_source: str
    is_synthetic: bool


def _serialize_farmer_with_completeness(farmer: Any) -> FarmerProfileResponse:
    response = FarmerProfileResponse.model_validate(farmer)
    response.completeness = ProfileCompletenessResponse(**calculate_profile_completeness(farmer))
    return response


@router.post("", response_model=FarmerProfileResponse, status_code=status.HTTP_201_CREATED)
def create_farmer_endpoint(
    payload: FarmerCreateRequest,
    current_user: User = Depends(require_roles("farmer", "admin")),
    db: Session = Depends(get_db),
) -> FarmerProfileResponse:
    if current_user.role == "farmer" and current_user.farmer_id is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Authenticated farmer already has a profile.",
        )
    try:
        farmer = create_farmer(db=db, data=payload.model_dump(exclude_none=True))
        if current_user.role == "farmer":
            current_user.farmer_id = farmer.id
            db.add(current_user)
            db.commit()
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return _serialize_farmer_with_completeness(farmer)


@router.get("", response_model=list[FarmerSummaryResponse])
def list_farmers_endpoint(
    state: str | None = Query(default=None),
    district: str | None = Query(default=None),
    include_synthetic: bool = Query(default=True),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> list[FarmerSummaryResponse]:
    farmers = list_farmers(
        db=db,
        state=state,
        district=district,
        include_synthetic=include_synthetic,
        limit=limit,
        offset=offset,
    )
    return [FarmerSummaryResponse.model_validate(f) for f in farmers]


@router.get("/{farmer_id}", response_model=FarmerProfileResponse)
def get_farmer_endpoint(
    farmer_id: int,
    current_user: User = Depends(require_roles("farmer", "admin")),
    db: Session = Depends(get_db),
) -> FarmerProfileResponse:
    assert_farmer_access(current_user, farmer_id)
    try:
        farmer = get_farmer_by_id(db=db, farmer_id=farmer_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return _serialize_farmer_with_completeness(farmer)


@router.put("/{farmer_id}", response_model=FarmerProfileResponse)
def update_farmer_endpoint(
    farmer_id: int,
    payload: FarmerUpdateRequest,
    current_user: User = Depends(require_roles("farmer", "admin")),
    db: Session = Depends(get_db),
) -> FarmerProfileResponse:
    assert_farmer_access(current_user, farmer_id)
    try:
        updates = payload.model_dump(exclude_unset=True)
        farmer = update_farmer(db=db, farmer_id=farmer_id, updates=updates)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return _serialize_farmer_with_completeness(farmer)


@router.delete("/{farmer_id}")
def delete_farmer_endpoint(
    farmer_id: int,
    current_user: User = Depends(require_roles("farmer", "admin")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    assert_farmer_access(current_user, farmer_id)
    try:
        delete_farmer(db=db, farmer_id=farmer_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return {"deleted": True, "farmer_id": farmer_id}
