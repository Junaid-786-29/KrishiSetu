from datetime import datetime, timezone
import hashlib
import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.models import (
    DatasetImportRecord,
    EligibilityAssessment,
    Farmer,
    FarmerCropRecord,
    NotificationEvent,
    ProposedEligibilityRule,
    Scheme,
    SchemeVersion,
)
from app.rules.scheme_rules import (
    InvalidSchemeRuleError,
    SchemeRuleSet,
    build_rule_set_from_payload,
    get_scheme_rule_set,
)
from app.services.document_readiness import calculate_scheme_document_readiness
from app.services.eligibility_persistence import assess_and_persist_eligibility
from app.services.scheme_discovery import _matches_district, _map_match_category
from app.services.eligibility_engine import AssessmentOutcome

PRELIMINARY_DISCLAIMER = (
    "Preliminary deterministic match based on self-reported farmer details; "
    "this does not constitute official government approval or sanction."
)


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _get_government_level(scheme: Scheme) -> str:
    return "central" if scheme.state == "All India" else "state"


def _get_latest_approved_scheme_version(db: Session, scheme_id: int) -> int:
    version_num = db.scalar(
        select(SchemeVersion.version_number)
        .where(
            SchemeVersion.scheme_id == scheme_id,
            SchemeVersion.approval_status == "approved",
        )
        .order_by(SchemeVersion.version_number.desc(), SchemeVersion.id.desc())
        .limit(1)
    )
    return int(version_num or 1)


def is_scheme_applicable_for_matching(
    scheme: Scheme,
    farmer: Farmer,
    now: datetime | None = None,
) -> bool:
    if not scheme.is_active or scheme.is_synthetic:
        return False
    if scheme.last_verified_at is None:
        return False
    if scheme.operational_status != "active":
        return False

    ref_now = _as_utc(now) or datetime.now(timezone.utc)
    eff_from = _as_utc(scheme.effective_from)
    eff_until = _as_utc(scheme.effective_until)
    if eff_from is not None and ref_now < eff_from:
        return False
    if eff_until is not None and ref_now > eff_until:
        return False

    if scheme.state not in {farmer.state, "All India"}:
        return False
    if not _matches_district(scheme, farmer.district):
        return False
    return True


def _resolve_active_rule_set(db: Session, scheme: Scheme) -> SchemeRuleSet | None:
    proposed_rule = db.scalar(
        select(ProposedEligibilityRule)
        .where(
            ProposedEligibilityRule.scheme_id == scheme.id,
            ProposedEligibilityRule.status == "active",
            ProposedEligibilityRule.is_active.is_(True),
        )
        .order_by(ProposedEligibilityRule.reviewed_at.desc(), ProposedEligibilityRule.id.desc())
        .limit(1)
    )
    if proposed_rule is not None:
        try:
            return build_rule_set_from_payload(
                scheme_code=scheme.scheme_code,
                rule_version=proposed_rule.rule_version,
                criteria_payload=proposed_rule.criteria_payload,
            )
        except InvalidSchemeRuleError:
            return None

    try:
        rule_set = get_scheme_rule_set(scheme.scheme_code)
    except InvalidSchemeRuleError:
        return None
    if rule_set.is_illustrative:
        return None
    return rule_set


def _create_notification_event_idempotent(
    db: Session,
    farmer_id: int,
    scheme_id: int,
    event_type: str,
    idempotency_key: str,
    scheme_version: int,
    rule_version: str | None,
    payload: dict[str, Any],
    previous_outcome: str | None = None,
    new_outcome: str | None = None,
) -> tuple[NotificationEvent, bool]:
    existing = db.scalar(
        select(NotificationEvent).where(NotificationEvent.idempotency_key == idempotency_key)
    )
    if existing is not None:
        return existing, False

    event = NotificationEvent(
        farmer_id=farmer_id,
        scheme_id=scheme_id,
        event_type=event_type,
        idempotency_key=idempotency_key,
        previous_outcome=previous_outcome,
        new_outcome=new_outcome,
        scheme_version=scheme_version,
        rule_version=rule_version,
        payload=payload,
        status="pending",
        is_read=False,
    )
    try:
        with db.begin_nested():
            db.add(event)
            db.flush()
        db.commit()
        db.refresh(event)
        return event, True
    except IntegrityError:
        existing = db.scalar(
            select(NotificationEvent).where(NotificationEvent.idempotency_key == idempotency_key)
        )
        if existing is not None:
            return existing, False
        raise
    except SQLAlchemyError:
        db.rollback()
        raise


def _build_missing_digest(
    missing_fields: list[str],
    missing_docs: list[str],
    unknown_docs: list[str],
    scheme_version: int,
    rule_version: str | None,
) -> str:
    raw = json.dumps(
        {
            "fields": sorted(missing_fields),
            "missing_docs": sorted(missing_docs),
            "unknown_docs": sorted(unknown_docs),
            "sv": scheme_version,
            "rv": rule_version or "",
        },
        sort_keys=True,
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _evaluate_single_scheme(
    db: Session,
    farmer: Farmer,
    scheme: Scheme,
    persist: bool,
) -> tuple[dict[str, Any], list[NotificationEvent]]:
    scheme_version = _get_latest_approved_scheme_version(db, scheme.id)
    readiness = calculate_scheme_document_readiness(db, farmer.id, scheme.id)
    missing_docs = [item["document_type"] for item in readiness.get("missing_documents", [])]
    unknown_docs = [item["document_type"] for item in readiness.get("unknown_documents", [])]

    rule_set = _resolve_active_rule_set(db, scheme)
    created_notifications: list[NotificationEvent] = []
    is_newly_matched = False

    if rule_set is None:
        result_item = {
            "scheme_id": scheme.id,
            "scheme_code": scheme.scheme_code,
            "scheme_name": scheme.name,
            "government_level": _get_government_level(scheme),
            "state": scheme.state,
            "department": scheme.department,
            "category": scheme.category,
            "operational_status": scheme.operational_status,
            "eligibility_outcome": "unassessed",
            "match_category": "rules_pending_approval",
            "is_preliminary_only": True,
            "official_approval_disclaimer": PRELIMINARY_DISCLAIMER,
            "explanation": (
                "Scheme is verified and active, but structured eligibility rules are not yet "
                "approved and activated by an administrator."
            ),
            "matched_criteria": [],
            "unmet_criteria": [],
            "unknown_criteria": [],
            "missing_farmer_information": [],
            "document_readiness": readiness,
            "benefits": scheme.benefits,
            "max_benefit_inr": scheme.max_benefit_inr,
            "application_url": scheme.application_url,
            "official_source_url": scheme.official_source_url,
            "scheme_version": scheme_version,
            "rule_version": None,
            "assessed_at": None,
            "is_newly_matched": False,
        }
        return result_item, created_notifications

    prev_assessment = db.scalar(
        select(EligibilityAssessment)
        .where(
            EligibilityAssessment.farmer_id == farmer.id,
            EligibilityAssessment.scheme_id == scheme.id,
            EligibilityAssessment.is_current.is_(True),
        )
        .order_by(EligibilityAssessment.assessed_at.desc(), EligibilityAssessment.id.desc())
        .limit(1)
    )
    prev_outcome = prev_assessment.assessment_status if prev_assessment is not None else None

    if persist:
        assessment = assess_and_persist_eligibility(
            db=db,
            farmer_id=farmer.id,
            scheme_id=scheme.id,
            rule_version=rule_set.rule_version,
            rule_set=rule_set,
        )
        outcome_val = assessment.assessment_status
        matched = assessment.matched_criteria
        unmet = assessment.unmet_criteria
        unknown = assessment.unknown_criteria
        explanation = assessment.explanation
        assessed_at = assessment.assessed_at
    else:
        from app.services.eligibility_engine import evaluate_eligibility

        eval_res = evaluate_eligibility(farmer, rule_set)
        outcome_val = eval_res.outcome.value
        matched = eval_res.matched_criteria
        unmet = eval_res.unmet_criteria
        unknown = eval_res.unknown_criteria
        explanation = eval_res.explanation
        assessed_at = eval_res.assessed_at

    missing_info = [
        {
            "field": item["field"],
            "label": item["label"],
            "mandatory": item.get("mandatory", True),
        }
        for item in unknown
    ]
    missing_field_names = [item["field"] for item in missing_info]

    if persist:
        if outcome_val == AssessmentOutcome.LIKELY_ELIGIBLE.value and prev_outcome != outcome_val:
            ev, created = _create_notification_event_idempotent(
                db=db,
                farmer_id=farmer.id,
                scheme_id=scheme.id,
                event_type="newly_matched_likely_eligible",
                idempotency_key=(
                    f"farmer:{farmer.id}:scheme:{scheme.id}:ver:{scheme_version}"
                    f":rule:{rule_set.rule_version}:likely_eligible"
                ),
                scheme_version=scheme_version,
                rule_version=rule_set.rule_version,
                previous_outcome=prev_outcome,
                new_outcome=outcome_val,
                payload={
                    "scheme_code": scheme.scheme_code,
                    "scheme_name": scheme.name,
                    "message": f"You are preliminarily likely eligible for {scheme.name}.",
                },
            )
            if created:
                created_notifications.append(ev)
                is_newly_matched = True

        if prev_outcome is not None and prev_outcome != outcome_val:
            ev, created = _create_notification_event_idempotent(
                db=db,
                farmer_id=farmer.id,
                scheme_id=scheme.id,
                event_type="eligibility_outcome_changed",
                idempotency_key=(
                    f"farmer:{farmer.id}:scheme:{scheme.id}:change:{prev_outcome}->{outcome_val}"
                    f":ver:{scheme_version}:rule:{rule_set.rule_version}"
                ),
                scheme_version=scheme_version,
                rule_version=rule_set.rule_version,
                previous_outcome=prev_outcome,
                new_outcome=outcome_val,
                payload={
                    "scheme_code": scheme.scheme_code,
                    "scheme_name": scheme.name,
                    "previous_outcome": prev_outcome,
                    "new_outcome": outcome_val,
                },
            )
            if created:
                created_notifications.append(ev)

        if missing_field_names or missing_docs or unknown_docs:
            digest = _build_missing_digest(
                missing_field_names, missing_docs, unknown_docs, scheme_version, rule_set.rule_version
            )
            ev, created = _create_notification_event_idempotent(
                db=db,
                farmer_id=farmer.id,
                scheme_id=scheme.id,
                event_type="missing_profile_or_document",
                idempotency_key=f"farmer:{farmer.id}:scheme:{scheme.id}:missing:{digest}",
                scheme_version=scheme_version,
                rule_version=rule_set.rule_version,
                previous_outcome=prev_outcome,
                new_outcome=outcome_val,
                payload={
                    "scheme_code": scheme.scheme_code,
                    "scheme_name": scheme.name,
                    "missing_fields": missing_field_names,
                    "missing_documents": missing_docs,
                    "unknown_documents": unknown_docs,
                },
            )
            if created:
                created_notifications.append(ev)

    match_category = _map_match_category(AssessmentOutcome(outcome_val))
    result_item = {
        "scheme_id": scheme.id,
        "scheme_code": scheme.scheme_code,
        "scheme_name": scheme.name,
        "government_level": _get_government_level(scheme),
        "state": scheme.state,
        "department": scheme.department,
        "category": scheme.category,
        "operational_status": scheme.operational_status,
        "eligibility_outcome": outcome_val,
        "match_category": match_category,
        "is_preliminary_only": True,
        "official_approval_disclaimer": PRELIMINARY_DISCLAIMER,
        "explanation": explanation,
        "matched_criteria": matched,
        "unmet_criteria": unmet,
        "unknown_criteria": unknown,
        "missing_farmer_information": missing_info,
        "document_readiness": readiness,
        "benefits": scheme.benefits,
        "max_benefit_inr": scheme.max_benefit_inr,
        "application_url": scheme.application_url,
        "official_source_url": scheme.official_source_url,
        "scheme_version": scheme_version,
        "rule_version": rule_set.rule_version,
        "assessed_at": assessed_at,
        "is_newly_matched": is_newly_matched,
    }
    return result_item, created_notifications


def _get_kdca_crop_context(db: Session, farmer_id: int) -> dict[str, Any]:
    rows = list(
        db.scalars(
            select(FarmerCropRecord)
            .where(FarmerCropRecord.farmer_id == farmer_id)
            .order_by(FarmerCropRecord.crop_year.desc(), FarmerCropRecord.id.asc())
        ).all()
    )
    if not rows:
        return {
            "record_count": 0,
            "crops": [],
            "seasons": [],
            "crop_years": [],
            "irrigation_types": [],
            "cultivation_statuses": [],
            "total_cultivated_area_acres": None,
            "records": [],
        }

    crops = list(dict.fromkeys(r.crop_name for r in rows if r.crop_name))
    seasons = list(dict.fromkeys(r.season for r in rows if r.season))
    crop_years = list(dict.fromkeys(r.crop_year for r in rows if r.crop_year))
    irrigation_types = list(dict.fromkeys(r.irrigation_type for r in rows if r.irrigation_type))
    cultivation_statuses = list(
        dict.fromkeys(r.cultivation_status for r in rows if r.cultivation_status)
    )
    areas = [r.cultivated_area_acres for r in rows if r.cultivated_area_acres is not None]
    total_area = round(sum(areas), 4) if areas else None

    return {
        "record_count": len(rows),
        "crops": crops,
        "seasons": seasons,
        "crop_years": crop_years,
        "irrigation_types": irrigation_types,
        "cultivation_statuses": cultivation_statuses,
        "total_cultivated_area_acres": total_area,
        "records": [
            {
                "kdca_record_id": r.kdca_record_id,
                "crop_year": r.crop_year,
                "season": r.season,
                "crop_name": r.crop_name,
                "cultivated_area_acres": r.cultivated_area_acres,
                "irrigation_type": r.irrigation_type,
                "cultivation_status": r.cultivation_status,
            }
            for r in rows
        ],
    }


def _has_unresolved_import_conflict(db: Session, farmer_id: int) -> bool:
    conflicts = list(
        db.scalars(
            select(DatasetImportRecord).where(
                DatasetImportRecord.farmer_id == farmer_id,
                DatasetImportRecord.outcome == "conflict",
            )
        ).all()
    )
    for rec in conflicts:
        status_val = (rec.conflict_details or {}).get("resolution_status")
        if status_val in {None, "pending_review"}:
            return True
    return False


def run_farmer_matching(
    db: Session,
    farmer_id: int,
    persist: bool = True,
    now: datetime | None = None,
) -> dict[str, Any]:
    farmer = db.get(Farmer, farmer_id)
    if farmer is None:
        raise LookupError(f"Farmer with id={farmer_id} not found.")

    kdca_context = _get_kdca_crop_context(db, farmer.id)
    schemes = list(db.scalars(select(Scheme).order_by(Scheme.name.asc())).all())
    applicable = [s for s in schemes if is_scheme_applicable_for_matching(s, farmer, now=now)]

    results: list[dict[str, Any]] = []
    notifications_created: list[NotificationEvent] = []
    for scheme in applicable:
        item, events = _evaluate_single_scheme(db, farmer, scheme, persist=persist)
        item["kdca_crop_context"] = kdca_context
        results.append(item)
        notifications_created.extend(events)

    return {
        "farmer_id": farmer.id,
        "farmer_code": farmer.farmer_code,
        "state": farmer.state,
        "district": farmer.district,
        "kdca_crop_context": kdca_context,
        "total_matched_schemes": len(results),
        "notifications_created_count": len(notifications_created),
        "results": results,
    }


def get_scheme_match_detail(
    db: Session,
    farmer_id: int,
    scheme_id: int,
    now: datetime | None = None,
) -> dict[str, Any]:
    farmer = db.get(Farmer, farmer_id)
    if farmer is None:
        raise LookupError(f"Farmer with id={farmer_id} not found.")
    scheme = db.get(Scheme, scheme_id)
    if scheme is None:
        raise LookupError(f"Scheme with id={scheme_id} not found.")
    if not is_scheme_applicable_for_matching(scheme, farmer, now=now):
        raise ValueError("Scheme is not verified, active, or applicable to this farmer's location.")

    item, _ = _evaluate_single_scheme(db, farmer, scheme, persist=False)
    item["kdca_crop_context"] = _get_kdca_crop_context(db, farmer.id)
    return item


def _has_valid_fruits_import_lineage(
    db: Session,
    farmer_id: int,
    import_run_id: int | None = None,
) -> bool:
    stmt = select(DatasetImportRecord.id).where(
        DatasetImportRecord.dataset_type == "fruits",
        DatasetImportRecord.farmer_id == farmer_id,
        DatasetImportRecord.outcome.in_(["inserted", "updated"]),
    )
    if import_run_id is not None:
        stmt = stmt.where(DatasetImportRecord.import_run_id == import_run_id)
    return db.scalar(stmt.limit(1)) is not None


def _get_imported_farmer_query(
    db: Session,
    district: str | None = None,
    import_run_id: int | None = None,
    fruits_registration_status: str | None = None,
):
    lineage_stmt = select(DatasetImportRecord.farmer_id).where(
        DatasetImportRecord.dataset_type == "fruits",
        DatasetImportRecord.farmer_id.is_not(None),
        DatasetImportRecord.outcome.in_(["inserted", "updated"]),
    )
    if import_run_id is not None:
        lineage_stmt = lineage_stmt.where(DatasetImportRecord.import_run_id == import_run_id)
    linked_farmer_ids = list(dict.fromkeys(db.scalars(lineage_stmt).all()))
    if not linked_farmer_ids:
        return None

    stmt = (
        select(Farmer)
        .where(
            Farmer.id.in_(linked_farmer_ids),
            Farmer.fruits_id_number.is_not(None),
            Farmer.fruits_id_number != "",
        )
        .order_by(Farmer.id.asc())
    )
    if district:
        stmt = stmt.where(Farmer.district == district.strip())
    if fruits_registration_status:
        reg = fruits_registration_status.strip().lower()
        if reg == "active":
            stmt = stmt.where(Farmer.fruits_id_registered.is_(True))
        elif reg == "inactive":
            stmt = stmt.where(Farmer.fruits_id_registered.is_(False))
        elif reg == "unknown":
            stmt = stmt.where(Farmer.fruits_id_registered.is_(None))
        else:
            raise ValueError(
                f"Unsupported fruits_registration_status: {fruits_registration_status!r}"
            )
    return stmt


def list_imported_farmers(
    db: Session,
    district: str | None = None,
    import_run_id: int | None = None,
    fruits_registration_status: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    stmt = _get_imported_farmer_query(
        db=db,
        district=district,
        import_run_id=import_run_id,
        fruits_registration_status=fruits_registration_status,
    )
    if stmt is None:
        return {"total": 0, "limit": limit, "offset": offset, "farmers": []}

    candidates = list(db.scalars(stmt).all())
    eligible = [f for f in candidates if not _has_unresolved_import_conflict(db, f.id)]
    page = eligible[offset : offset + limit]
    return {
        "total": len(eligible),
        "limit": limit,
        "offset": offset,
        "farmers": [
            {
                "farmer_id": f.id,
                "farmer_code": f.farmer_code,
                "fruits_id_number": f.fruits_id_number,
                "state": f.state,
                "district": f.district,
                "fruits_id_registered": f.fruits_id_registered,
                "is_synthetic": f.is_synthetic,
                "last_dataset_sync_at": f.last_dataset_sync_at,
            }
            for f in page
        ],
    }


def match_imported_farmer(
    db: Session,
    farmer_id: int,
    persist: bool = True,
    now: datetime | None = None,
) -> dict[str, Any]:
    farmer = db.get(Farmer, farmer_id)
    if farmer is None:
        raise LookupError(f"Farmer with id={farmer_id} not found.")
    if not farmer.fruits_id_number or not farmer.fruits_id_number.strip():
        raise ValueError(f"Farmer id={farmer_id} does not have a valid FRUITS identifier.")
    if not _has_valid_fruits_import_lineage(db, farmer.id):
        raise ValueError(
            f"Farmer id={farmer_id} does not have a valid FRUITS dataset import lineage."
        )
    if _has_unresolved_import_conflict(db, farmer.id):
        raise ValueError(
            f"Farmer id={farmer_id} has unresolved dataset import conflicts and cannot be matched until resolved."
        )
    res = run_farmer_matching(db, farmer.id, persist=persist, now=now)
    res["fruits_id_number"] = farmer.fruits_id_number
    res["is_synthetic"] = farmer.is_synthetic
    return res


def run_batch_matching_for_imported_farmers(
    db: Session,
    district: str | None = None,
    import_run_id: int | None = None,
    fruits_registration_status: str | None = None,
    limit: int = 50,
    offset: int = 0,
    persist: bool = True,
    now: datetime | None = None,
) -> dict[str, Any]:
    from app.services.admin_agent_service import redact_sensitive_text

    stmt = _get_imported_farmer_query(
        db=db,
        district=district,
        import_run_id=import_run_id,
        fruits_registration_status=fruits_registration_status,
    )
    empty_outcomes = {
        "likely_eligible": 0,
        "insufficient_information": 0,
        "manual_verification": 0,
        "not_eligible": 0,
        "unassessed": 0,
    }
    if stmt is None:
        return {
            "total_candidates": 0,
            "total_eligible_farmers": 0,
            "processed_count": 0,
            "skipped_count": 0,
            "failed_count": 0,
            "offset": offset,
            "limit": limit,
            "notifications_created_count": 0,
            "outcome_totals": empty_outcomes,
            "errors": [],
            "farmer_results": [],
        }

    candidates = list(db.scalars(stmt).all())
    eligible_farmers: list[Farmer] = []
    skipped_conflicts = 0
    for f in candidates:
        if _has_unresolved_import_conflict(db, f.id):
            skipped_conflicts += 1
        else:
            eligible_farmers.append(f)

    total_eligible = len(eligible_farmers)
    batch = eligible_farmers[offset : offset + limit]

    outcome_totals = dict(empty_outcomes)
    total_notifications = 0
    processed_count = 0
    failed_count = 0
    errors: list[dict[str, Any]] = []
    farmer_results: list[dict[str, Any]] = []

    for farmer in batch:
        try:
            res = run_farmer_matching(db, farmer.id, persist=persist, now=now)
            processed_count += 1
            total_notifications += res["notifications_created_count"]
            for item in res["results"]:
                out = item["eligibility_outcome"]
                if out in outcome_totals:
                    outcome_totals[out] += 1
            farmer_results.append(
                {
                    "farmer_id": farmer.id,
                    "farmer_code": farmer.farmer_code,
                    "fruits_id_number": farmer.fruits_id_number,
                    "district": farmer.district,
                    "state": farmer.state,
                    "is_synthetic": farmer.is_synthetic,
                    "kdca_crop_context": res["kdca_crop_context"],
                    "total_matched_schemes": res["total_matched_schemes"],
                    "notifications_created_count": res["notifications_created_count"],
                    "results": res["results"],
                }
            )
        except Exception as exc:
            failed_count += 1
            errors.append(
                {
                    "farmer_id": farmer.id,
                    "error": redact_sensitive_text(str(exc)),
                }
            )

    return {
        "total_candidates": len(candidates),
        "total_eligible_farmers": total_eligible,
        "processed_count": processed_count,
        "skipped_count": skipped_conflicts,
        "failed_count": failed_count,
        "offset": offset,
        "limit": limit,
        "notifications_created_count": total_notifications,
        "outcome_totals": outcome_totals,
        "errors": errors,
        "farmer_results": farmer_results,
    }


def list_farmer_notification_events(
    db: Session,
    farmer_id: int,
) -> list[NotificationEvent]:
    farmer = db.get(Farmer, farmer_id)
    if farmer is None:
        raise LookupError(f"Farmer with id={farmer_id} not found.")
    stmt = (
        select(NotificationEvent)
        .where(NotificationEvent.farmer_id == farmer_id)
        .order_by(NotificationEvent.created_at.desc(), NotificationEvent.id.desc())
    )
    return list(db.scalars(stmt).all())
