from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies.auth import require_roles
from app.models import User
from app.services.official_document_service import (
    DocumentValidationError,
    UnsafeDocumentURLError,
    download_and_process_document,
    get_official_document,
    list_candidate_documents,
    retry_document_processing,
)
from app.services.scheme_versioning import (
    list_proposed_eligibility_rules,
    list_scheme_versions,
    propose_scheme_from_extraction,
    review_proposed_eligibility_rule,
    review_scheme_proposal,
)

router = APIRouter(prefix="/api/admin", tags=["official-documents-and-versioning"])

ProposalTypeLiteral = Literal["create_scheme", "update_scheme"]
ProposalDecisionLiteral = Literal["approved", "rejected"]
RuleDecisionLiteral = Literal["approved_inactive", "active", "rejected"]


class DocumentFetchRequest(BaseModel):
    document_url: str | None = Field(default=None, max_length=500)


class OfficialDocumentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    discovery_id: int | None
    source_url: str
    stored_filename: str
    detected_format: str
    content_type: str
    file_size_bytes: int
    sha256_checksum: str
    processing_status: str
    ocr_required: bool
    extracted_text: str
    structured_segments: list[dict[str, Any]]
    error_message: str
    downloaded_at: datetime
    processed_at: datetime | None


class SchemeProposeRequest(BaseModel):
    proposal_type: ProposalTypeLiteral
    target_scheme_id: int | None = None
    proposed_values: dict[str, Any]
    change_notes: str = Field(default="", max_length=1000)
    proposed_criteria: list[dict[str, Any]] | None = None
    proposed_rule_version: str = Field(default="1.0.0", max_length=32)


class SchemeVersionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    scheme_id: int | None
    extraction_id: int | None
    proposal_type: str
    approval_status: str
    version_number: int
    previous_values: dict[str, Any]
    proposed_values: dict[str, Any]
    source_document_ids: list[int]
    proposed_by_user_id: int | None
    reviewed_by_user_id: int | None
    change_notes: str
    review_notes: str
    reviewed_at: datetime | None
    created_at: datetime


class SchemeProposalReviewRequest(BaseModel):
    decision: ProposalDecisionLiteral
    review_notes: str = Field(default="", max_length=1000)


class ProposedEligibilityRuleResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    scheme_version_id: int
    scheme_id: int | None
    rule_version: str
    criteria_payload: list[dict[str, Any]]
    status: str
    is_active: bool
    reviewed_by_user_id: int | None
    review_notes: str
    reviewed_at: datetime | None
    created_at: datetime


class ProposedRuleReviewRequest(BaseModel):
    decision: RuleDecisionLiteral
    criteria_payload: list[dict[str, Any]] | None = None
    review_notes: str = Field(default="", max_length=1000)


@router.post(
    "/scheme-discoveries/{discovery_id}/documents/fetch",
    response_model=OfficialDocumentResponse,
    status_code=status.HTTP_201_CREATED,
)
def fetch_candidate_document_endpoint(
    discovery_id: int,
    payload: DocumentFetchRequest,
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> OfficialDocumentResponse:
    try:
        doc = download_and_process_document(
            db=db, discovery_id=discovery_id, document_url=payload.document_url
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except (UnsafeDocumentURLError, DocumentValidationError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return OfficialDocumentResponse.model_validate(doc)


@router.get(
    "/scheme-discoveries/{discovery_id}/documents",
    response_model=list[OfficialDocumentResponse],
)
def list_candidate_documents_endpoint(
    discovery_id: int,
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> list[OfficialDocumentResponse]:
    try:
        docs = list_candidate_documents(db=db, discovery_id=discovery_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return [OfficialDocumentResponse.model_validate(d) for d in docs]


@router.get("/official-documents/{document_id}", response_model=OfficialDocumentResponse)
def get_official_document_endpoint(
    document_id: int,
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> OfficialDocumentResponse:
    try:
        doc = get_official_document(db=db, document_id=document_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return OfficialDocumentResponse.model_validate(doc)


@router.post("/official-documents/{document_id}/retry", response_model=OfficialDocumentResponse)
def retry_official_document_endpoint(
    document_id: int,
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> OfficialDocumentResponse:
    try:
        doc = retry_document_processing(db=db, document_id=document_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return OfficialDocumentResponse.model_validate(doc)


@router.post(
    "/scheme-extractions/{extraction_id}/propose-scheme",
    response_model=SchemeVersionResponse,
    status_code=status.HTTP_201_CREATED,
)
def propose_scheme_endpoint(
    extraction_id: int,
    payload: SchemeProposeRequest,
    admin_user: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> SchemeVersionResponse:
    try:
        version = propose_scheme_from_extraction(
            db=db,
            extraction_id=extraction_id,
            proposal_type=payload.proposal_type,
            proposed_values=payload.proposed_values,
            admin_user=admin_user,
            target_scheme_id=payload.target_scheme_id,
            change_notes=payload.change_notes,
            proposed_criteria=payload.proposed_criteria,
            proposed_rule_version=payload.proposed_rule_version,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return SchemeVersionResponse.model_validate(version)


@router.post("/scheme-versions/{version_id}/review", response_model=SchemeVersionResponse)
def review_scheme_proposal_endpoint(
    version_id: int,
    payload: SchemeProposalReviewRequest,
    admin_user: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> SchemeVersionResponse:
    try:
        version = review_scheme_proposal(
            db=db,
            version_id=version_id,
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
    return SchemeVersionResponse.model_validate(version)


@router.get("/schemes/{scheme_id}/versions", response_model=list[SchemeVersionResponse])
def list_scheme_versions_endpoint(
    scheme_id: int,
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> list[SchemeVersionResponse]:
    try:
        versions = list_scheme_versions(db=db, scheme_id=scheme_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return [SchemeVersionResponse.model_validate(v) for v in versions]


@router.get(
    "/proposed-eligibility-rules",
    response_model=list[ProposedEligibilityRuleResponse],
)
def list_proposed_rules_endpoint(
    status_filter: str | None = Query(default=None),
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> list[ProposedEligibilityRuleResponse]:
    rules = list_proposed_eligibility_rules(db=db, status_filter=status_filter)
    return [ProposedEligibilityRuleResponse.model_validate(r) for r in rules]


@router.post(
    "/proposed-eligibility-rules/{rule_id}/review",
    response_model=ProposedEligibilityRuleResponse,
)
def review_proposed_rule_endpoint(
    rule_id: int,
    payload: ProposedRuleReviewRequest,
    admin_user: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> ProposedEligibilityRuleResponse:
    try:
        rule = review_proposed_eligibility_rule(
            db=db,
            rule_id=rule_id,
            decision=payload.decision,
            admin_user=admin_user,
            criteria_payload=payload.criteria_payload,
            review_notes=payload.review_notes,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return ProposedEligibilityRuleResponse.model_validate(rule)
