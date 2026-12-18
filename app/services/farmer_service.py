from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.models import Application, EligibilityAssessment, Farmer

ACTIVE_APPLICATION_STATUSES = frozenset({"submitted", "under_review", "approved", "disbursed"})


def _generate_farmer_code(state: str) -> str:
    prefix = (state[:2] if state else "IN").upper()
    return f"{prefix}-ONB-{uuid4().hex[:8].upper()}"


def create_farmer(db: Session, data: dict[str, Any]) -> Farmer:
    payload = dict(data)
    code = payload.get("farmer_code") or _generate_farmer_code(payload.get("state", "Karnataka"))
    existing = db.scalar(select(Farmer).where(Farmer.farmer_code == code))
    if existing is not None:
        raise ValueError(f"Farmer with farmer_code={code!r} already exists.")

    payload["farmer_code"] = code
    payload["verification_source"] = "self_reported"
    payload.setdefault("is_synthetic", False)
    payload.setdefault("secondary_crops", [])

    try:
        farmer = Farmer(**payload)
        db.add(farmer)
        db.commit()
        db.refresh(farmer)
        return farmer
    except SQLAlchemyError:
        db.rollback()
        raise


def list_farmers(
    db: Session,
    state: str | None = None,
    district: str | None = None,
    include_synthetic: bool = True,
    limit: int = 50,
    offset: int = 0,
) -> list[Farmer]:
    stmt = select(Farmer).order_by(Farmer.id.asc()).limit(limit).offset(offset)
    if state:
        stmt = stmt.where(Farmer.state == state)
    if district:
        stmt = stmt.where(Farmer.district == district)
    if not include_synthetic:
        stmt = stmt.where(Farmer.is_synthetic.is_(False))
    return list(db.scalars(stmt).all())


def get_farmer_by_id(db: Session, farmer_id: int) -> Farmer:
    farmer = db.get(Farmer, farmer_id)
    if farmer is None:
        raise LookupError(f"Farmer with id={farmer_id} not found.")
    return farmer


def update_farmer(db: Session, farmer_id: int, updates: dict[str, Any]) -> Farmer:
    farmer = get_farmer_by_id(db, farmer_id)
    if not updates:
        return farmer

    try:
        for key, value in updates.items():
            if key in {"id", "farmer_code", "verification_source", "is_synthetic", "created_at"}:
                continue
            setattr(farmer, key, value)

        farmer.verification_source = "self_reported"
        farmer.updated_at = datetime.now(timezone.utc)

        # Mark prior stored assessments stale so they are not silently treated as current.
        db.execute(
            update(EligibilityAssessment)
            .where(EligibilityAssessment.farmer_id == farmer.id)
            .values(is_current=False)
        )

        db.commit()
        db.refresh(farmer)
        return farmer
    except SQLAlchemyError:
        db.rollback()
        raise


def delete_farmer(db: Session, farmer_id: int) -> None:
    farmer = get_farmer_by_id(db, farmer_id)
    active_app = db.scalar(
        select(Application.id).where(
            Application.farmer_id == farmer.id,
            Application.status.in_(ACTIVE_APPLICATION_STATUSES),
        )
    )
    if active_app is not None:
        raise PermissionError(
            "Cannot delete farmer profile with submitted, under_review, approved, or disbursed applications."
        )

    try:
        db.delete(farmer)
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise
