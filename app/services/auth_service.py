from datetime import date, datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.models import Application, EligibilityAssessment, Farmer, FarmerDocument, Scheme, User
from app.services.department_reporting import _date_bounds
from app.services.farmer_service import _generate_farmer_code
from app.services.security import hash_password, verify_password

USER_ROLES = frozenset({"farmer", "department_officer", "admin"})


def register_farmer_account(
    db: Session,
    username: str,
    password: str,
    full_name: str,
    district: str,
    state: str = "Karnataka",
) -> User:
    normalized = username.strip().lower()
    existing = db.scalar(select(User).where(User.username == normalized))
    if existing is not None:
        raise ValueError(f"Username {normalized!r} is already registered.")

    try:
        farmer = Farmer(
            farmer_code=_generate_farmer_code(state),
            full_name=full_name.strip(),
            state=state.strip(),
            district=district.strip(),
            verification_source="self_reported",
            is_synthetic=False,
            secondary_crops=[],
        )
        db.add(farmer)
        db.flush()

        user = User(
            username=normalized,
            full_name=full_name.strip(),
            password_hash=hash_password(password),
            role="farmer",
            farmer_id=farmer.id,
            is_active=True,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        return user
    except SQLAlchemyError:
        db.rollback()
        raise


def authenticate_user(db: Session, username: str, password: str) -> User:
    normalized = username.strip().lower()
    user = db.scalar(select(User).where(User.username == normalized))
    if user is None or not user.is_active or not verify_password(password, user.password_hash):
        raise PermissionError("Invalid username or password.")
    return user


def create_staff_or_admin_user(
    db: Session,
    username: str,
    password: str,
    full_name: str,
    role: str,
) -> User:
    if role not in USER_ROLES:
        raise ValueError(f"Unsupported role: {role!r}")
    normalized = username.strip().lower()
    existing = db.scalar(select(User).where(User.username == normalized))
    if existing is not None:
        raise ValueError(f"Username {normalized!r} is already registered.")

    try:
        user = User(
            username=normalized,
            full_name=full_name.strip(),
            password_hash=hash_password(password),
            role=role,
            farmer_id=None,
            is_active=True,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        return user
    except SQLAlchemyError:
        db.rollback()
        raise


def list_users(db: Session) -> list[User]:
    return list(db.scalars(select(User).order_by(User.id.asc())).all())


def update_user_role_or_status(
    db: Session,
    user_id: int,
    role: str | None = None,
    is_active: bool | None = None,
) -> User:
    user = db.get(User, user_id)
    if user is None:
        raise LookupError(f"User with id={user_id} not found.")
    if role is not None and role not in USER_ROLES:
        raise ValueError(f"Unsupported role: {role!r}")

    try:
        if role is not None:
            user.role = role
        if is_active is not None:
            user.is_active = is_active
        user.updated_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(user)
        return user
    except SQLAlchemyError:
        db.rollback()
        raise


def get_aggregate_system_summary(
    db: Session,
    start_date: date | None = None,
    end_date: date | None = None,
    district: str | None = None,
) -> dict[str, Any]:
    start_dt, end_dt = _date_bounds(start_date, end_date)

    farmer_filter = [Farmer.district == district] if district else []
    total_farmers = db.scalar(select(func.count(Farmer.id)).where(*farmer_filter)) or 0
    synthetic_farmers = (
        db.scalar(
            select(func.count(Farmer.id)).where(Farmer.is_synthetic.is_(True), *farmer_filter)
        )
        or 0
    )
    total_schemes = db.scalar(select(func.count(Scheme.id))) or 0
    synthetic_schemes = (
        db.scalar(select(func.count(Scheme.id)).where(Scheme.is_synthetic.is_(True))) or 0
    )

    elig_base = select(func.count(EligibilityAssessment.id))
    likely_base = select(func.count(func.distinct(EligibilityAssessment.farmer_id))).where(
        EligibilityAssessment.assessment_status.in_(["likely_eligible", "eligible"])
    )
    manual_base = select(func.count(func.distinct(EligibilityAssessment.farmer_id))).where(
        EligibilityAssessment.assessment_status == "manual_verification"
    )
    if district:
        elig_base = elig_base.join(Farmer, Farmer.id == EligibilityAssessment.farmer_id).where(
            Farmer.district == district
        )
        likely_base = likely_base.join(Farmer, Farmer.id == EligibilityAssessment.farmer_id).where(
            Farmer.district == district
        )
        manual_base = manual_base.join(Farmer, Farmer.id == EligibilityAssessment.farmer_id).where(
            Farmer.district == district
        )
    if start_dt:
        elig_base = elig_base.where(EligibilityAssessment.assessed_at >= start_dt)
        likely_base = likely_base.where(EligibilityAssessment.assessed_at >= start_dt)
        manual_base = manual_base.where(EligibilityAssessment.assessed_at >= start_dt)
    if end_dt:
        elig_base = elig_base.where(EligibilityAssessment.assessed_at <= end_dt)
        likely_base = likely_base.where(EligibilityAssessment.assessed_at <= end_dt)
        manual_base = manual_base.where(EligibilityAssessment.assessed_at <= end_dt)

    total_eligibility_assessments = db.scalar(elig_base) or 0
    likely_eligible_farmers = db.scalar(likely_base) or 0
    manual_verification_farmers = db.scalar(manual_base) or 0

    app_count_stmt = select(func.count(Application.id))
    app_status_stmt = select(Application.status, func.count(Application.id))
    if district:
        app_count_stmt = app_count_stmt.join(Farmer, Farmer.id == Application.farmer_id).where(
            Farmer.district == district
        )
        app_status_stmt = app_status_stmt.join(Farmer, Farmer.id == Application.farmer_id).where(
            Farmer.district == district
        )
    if start_dt:
        app_count_stmt = app_count_stmt.where(Application.created_at >= start_dt)
        app_status_stmt = app_status_stmt.where(Application.created_at >= start_dt)
    if end_dt:
        app_count_stmt = app_count_stmt.where(Application.created_at <= end_dt)
        app_status_stmt = app_status_stmt.where(Application.created_at <= end_dt)

    total_applications = db.scalar(app_count_stmt) or 0
    status_rows = db.execute(app_status_stmt.group_by(Application.status)).all()

    doc_stmt = select(FarmerDocument.document_status, func.count(FarmerDocument.id))
    if district:
        doc_stmt = doc_stmt.join(Farmer, Farmer.id == FarmerDocument.farmer_id).where(
            Farmer.district == district
        )
    if start_dt:
        doc_stmt = doc_stmt.where(FarmerDocument.updated_at >= start_dt)
    if end_dt:
        doc_stmt = doc_stmt.where(FarmerDocument.updated_at <= end_dt)
    doc_rows = db.execute(doc_stmt.group_by(FarmerDocument.document_status)).all()

    return {
        "total_farmers": total_farmers,
        "synthetic_farmers": synthetic_farmers,
        "registered_farmers": total_farmers - synthetic_farmers,
        "total_schemes": total_schemes,
        "synthetic_schemes": synthetic_schemes,
        "official_schemes": total_schemes - synthetic_schemes,
        "total_eligibility_assessments": total_eligibility_assessments,
        "likely_eligible_farmers": likely_eligible_farmers,
        "manual_verification_farmers": manual_verification_farmers,
        "total_applications": total_applications,
        "applications_by_status": {status_val: count for status_val, count in status_rows},
        "document_readiness_overview": {doc_status: count for doc_status, count in doc_rows},
        "data_source_notices": {
            "system_recorded": "Counts of schemes, eligibility rule evaluations, and registered accounts stored in KrishiSetu.",
            "farmer_reported": "Application tracking statuses and document readiness are self-reported by farmers and are not government-verified.",
            "synthetic_demo": "Records marked Demonstration Data are synthetic placeholders for development and demonstration only.",
        },
    }
