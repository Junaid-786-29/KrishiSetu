from datetime import date
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies.auth import require_roles
from app.models import User
from app.routers.auth import UserPublicResponse
from app.services.auth_service import (
    create_staff_or_admin_user,
    get_aggregate_system_summary,
    list_users,
    update_user_role_or_status,
)
from app.services.department_reporting import (
    get_application_status_stats,
    get_district_farmer_stats,
    get_document_readiness_stats,
    get_eligibility_outcome_stats,
    get_scheme_category_stats,
    get_scheme_monitoring_stats,
)

router = APIRouter(prefix="/api/admin", tags=["admin"])

RoleType = Literal["farmer", "department_officer", "admin"]


class AdminCreateUserRequest(BaseModel):
    username: str = Field(min_length=3, max_length=80, pattern=r"^[A-Za-z0-9_.-]+$")
    password: str = Field(min_length=8, max_length=128)
    full_name: str = Field(min_length=2, max_length=120)
    role: RoleType


class AdminUpdateUserRoleRequest(BaseModel):
    role: RoleType | None = None
    is_active: bool | None = None


@router.get("/users", response_model=list[UserPublicResponse])
def list_users_endpoint(
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> list[UserPublicResponse]:
    return [UserPublicResponse.model_validate(u) for u in list_users(db)]


@router.post("/users", response_model=UserPublicResponse, status_code=status.HTTP_201_CREATED)
def create_user_endpoint(
    payload: AdminCreateUserRequest,
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> UserPublicResponse:
    try:
        user = create_staff_or_admin_user(
            db=db,
            username=payload.username,
            password=payload.password,
            full_name=payload.full_name,
            role=payload.role,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return UserPublicResponse.model_validate(user)


@router.put("/users/{user_id}/role", response_model=UserPublicResponse)
def update_user_role_endpoint(
    user_id: int,
    payload: AdminUpdateUserRoleRequest,
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> UserPublicResponse:
    try:
        user = update_user_role_or_status(
            db=db,
            user_id=user_id,
            role=payload.role,
            is_active=payload.is_active,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return UserPublicResponse.model_validate(user)


@router.get("/reports/summary")
def aggregate_summary_endpoint(
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    district: str | None = Query(default=None),
    _user: User = Depends(require_roles("department_officer", "admin")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        return get_aggregate_system_summary(
            db, start_date=start_date, end_date=end_date, district=district
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get("/reports/schemes")
def scheme_monitoring_endpoint(
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    district: str | None = Query(default=None),
    _user: User = Depends(require_roles("department_officer", "admin")),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    try:
        return get_scheme_monitoring_stats(
            db, start_date=start_date, end_date=end_date, district=district
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get("/reports/districts")
def district_stats_endpoint(
    district: str | None = Query(default=None),
    _user: User = Depends(require_roles("department_officer", "admin")),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    return get_district_farmer_stats(db, district=district)


@router.get("/reports/eligibility")
def eligibility_stats_endpoint(
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    district: str | None = Query(default=None),
    _user: User = Depends(require_roles("department_officer", "admin")),
    db: Session = Depends(get_db),
) -> dict[str, int]:
    try:
        return get_eligibility_outcome_stats(
            db, start_date=start_date, end_date=end_date, district=district
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get("/reports/documents")
def document_stats_endpoint(
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    district: str | None = Query(default=None),
    _user: User = Depends(require_roles("department_officer", "admin")),
    db: Session = Depends(get_db),
) -> dict[str, int]:
    try:
        return get_document_readiness_stats(
            db, start_date=start_date, end_date=end_date, district=district
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get("/reports/categories")
def scheme_category_stats_endpoint(
    _user: User = Depends(require_roles("department_officer", "admin")),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    return get_scheme_category_stats(db)


@router.get("/reports/applications")
def application_status_stats_endpoint(
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    district: str | None = Query(default=None),
    _user: User = Depends(require_roles("department_officer", "admin")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    try:
        return get_application_status_stats(
            db, start_date=start_date, end_date=end_date, district=district
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
