from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Farmer, Scheme
from app.rules.scheme_rules import InvalidSchemeRuleError, get_scheme_rule_set
from app.services.eligibility_engine import AssessmentOutcome, evaluate_eligibility


def get_status_warning(scheme: Scheme) -> str | None:
    if scheme.is_synthetic:
        return "Illustrative synthetic placeholder scheme for demo purposes only; not an official government scheme."
    if scheme.operational_status == "unconfirmed":
        return "Operational status is currently unconfirmed; verify application intake on the official source."
    if scheme.operational_status == "temporarily_unavailable":
        return "Scheme applications are currently marked temporarily unavailable."
    if scheme.operational_status == "expired":
        return "Scheme period has expired and is excluded from active opportunities."
    return None


def _matches_district(scheme: Scheme, district: str | None) -> bool:
    if not district:
        return True
    if not scheme.applicable_districts:
        return True
    return district.lower() in {d.lower() for d in scheme.applicable_districts}


def list_schemes(
    db: Session,
    state: str | None = None,
    district: str | None = None,
    category: str | None = None,
    operational_status: str | None = None,
    include_expired: bool = False,
    include_unconfirmed: bool = True,
    include_synthetic: bool = True,
) -> list[Scheme]:
    stmt = select(Scheme).order_by(Scheme.is_synthetic.asc(), Scheme.name.asc())
    schemes = list(db.scalars(stmt).all())

    filtered: list[Scheme] = []
    for scheme in schemes:
        if not include_synthetic and scheme.is_synthetic:
            continue
        if not include_expired and scheme.operational_status == "expired":
            continue
        if not include_unconfirmed and scheme.operational_status == "unconfirmed":
            continue
        if operational_status and scheme.operational_status != operational_status:
            continue
        if state and scheme.state not in {state, "All India"}:
            continue
        if category and scheme.category.lower() != category.lower():
            continue
        if not _matches_district(scheme, district):
            continue
        filtered.append(scheme)
    return filtered


def get_scheme_by_id(db: Session, scheme_id: int) -> Scheme:
    scheme = db.get(Scheme, scheme_id)
    if scheme is None:
        raise LookupError(f"Scheme with id={scheme_id} not found.")
    return scheme


def get_scheme_categories(db: Session, include_synthetic: bool = True) -> list[str]:
    stmt = select(Scheme.category).distinct()
    if not include_synthetic:
        stmt = stmt.where(Scheme.is_synthetic.is_(False))
    return sorted(db.scalars(stmt).all())


def _map_match_category(outcome: AssessmentOutcome) -> str:
    if outcome == AssessmentOutcome.LIKELY_ELIGIBLE:
        return "potential_match"
    if outcome == AssessmentOutcome.MANUAL_VERIFICATION:
        return "manual_verification_required"
    if outcome == AssessmentOutcome.INSUFFICIENT_INFORMATION:
        return "needs_more_info"
    return "not_eligible"


def discover_schemes_for_farmer(
    db: Session,
    farmer_id: int,
    category: str | None = None,
    include_unconfirmed: bool = True,
    include_synthetic: bool = False,
) -> dict[str, Any]:
    farmer = db.get(Farmer, farmer_id)
    if farmer is None:
        raise LookupError(f"Farmer with id={farmer_id} not found.")

    candidates = list_schemes(
        db=db,
        state=farmer.state,
        district=farmer.district,
        category=category,
        include_expired=False,
        include_unconfirmed=include_unconfirmed,
        include_synthetic=include_synthetic,
    )

    discovered: list[dict[str, Any]] = []
    for scheme in candidates:
        try:
            rule_set = get_scheme_rule_set(scheme.scheme_code)
            eval_result = evaluate_eligibility(farmer, rule_set)
            eligibility_status = eval_result.outcome.value
            match_category = _map_match_category(eval_result.outcome)
            rule_version = eval_result.rule_version
            matched_criteria = eval_result.matched_criteria
            unmet_criteria = eval_result.unmet_criteria
            unknown_criteria = eval_result.unknown_criteria
            explanation = eval_result.explanation
        except InvalidSchemeRuleError:
            eligibility_status = "unassessed"
            match_category = "unassessed"
            rule_version = None
            matched_criteria = []
            unmet_criteria = []
            unknown_criteria = []
            explanation = "Structured eligibility rules are not registered for this scheme."

        discovered.append(
            {
                "scheme": scheme,
                "status_warning": get_status_warning(scheme),
                "eligibility_status": eligibility_status,
                "match_category": match_category,
                "rule_version": rule_version,
                "matched_criteria": matched_criteria,
                "unmet_criteria": unmet_criteria,
                "unknown_criteria": unknown_criteria,
                "explanation": explanation,
            }
        )

    return {
        "farmer_id": farmer.id,
        "farmer_code": farmer.farmer_code,
        "state": farmer.state,
        "district": farmer.district,
        "schemes": discovered,
    }
