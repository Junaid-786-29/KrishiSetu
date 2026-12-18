from datetime import date, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies.auth import assert_farmer_access, require_roles
from app.models import Application, User
from app.services.application_service import (
    create_application,
    get_application_by_id,
    list_farmer_applications,
    update_application,
    update_application_status,
)

router = APIRouter(tags=["applications"])

ApplicationStatusType = Literal[
    "draft", "preparing", "submitted", "under_review", "approved", "rejected", "disbursed"
]

SELF_REPORTED_NOTICE = (
    "Application information is self-reported by the farmer. KrishiSetu is not connected to "
    "government application systems and does not independently verify application status."
)


class ApplicationCreateRequest(BaseModel):
    farmer_id: int
    scheme_id: int
    reference_number: str | None = Field(default=None, max_length=80)
    status: ApplicationStatusType = "preparing"
    application_date: date | None = None
    farmer_notes: str = Field(default="", max_length=1000)
    official_portal_url: str | None = Field(default=None, max_length=500)


class ApplicationUpdateRequest(BaseModel):
    reference_number: str | None = Field(default=None, max_length=80)
    application_date: date | None = None
    farmer_notes: str | None = Field(default=None, max_length=1000)
    official_portal_url: str | None = Field(default=None, max_length=500)


class ApplicationStatusUpdateRequest(BaseModel):
    status: ApplicationStatusType
    note: str = Field(default="", max_length=500)


class ApplicationHistoryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    previous_status: str | None
    new_status: str
    event_date: datetime
    note: str
    status_source: str


class ApplicationResponse(BaseModel):
    id: int
    application_number: str
    reference_number: str | None
    farmer_id: int
    scheme_id: int
    scheme_code: str
    scheme_name: str
    status: str
    application_date: date | None
    farmer_notes: str
    official_portal_url: str | None
    status_source: str
    is_government_verified: bool
    self_reported_notice: str
    created_at: datetime
    updated_at: datetime
    history: list[ApplicationHistoryResponse]


def _serialize_application(app_record: Application) -> ApplicationResponse:
    return ApplicationResponse(
        id=app_record.id,
        application_number=app_record.application_number,
        reference_number=app_record.reference_number,
        farmer_id=app_record.farmer_id,
        scheme_id=app_record.scheme_id,
        scheme_code=app_record.scheme.scheme_code,
        scheme_name=app_record.scheme.name,
        status=app_record.status,
        application_date=app_record.application_date,
        farmer_notes=app_record.farmer_notes,
        official_portal_url=app_record.official_portal_url,
        status_source=app_record.status_source,
        is_government_verified=False,
        self_reported_notice=SELF_REPORTED_NOTICE,
        created_at=app_record.created_at,
        updated_at=app_record.updated_at,
        history=[ApplicationHistoryResponse.model_validate(h) for h in app_record.history],
    )


@router.post(
    "/api/applications",
    response_model=ApplicationResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_application_endpoint(
    payload: ApplicationCreateRequest,
    current_user: User = Depends(require_roles("farmer", "admin")),
    db: Session = Depends(get_db),
) -> ApplicationResponse:
    assert_farmer_access(current_user, payload.farmer_id)
    try:
        record = create_application(db=db, data=payload.model_dump())
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return _serialize_application(record)


@router.get(
    "/api/farmers/{farmer_id}/applications",
    response_model=list[ApplicationResponse],
)
def list_farmer_applications_endpoint(
    farmer_id: int,
    current_user: User = Depends(require_roles("farmer", "admin")),
    db: Session = Depends(get_db),
) -> list[ApplicationResponse]:
    assert_farmer_access(current_user, farmer_id)
    try:
        records = list_farmer_applications(db=db, farmer_id=farmer_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return [_serialize_application(r) for r in records]


@router.get("/api/applications/{application_id}", response_model=ApplicationResponse)
def get_application_endpoint(
    application_id: int,
    current_user: User = Depends(require_roles("farmer", "admin")),
    db: Session = Depends(get_db),
) -> ApplicationResponse:
    try:
        record = get_application_by_id(db=db, application_id=application_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    assert_farmer_access(current_user, record.farmer_id)
    return _serialize_application(record)


@router.put("/api/applications/{application_id}", response_model=ApplicationResponse)
def update_application_endpoint(
    application_id: int,
    payload: ApplicationUpdateRequest,
    current_user: User = Depends(require_roles("farmer", "admin")),
    db: Session = Depends(get_db),
) -> ApplicationResponse:
    try:
        existing = get_application_by_id(db=db, application_id=application_id)
        assert_farmer_access(current_user, existing.farmer_id)
        record = update_application(
            db=db,
            application_id=application_id,
            updates=payload.model_dump(exclude_unset=True),
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return _serialize_application(record)


@router.put("/api/applications/{application_id}/status", response_model=ApplicationResponse)
def update_application_status_endpoint(
    application_id: int,
    payload: ApplicationStatusUpdateRequest,
    current_user: User = Depends(require_roles("farmer", "admin")),
    db: Session = Depends(get_db),
) -> ApplicationResponse:
    try:
        existing = get_application_by_id(db=db, application_id=application_id)
        assert_farmer_access(current_user, existing.farmer_id)
        record = update_application_status(
            db=db,
            application_id=application_id,
            new_status=payload.status,
            note=payload.note,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return _serialize_application(record)
