from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.database import SessionLocal, init_db
from app.models import Application, EligibilityAssessment, Farmer, Scheme
from data.synthetic_demo_data import (
    SYNTHETIC_APPLICATIONS,
    SYNTHETIC_ELIGIBILITY_ASSESSMENTS,
    SYNTHETIC_FARMERS,
    SYNTHETIC_SCHEMES,
)
from data.verified_schemes import VERIFIED_SCHEMES


def _seed_farmers(db: Session) -> tuple[dict[str, Farmer], int]:
    existing = {
        farmer.farmer_code: farmer
        for farmer in db.scalars(select(Farmer)).all()
    }
    inserted = 0
    for item in SYNTHETIC_FARMERS:
        code = item["farmer_code"]
        if code in existing:
            continue
        farmer = Farmer(**item)
        db.add(farmer)
        existing[code] = farmer
        inserted += 1
    db.flush()
    return existing, inserted


def _seed_schemes(db: Session) -> tuple[dict[str, Scheme], int]:
    existing = {
        scheme.scheme_code: scheme
        for scheme in db.scalars(select(Scheme)).all()
    }
    inserted = 0
    for item in [*SYNTHETIC_SCHEMES, *VERIFIED_SCHEMES]:
        code = item["scheme_code"]
        if code in existing:
            continue
        payload = {
            "category": "Demo / Illustrative" if item.get("is_synthetic", True) else "General",
            "operational_status": "unconfirmed",
            "state": "Karnataka" if item.get("is_synthetic", True) else "All India",
            **item,
        }
        scheme = Scheme(**payload)
        db.add(scheme)
        existing[code] = scheme
        inserted += 1
    db.flush()
    return existing, inserted


def _resolve_farmer_and_scheme(
    item: dict,
    farmers_by_code: dict[str, Farmer],
    schemes_by_code: dict[str, Scheme],
) -> tuple[Farmer, Scheme]:
    farmer_code = item["farmer_code"]
    scheme_code = item["scheme_code"]
    farmer = farmers_by_code.get(farmer_code)
    if farmer is None:
        raise ValueError(f"Unknown farmer_code in seed data: {farmer_code}")
    scheme = schemes_by_code.get(scheme_code)
    if scheme is None:
        raise ValueError(f"Unknown scheme_code in seed data: {scheme_code}")
    return farmer, scheme


def _seed_eligibility_assessments(
    db: Session,
    farmers_by_code: dict[str, Farmer],
    schemes_by_code: dict[str, Scheme],
) -> int:
    existing_keys = {
        (row.farmer_id, row.scheme_id, row.rule_version)
        for row in db.scalars(select(EligibilityAssessment)).all()
    }
    inserted = 0
    for item in SYNTHETIC_ELIGIBILITY_ASSESSMENTS:
        farmer, scheme = _resolve_farmer_and_scheme(item, farmers_by_code, schemes_by_code)
        rule_version = item.get("rule_version", "demo-v1")
        key = (farmer.id, scheme.id, rule_version)
        if key in existing_keys:
            continue
        assessment = EligibilityAssessment(
            farmer_id=farmer.id,
            scheme_id=scheme.id,
            rule_version=rule_version,
            is_eligible=item["is_eligible"],
            match_score=item["match_score"],
            assessment_status=item["assessment_status"],
            explanation=item["remarks"],
            remarks=item["remarks"],
        )
        db.add(assessment)
        existing_keys.add(key)
        inserted += 1
    db.flush()
    return inserted


def _seed_applications(
    db: Session,
    farmers_by_code: dict[str, Farmer],
    schemes_by_code: dict[str, Scheme],
) -> int:
    existing_numbers = set(db.scalars(select(Application.application_number)).all())
    inserted = 0
    for item in SYNTHETIC_APPLICATIONS:
        app_number = item["application_number"]
        if app_number in existing_numbers:
            continue
        farmer, scheme = _resolve_farmer_and_scheme(item, farmers_by_code, schemes_by_code)
        application = Application(
            application_number=app_number,
            farmer_id=farmer.id,
            scheme_id=scheme.id,
            status=item["status"],
            requested_amount_inr=item["requested_amount_inr"],
            remarks=item["remarks"],
            submitted_at=item["submitted_at"],
        )
        db.add(application)
        existing_numbers.add(app_number)
        inserted += 1
    db.flush()
    return inserted


def seed_database(session: Session | None = None) -> dict[str, int]:
    init_db()
    owns_session = session is None
    db = session if session is not None else SessionLocal()

    try:
        farmers_by_code, farmers_inserted = _seed_farmers(db)
        schemes_by_code, schemes_inserted = _seed_schemes(db)
        assessments_inserted = _seed_eligibility_assessments(
            db, farmers_by_code, schemes_by_code
        )
        applications_inserted = _seed_applications(
            db, farmers_by_code, schemes_by_code
        )
        db.commit()
    except (SQLAlchemyError, ValueError):
        db.rollback()
        raise
    finally:
        if owns_session:
            db.close()

    return {
        "farmers_inserted": farmers_inserted,
        "schemes_inserted": schemes_inserted,
        "eligibility_assessments_inserted": assessments_inserted,
        "applications_inserted": applications_inserted,
    }


def main() -> None:
    counts = seed_database()
    print(
        "KrishiSetu demo seeding complete: "
        f"farmers={counts['farmers_inserted']}, "
        f"schemes={counts['schemes_inserted']}, "
        f"eligibility_assessments={counts['eligibility_assessments_inserted']}, "
        f"applications={counts['applications_inserted']}"
    )


if __name__ == "__main__":
    main()
