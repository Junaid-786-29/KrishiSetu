from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, selectinload

from app.models import Application, ApplicationHistory
from app.services.farmer_service import get_farmer_by_id
from app.services.scheme_discovery import get_scheme_by_id

APPLICATION_STATUSES = frozenset(
    {"draft", "preparing", "submitted", "under_review", "approved", "rejected", "disbursed"}
)


def _generate_tracking_number() -> str:
    return f"KS-TRK-{uuid4().hex[:8].upper()}"


def create_application(db: Session, data: dict[str, Any]) -> Application:
    farmer = get_farmer_by_id(db, data["farmer_id"])
    scheme = get_scheme_by_id(db, data["scheme_id"])

    app_status = data.get("status") or "preparing"
    if app_status not in APPLICATION_STATUSES:
        raise ValueError(f"Unsupported application status: {app_status!r}")

    existing = db.scalar(
        select(Application).where(
            Application.farmer_id == farmer.id,
            Application.scheme_id == scheme.id,
        )
    )
    if existing is not None:
        raise ValueError(
            f"An application tracking record already exists for farmer_id={farmer.id} and scheme_id={scheme.id}."
        )

    now = datetime.now(timezone.utc)
    farmer_notes = data.get("farmer_notes") or ""
    portal_url = data.get("official_portal_url") or scheme.application_url or scheme.official_source_url
    submitted_at = now if app_status == "submitted" else None

    try:
        application = Application(
            application_number=_generate_tracking_number(),
            reference_number=data.get("reference_number"),
            farmer_id=farmer.id,
            scheme_id=scheme.id,
            status=app_status,
            requested_amount_inr=data.get("requested_amount_inr") or 0,
            remarks=farmer_notes,
            farmer_notes=farmer_notes,
            official_portal_url=portal_url,
            status_source="self_reported",
            application_date=data.get("application_date"),
            submitted_at=submitted_at,
            created_at=now,
            updated_at=now,
        )
        application.history.append(
            ApplicationHistory(
                previous_status=None,
                new_status=app_status,
                event_date=now,
                note=farmer_notes or "Tracking record created.",
                status_source="self_reported",
            )
        )
        db.add(application)
        db.commit()
        return get_application_by_id(db, application.id)
    except SQLAlchemyError:
        db.rollback()
        raise


def list_farmer_applications(db: Session, farmer_id: int) -> list[Application]:
    get_farmer_by_id(db, farmer_id)
    stmt = (
        select(Application)
        .options(selectinload(Application.scheme), selectinload(Application.history))
        .where(Application.farmer_id == farmer_id)
        .order_by(Application.updated_at.desc(), Application.id.desc())
    )
    return list(db.scalars(stmt).all())


def get_application_by_id(db: Session, application_id: int) -> Application:
    stmt = (
        select(Application)
        .options(selectinload(Application.scheme), selectinload(Application.history))
        .where(Application.id == application_id)
    )
    application = db.scalar(stmt)
    if application is None:
        raise LookupError(f"Application with id={application_id} not found.")
    return application


def update_application(
    db: Session,
    application_id: int,
    updates: dict[str, Any],
) -> Application:
    application = get_application_by_id(db, application_id)
    allowed_fields = {"reference_number", "application_date", "farmer_notes", "official_portal_url"}

    try:
        for key, value in updates.items():
            if key not in allowed_fields:
                continue
            setattr(application, key, value)
        if "farmer_notes" in updates and updates["farmer_notes"] is not None:
            application.remarks = updates["farmer_notes"]
        application.status_source = "self_reported"
        application.updated_at = datetime.now(timezone.utc)
        db.commit()
        return get_application_by_id(db, application.id)
    except SQLAlchemyError:
        db.rollback()
        raise


def update_application_status(
    db: Session,
    application_id: int,
    new_status: str,
    note: str = "",
) -> Application:
    if new_status not in APPLICATION_STATUSES:
        raise ValueError(f"Unsupported application status: {new_status!r}")

    application = get_application_by_id(db, application_id)
    previous_status = application.status
    now = datetime.now(timezone.utc)

    try:
        application.status = new_status
        application.status_source = "self_reported"
        application.updated_at = now
        if new_status == "submitted" and application.submitted_at is None:
            application.submitted_at = now

        application.history.append(
            ApplicationHistory(
                previous_status=previous_status,
                new_status=new_status,
                event_date=now,
                note=note or "",
                status_source="self_reported",
            )
        )
        db.commit()
        return get_application_by_id(db, application.id)
    except SQLAlchemyError:
        db.rollback()
        raise
