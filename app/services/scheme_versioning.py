from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.models import (
    OfficialDocument,
    ProposedEligibilityRule,
    Scheme,
    SchemeExtraction,
    SchemeVersion,
    User,
)
from app.rules.scheme_rules import build_rule_set_from_payload

PROPOSAL_TYPES = frozenset({"create_scheme", "update_scheme"})
APPROVAL_DECISIONS = frozenset({"approved", "rejected"})
RULE_DECISIONS = frozenset({"approved_inactive", "active", "rejected"})

SCHEME_VERSIONED_FIELDS: tuple[str, ...] = (
    "scheme_code",
    "name",
    "department",
    "category",
    "benefit_type",
    "max_benefit_inr",
    "benefits",
    "description",
    "eligibility_summary",
    "required_documents",
    "application_url",
    "official_source_url",
    "operational_status",
    "state",
    "applicable_districts",
    "is_active",
)


def _snapshot_scheme(scheme: Scheme) -> dict[str, Any]:
    return {field: getattr(scheme, field) for field in SCHEME_VERSIONED_FIELDS}


def _next_version_number(db: Session, scheme_id: int | None) -> int:
    if scheme_id is None:
        return 1
    current_max = db.scalar(
        select(func.max(SchemeVersion.version_number)).where(SchemeVersion.scheme_id == scheme_id)
    )
    return int(current_max or 0) + 1


def propose_scheme_from_extraction(
    db: Session,
    extraction_id: int,
    proposal_type: str,
    proposed_values: dict[str, Any],
    admin_user: User,
    target_scheme_id: int | None = None,
    change_notes: str = "",
    proposed_criteria: list[dict[str, Any]] | None = None,
    proposed_rule_version: str = "1.0.0",
) -> SchemeVersion:
    if admin_user.role != "admin":
        raise PermissionError("Only an administrator can propose scheme changes.")
    if proposal_type not in PROPOSAL_TYPES:
        raise ValueError(f"Unsupported proposal_type: {proposal_type!r}")

    extraction = db.get(SchemeExtraction, extraction_id)
    if extraction is None:
        raise LookupError(f"SchemeExtraction with id={extraction_id} not found.")
    if extraction.extraction_status != "verified" or not extraction.is_officially_verified:
        raise ValueError("Extraction must be admin-verified before proposing a scheme change.")

    previous_values: dict[str, Any] = {}
    if proposal_type == "update_scheme":
        if target_scheme_id is None:
            raise ValueError("target_scheme_id is required for update_scheme proposals.")
        existing_scheme = db.get(Scheme, target_scheme_id)
        if existing_scheme is None:
            raise LookupError(f"Scheme with id={target_scheme_id} not found.")
        previous_values = _snapshot_scheme(existing_scheme)
    else:
        scheme_code = (proposed_values.get("scheme_code") or "").strip()
        if not scheme_code:
            raise ValueError("scheme_code is required for create_scheme proposals.")
        if db.scalar(select(Scheme.id).where(Scheme.scheme_code == scheme_code)) is not None:
            raise ValueError(f"Scheme with scheme_code={scheme_code!r} already exists.")

    source_doc_ids = list(
        db.scalars(
            select(OfficialDocument.id)
            .where(OfficialDocument.discovery_id == extraction.discovery_id)
            .order_by(OfficialDocument.id.asc())
        ).all()
    )

    try:
        version = SchemeVersion(
            scheme_id=target_scheme_id,
            extraction_id=extraction.id,
            proposal_type=proposal_type,
            approval_status="pending_approval",
            version_number=_next_version_number(db, target_scheme_id),
            previous_values=previous_values,
            proposed_values=proposed_values,
            source_document_ids=source_doc_ids,
            proposed_by_user_id=admin_user.id,
            change_notes=change_notes,
        )
        db.add(version)
        db.flush()

        criteria_list = proposed_criteria
        if criteria_list is None:
            raw_elig = extraction.extracted_data.get("eligibility_criteria") or []
            if raw_elig:
                criteria_list = [{"description": str(item), "mandatory": True} for item in raw_elig]

        if criteria_list:
            db.add(
                ProposedEligibilityRule(
                    scheme_version_id=version.id,
                    scheme_id=target_scheme_id,
                    rule_version=proposed_rule_version,
                    criteria_payload=criteria_list,
                    status="pending_review",
                    is_active=False,
                )
            )

        db.commit()
        db.refresh(version)
        return version
    except SQLAlchemyError:
        db.rollback()
        raise


