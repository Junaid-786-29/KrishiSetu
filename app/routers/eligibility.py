from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies.auth import assert_farmer_access, require_roles
from app.models import User
from app.rules.scheme_rules import InvalidSchemeRuleError
from app.services.eligibility_persistence import (
    assess_and_persist_eligibility,
    get_farmer_assessments,
)

router = APIRouter(prefix="/api/eligibility", tags=["eligibility"])


class EligibilityAssessRequest(BaseModel):
    farmer_id: int
    scheme_id: int
    rule_version: str | None = None


class EligibilityAssessmentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    farmer_id: int
    scheme_id: int
    rule_version: str
    assessment_status: str
    is_eligible: bool
    match_score: float
    matched_criteria: list[dict[str, Any]]
    unmet_criteria: list[dict[str, Any]]
    unknown_criteria: list[dict[str, Any]]
    explanation: str
    is_current: bool
    assessed_at: datetime


@router.post("/assess", response_model=EligibilityAssessmentResponse)
def assess_eligibility_endpoint(
    payload: EligibilityAssessRequest,
    current_user: User = Depends(require_roles("farmer", "admin")),
    db: Session = Depends(get_db),
) -> EligibilityAssessmentResponse:
    assert_farmer_access(current_user, payload.farmer_id)
    try:
        record = assess_and_persist_eligibility(
            db=db,
            farmer_id=payload.farmer_id,
            scheme_id=payload.scheme_id,
            rule_version=payload.rule_version,
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except InvalidSchemeRuleError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return EligibilityAssessmentResponse.model_validate(record)


@router.get("/farmers/{farmer_id}", response_model=list[EligibilityAssessmentResponse])
def list_farmer_assessments(
    farmer_id: int,
    current_user: User = Depends(require_roles("farmer", "admin")),
    db: Session = Depends(get_db),
) -> list[EligibilityAssessmentResponse]:
    assert_farmer_access(current_user, farmer_id)
    try:
        records = get_farmer_assessments(db=db, farmer_id=farmer_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return [EligibilityAssessmentResponse.model_validate(r) for r in records]
