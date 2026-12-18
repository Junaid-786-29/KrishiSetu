from sqlalchemy import select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.models import EligibilityAssessment, Farmer, Scheme
from app.rules.scheme_rules import SchemeRuleSet, get_scheme_rule_set
from app.services.eligibility_engine import evaluate_eligibility


def assess_and_persist_eligibility(
    db: Session,
    farmer_id: int,
    scheme_id: int,
    rule_version: str | None = None,
    rule_set: SchemeRuleSet | None = None,
) -> EligibilityAssessment:
    farmer = db.get(Farmer, farmer_id)
    if farmer is None:
        raise LookupError(f"Farmer with id={farmer_id} not found.")

    scheme = db.get(Scheme, scheme_id)
    if scheme is None:
        raise LookupError(f"Scheme with id={scheme_id} not found.")

    resolved_rules = rule_set if rule_set is not None else get_scheme_rule_set(scheme.scheme_code, rule_version)
    result = evaluate_eligibility(farmer, resolved_rules)

    existing = db.scalar(
        select(EligibilityAssessment).where(
            EligibilityAssessment.farmer_id == farmer.id,
            EligibilityAssessment.scheme_id == scheme.id,
            EligibilityAssessment.rule_version == result.rule_version,
        )
    )

    try:
        db.execute(
            update(EligibilityAssessment)
            .where(
                EligibilityAssessment.farmer_id == farmer.id,
                EligibilityAssessment.scheme_id == scheme.id,
                EligibilityAssessment.rule_version != result.rule_version,
                EligibilityAssessment.is_current.is_(True),
            )
            .values(is_current=False)
        )
        if existing is None:
            record = EligibilityAssessment(
                farmer_id=farmer.id,
                scheme_id=scheme.id,
                rule_version=result.rule_version,
                is_eligible=result.is_eligible,
                match_score=result.match_score,
                assessment_status=result.outcome.value,
                matched_criteria=result.matched_criteria,
                unmet_criteria=result.unmet_criteria,
                unknown_criteria=result.unknown_criteria,
                explanation=result.explanation,
                remarks=result.explanation,
                is_current=True,
                assessed_at=result.assessed_at,
            )
            db.add(record)
        else:
            existing.is_eligible = result.is_eligible
            existing.match_score = result.match_score
            existing.assessment_status = result.outcome.value
            existing.matched_criteria = result.matched_criteria
            existing.unmet_criteria = result.unmet_criteria
            existing.unknown_criteria = result.unknown_criteria
            existing.explanation = result.explanation
            existing.remarks = result.explanation
            existing.is_current = True
            existing.assessed_at = result.assessed_at
            record = existing

        db.commit()
        db.refresh(record)
        return record
    except SQLAlchemyError:
        db.rollback()
        raise


def get_farmer_assessments(db: Session, farmer_id: int) -> list[EligibilityAssessment]:
    farmer = db.get(Farmer, farmer_id)
    if farmer is None:
        raise LookupError(f"Farmer with id={farmer_id} not found.")
    stmt = (
        select(EligibilityAssessment)
        .where(EligibilityAssessment.farmer_id == farmer_id)
        .order_by(EligibilityAssessment.assessed_at.desc(), EligibilityAssessment.id.desc())
    )
    return list(db.scalars(stmt).all())
