from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies.auth import assert_farmer_access, require_roles
from app.models import User
from app.services.action_plan import generate_application_action_plan
from app.services.document_readiness import (
    DOCUMENT_CATEGORIES,
    calculate_scheme_document_readiness,
    list_farmer_documents,
    upsert_farmer_documents,
)

router = APIRouter(prefix="/api/farmers", tags=["documents"])

DocumentStatusType = Literal["available", "missing", "unknown", "not_applicable"]


class DocumentItemInput(BaseModel):
    document_type: str = Field(min_length=2, max_length=64)
    document_status: DocumentStatusType
    scheme_id: int | None = None
    notes: str | None = Field(default="", max_length=300)


class DocumentBatchUpdateRequest(BaseModel):
    documents: list[DocumentItemInput] = Field(min_length=1)


class FarmerDocumentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    farmer_id: int
    document_type: str
    document_status: str
    scheme_id: int | None
    notes: str
    updated_at: datetime


class FarmerDocumentsListResponse(BaseModel):
    farmer_id: int
    categories: dict[str, str]
    documents: list[FarmerDocumentResponse]
    verification_status: str = "self_reported"
    is_government_verified: bool = False


class ReadinessDocumentItem(BaseModel):
    document_type: str
    category_name: str
    label: str
    conditional: bool
    verified_requirement: bool
    status: str
    notes: str


class SchemeDocumentReadinessResponse(BaseModel):
    farmer_id: int
    scheme_id: int
    scheme_code: str
    scheme_name: str
    has_verified_requirements: bool
    unverified_warning: str | None
    readiness_percentage: float
    required_documents: list[ReadinessDocumentItem]
    available_documents: list[ReadinessDocumentItem]
    missing_documents: list[ReadinessDocumentItem]
    unknown_documents: list[ReadinessDocumentItem]
    not_applicable_documents: list[ReadinessDocumentItem]
    explanation: str
    verification_status: str
    is_government_verified: bool


class ActionPlanStepResponse(BaseModel):
    step_number: int
    title: str
    description: str
    completion_status: str
    related_document: str | None
    official_reference_url: str | None


class ApplicationActionPlanResponse(BaseModel):
    farmer_id: int
    scheme_id: int
    scheme_code: str
    scheme_name: str
    operational_status: str
    status_warning: str | None
    readiness_percentage: float
    eligibility_status: str
    application_submitted: bool
    submission_notice: str
    steps: list[ActionPlanStepResponse]


@router.get("/{farmer_id}/documents", response_model=FarmerDocumentsListResponse)
def get_farmer_documents_endpoint(
    farmer_id: int,
    current_user: User = Depends(require_roles("farmer", "admin")),
    db: Session = Depends(get_db),
) -> FarmerDocumentsListResponse:
    assert_farmer_access(current_user, farmer_id)
    try:
        docs = list_farmer_documents(db=db, farmer_id=farmer_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return FarmerDocumentsListResponse(
        farmer_id=farmer_id,
        categories=DOCUMENT_CATEGORIES,
        documents=[FarmerDocumentResponse.model_validate(d) for d in docs],
    )


@router.put("/{farmer_id}/documents", response_model=list[FarmerDocumentResponse])
def update_farmer_documents_endpoint(
    farmer_id: int,
    payload: DocumentBatchUpdateRequest,
    current_user: User = Depends(require_roles("farmer", "admin")),
    db: Session = Depends(get_db),
) -> list[FarmerDocumentResponse]:
    assert_farmer_access(current_user, farmer_id)
    try:
        records = upsert_farmer_documents(
            db=db,
            farmer_id=farmer_id,
            items=[item.model_dump() for item in payload.documents],
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return [FarmerDocumentResponse.model_validate(r) for r in records]


@router.get(
    "/{farmer_id}/documents/readiness/{scheme_id}",
    response_model=SchemeDocumentReadinessResponse,
)
def get_document_readiness_endpoint(
    farmer_id: int,
    scheme_id: int,
    current_user: User = Depends(require_roles("farmer", "admin")),
    db: Session = Depends(get_db),
) -> SchemeDocumentReadinessResponse:
    assert_farmer_access(current_user, farmer_id)
    try:
        result = calculate_scheme_document_readiness(
            db=db, farmer_id=farmer_id, scheme_id=scheme_id
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return SchemeDocumentReadinessResponse(**result)


@router.get(
    "/{farmer_id}/action-plan/{scheme_id}",
    response_model=ApplicationActionPlanResponse,
)
def get_action_plan_endpoint(
    farmer_id: int,
    scheme_id: int,
    current_user: User = Depends(require_roles("farmer", "admin")),
    db: Session = Depends(get_db),
) -> ApplicationActionPlanResponse:
    assert_farmer_access(current_user, farmer_id)
    try:
        plan = generate_application_action_plan(db=db, farmer_id=farmer_id, scheme_id=scheme_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return ApplicationActionPlanResponse(**plan)
