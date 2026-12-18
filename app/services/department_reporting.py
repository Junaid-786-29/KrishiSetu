from datetime import date, datetime, time, timezone
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.models import Application, EligibilityAssessment, Farmer, FarmerDocument, Scheme


def _date_bounds(
    start_date: date | None,
    end_date: date | None,
) -> tuple[datetime | None, datetime | None]:
    if start_date and end_date and start_date > end_date:
        raise ValueError("start_date cannot be after end_date.")
    start_dt = (
        datetime.combine(start_date, time.min, tzinfo=timezone.utc) if start_date else None
    )
    end_dt = datetime.combine(end_date, time.max, tzinfo=timezone.utc) if end_date else None
    return start_dt, end_dt


def get_scheme_monitoring_stats(
    db: Session,
    start_date: date | None = None,
    end_date: date | None = None,
    district: str | None = None,
) -> list[dict[str, Any]]:
    start_dt, end_dt = _date_bounds(start_date, end_date)

    elig_stmt = select(
        EligibilityAssessment.scheme_id.label("scheme_id"),
        func.count(EligibilityAssessment.id).label("assessments_count"),
    )
    if district:
        elig_stmt = elig_stmt.join(Farmer, Farmer.id == EligibilityAssessment.farmer_id).where(
            Farmer.district == district
        )
    if start_dt:
        elig_stmt = elig_stmt.where(EligibilityAssessment.assessed_at >= start_dt)
    if end_dt:
        elig_stmt = elig_stmt.where(EligibilityAssessment.assessed_at <= end_dt)
    elig_subq = elig_stmt.group_by(EligibilityAssessment.scheme_id).subquery()

    app_stmt = select(
        Application.scheme_id.label("scheme_id"),
        func.count(Application.id).label("applications_count"),
    )
    if district:
        app_stmt = app_stmt.join(Farmer, Farmer.id == Application.farmer_id).where(
            Farmer.district == district
        )
    if start_dt:
        app_stmt = app_stmt.where(Application.created_at >= start_dt)
    if end_dt:
        app_stmt = app_stmt.where(Application.created_at <= end_dt)
    app_subq = app_stmt.group_by(Application.scheme_id).subquery()

    stmt = (
        select(
            Scheme.id,
            Scheme.scheme_code,
            Scheme.name,
            Scheme.category,
            Scheme.operational_status,
            Scheme.is_synthetic,
            Scheme.official_source_url,
            Scheme.last_verified_at,
            func.coalesce(elig_subq.c.assessments_count, 0),
            func.coalesce(app_subq.c.applications_count, 0),
        )
        .outerjoin(elig_subq, Scheme.id == elig_subq.c.scheme_id)
        .outerjoin(app_subq, Scheme.id == app_subq.c.scheme_id)
        .order_by(Scheme.is_synthetic.asc(), Scheme.name.asc())
    )

    rows = db.execute(stmt).all()
    return [
        {
            "scheme_id": row[0],
            "scheme_code": row[1],
            "scheme_name": row[2],
            "category": row[3],
            "operational_status": row[4],
            "is_synthetic": row[5],
            "data_label": "Demonstration Data" if row[5] else "Official Scheme Record",
            "verification_status": (
                "illustrative_demo"
                if row[5]
                else ("verified_source" if row[6] else "unverified")
            ),
            "last_verified_at": row[7],
            "eligibility_assessments_count": row[8],
            "applications_count": row[9],
        }
        for row in rows
    ]


def get_district_farmer_stats(
    db: Session,
    district: str | None = None,
) -> list[dict[str, Any]]:
    stmt = select(
        Farmer.district,
        func.count(Farmer.id),
        func.sum(case((Farmer.is_synthetic.is_(True), 1), else_=0)),
        func.sum(case((Farmer.is_synthetic.is_(False), 1), else_=0)),
    )
    if district:
        stmt = stmt.where(Farmer.district == district)
    stmt = stmt.group_by(Farmer.district).order_by(func.count(Farmer.id).desc(), Farmer.district.asc())
    return [
        {
            "district": row[0],
            "farmer_count": row[1],
            "synthetic_count": int(row[2] or 0),
            "registered_count": int(row[3] or 0),
        }
        for row in db.execute(stmt).all()
    ]


def get_eligibility_outcome_stats(
    db: Session,
    start_date: date | None = None,
    end_date: date | None = None,
    district: str | None = None,
) -> dict[str, int]:
    start_dt, end_dt = _date_bounds(start_date, end_date)
    stmt = select(EligibilityAssessment.assessment_status, func.count(EligibilityAssessment.id))
    if district:
        stmt = stmt.join(Farmer, Farmer.id == EligibilityAssessment.farmer_id).where(
            Farmer.district == district
        )
    if start_dt:
        stmt = stmt.where(EligibilityAssessment.assessed_at >= start_dt)
    if end_dt:
        stmt = stmt.where(EligibilityAssessment.assessed_at <= end_dt)
    stmt = stmt.group_by(EligibilityAssessment.assessment_status)
    return {status_val: count for status_val, count in db.execute(stmt).all()}


def get_document_readiness_stats(
    db: Session,
    start_date: date | None = None,
    end_date: date | None = None,
    district: str | None = None,
) -> dict[str, int]:
    start_dt, end_dt = _date_bounds(start_date, end_date)
    stmt = select(FarmerDocument.document_status, func.count(FarmerDocument.id))
    if district:
        stmt = stmt.join(Farmer, Farmer.id == FarmerDocument.farmer_id).where(
            Farmer.district == district
        )
    if start_dt:
        stmt = stmt.where(FarmerDocument.updated_at >= start_dt)
    if end_dt:
        stmt = stmt.where(FarmerDocument.updated_at <= end_dt)
    stmt = stmt.group_by(FarmerDocument.document_status)
    return {status_val: count for status_val, count in db.execute(stmt).all()}


def get_scheme_category_stats(db: Session) -> list[dict[str, Any]]:
    rows = db.execute(
        select(Scheme.category, func.count(Scheme.id))
        .group_by(Scheme.category)
        .order_by(func.count(Scheme.id).desc(), Scheme.category.asc())
    ).all()
    return [{"category": row[0], "scheme_count": row[1]} for row in rows]


def get_application_status_stats(
    db: Session,
    start_date: date | None = None,
    end_date: date | None = None,
    district: str | None = None,
) -> dict[str, Any]:
    start_dt, end_dt = _date_bounds(start_date, end_date)
    stmt = select(Application.status, func.count(Application.id))
    if district:
        stmt = stmt.join(Farmer, Farmer.id == Application.farmer_id).where(
            Farmer.district == district
        )
    if start_dt:
        stmt = stmt.where(Application.created_at >= start_dt)
    if end_dt:
        stmt = stmt.where(Application.created_at <= end_dt)
    stmt = stmt.group_by(Application.status)
    return {
        "status_source": "self_reported",
        "is_government_verified": False,
        "counts_by_status": {status_val: count for status_val, count in db.execute(stmt).all()},
    }