def review_scheme_proposal(
    db: Session,
    version_id: int,
    decision: str,
    admin_user: User,
    review_notes: str = "",
) -> SchemeVersion:
    if admin_user.role != "admin":
        raise PermissionError("Only an administrator can approve or reject scheme proposals.")
    if decision not in APPROVAL_DECISIONS:
        raise ValueError(f"Unsupported approval decision: {decision!r}")

    version = db.get(SchemeVersion, version_id)
    if version is None:
        raise LookupError(f"SchemeVersion with id={version_id} not found.")
    if version.approval_status != "pending_approval":
        raise ValueError(f"SchemeVersion {version_id} is already {version.approval_status!r}.")

    now = datetime.now(timezone.utc)
    try:
        version.approval_status = decision
        version.reviewed_by_user_id = admin_user.id
        version.review_notes = review_notes
        version.reviewed_at = now
        version.updated_at = now

        if decision == "approved":
            vals = version.proposed_values
            if version.proposal_type == "create_scheme":
                scheme = Scheme(
                    scheme_code=vals["scheme_code"],
                    name=vals["name"],
                    department=vals.get("department", "Government Department"),
                    category=vals.get("category", "General"),
                    benefit_type=vals.get("benefit_type", "Financial Assistance"),
                    max_benefit_inr=int(vals.get("max_benefit_inr", 0)),
                    benefits=vals.get("benefits", {}),
                    description=vals.get("description", ""),
                    eligibility_summary=vals.get("eligibility_summary", ""),
                    required_documents=vals.get("required_documents", []),
                    application_url=vals.get("application_url"),
                    official_source_url=vals.get("official_source_url"),
                    operational_status=vals.get("operational_status", "unconfirmed"),
                    state=vals.get("state", "Karnataka"),
                    applicable_districts=vals.get("applicable_districts", []),
                    last_verified_at=now,
                    is_active=bool(vals.get("is_active", True)),
                    is_synthetic=False,
                )
                db.add(scheme)
                db.flush()
                version.scheme_id = scheme.id
            else:
                scheme = db.get(Scheme, version.scheme_id)
                if scheme is None:
                    raise LookupError(f"Target Scheme with id={version.scheme_id} not found.")
                for field in SCHEME_VERSIONED_FIELDS:
                    if field == "scheme_code":
                        continue
                    if field in vals and vals[field] is not None:
                        setattr(scheme, field, vals[field])
                scheme.last_verified_at = now
                scheme.is_synthetic = False

            # Link any proposed rules to scheme_id, keeping them INACTIVE until explicit rule review.
            proposed_rules = list(
                db.scalars(
                    select(ProposedEligibilityRule).where(
                        ProposedEligibilityRule.scheme_version_id == version.id
                    )
                ).all()
            )
            for rule in proposed_rules:
                rule.scheme_id = version.scheme_id
                rule.is_active = False

        db.commit()
        db.refresh(version)
        return version
    except SQLAlchemyError:
        db.rollback()
        raise


def list_scheme_versions(db: Session, scheme_id: int) -> list[SchemeVersion]:
    scheme = db.get(Scheme, scheme_id)
    if scheme is None:
        raise LookupError(f"Scheme with id={scheme_id} not found.")
    stmt = (
        select(SchemeVersion)
        .where(SchemeVersion.scheme_id == scheme_id)
        .order_by(SchemeVersion.version_number.desc(), SchemeVersion.id.desc())
    )
    return list(db.scalars(stmt).all())


def list_proposed_eligibility_rules(
    db: Session,
    status_filter: str | None = None,
) -> list[ProposedEligibilityRule]:
    stmt = select(ProposedEligibilityRule).order_by(ProposedEligibilityRule.id.desc())
    if status_filter:
        stmt = stmt.where(ProposedEligibilityRule.status == status_filter)
    return list(db.scalars(stmt).all())


def review_proposed_eligibility_rule(
    db: Session,
    rule_id: int,
    decision: str,
    admin_user: User,
    criteria_payload: list[dict[str, Any]] | None = None,
    review_notes: str = "",
) -> ProposedEligibilityRule:
    if admin_user.role != "admin":
        raise PermissionError("Only an administrator can review or activate eligibility rules.")
    if decision not in RULE_DECISIONS:
        raise ValueError(f"Unsupported rule decision: {decision!r}")

    rule = db.get(ProposedEligibilityRule, rule_id)
    if rule is None:
        raise LookupError(f"ProposedEligibilityRule with id={rule_id} not found.")

    now = datetime.now(timezone.utc)
    payload_to_validate = criteria_payload if criteria_payload is not None else rule.criteria_payload
    if decision == "active":
        scheme = db.get(Scheme, rule.scheme_id) if rule.scheme_id else None
        scheme_code = scheme.scheme_code if scheme is not None else f"RULE-{rule.id}"
        build_rule_set_from_payload(
            scheme_code=scheme_code,
            rule_version=rule.rule_version,
            criteria_payload=payload_to_validate,
        )

    try:
        if criteria_payload is not None:
            rule.criteria_payload = criteria_payload
        rule.status = decision
        rule.is_active = decision == "active"
        rule.reviewed_by_user_id = admin_user.id
        rule.review_notes = review_notes
        rule.reviewed_at = now
        rule.updated_at = now
        db.commit()
        db.refresh(rule)
        return rule
    except SQLAlchemyError:
        db.rollback()
        raise
