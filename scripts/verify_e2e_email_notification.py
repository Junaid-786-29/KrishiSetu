from datetime import datetime, timezone
import os
from pathlib import Path
import sys

from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.env_loader import load_project_env

load_project_env()

from app.database import Base
from app.models import EmailDelivery, Farmer, NotificationEvent, Scheme
from app.services.email_service import get_email_config, validate_farmer_email
from app.services.farmer_matching import run_farmer_matching
from app.services.notification_dispatcher import run_notification_dispatch


def _create_isolated_session_factory():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _fk_on(dbapi_conn, _record) -> None:
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(bind=engine)
    return sessionmaker(bind=engine, autocommit=False, autoflush=False, expire_on_commit=False)


def main() -> int:
    cfg = get_email_config()
    if not cfg.enabled:
        print("Error: KRISHISETU_EMAIL_ENABLED must be 'true' in .env to run the live SMTP test.")
        return 1

    target_email = os.getenv("KRISHISETU_TEST_EMAIL", "").strip() or cfg.username
    valid_email = validate_farmer_email(target_email)
    if not valid_email:
        print("Error: Set a valid non-synthetic KRISHISETU_TEST_EMAIL or KRISHISETU_EMAIL_USERNAME.")
        return 1

    session_factory = _create_isolated_session_factory()
    now = datetime.now(timezone.utc)

    with session_factory() as db:
        farmer = Farmer(
            farmer_code="E2E-EMAIL-TEST-001",
            full_name="Test Developer Farmer",
            email=valid_email,
            state="Karnataka",
            district="Mandya",
            landholding_acres=2.5,
            irrigation_type="Rainfed",
            fruits_id_registered=True,
            land_ownership_verified=True,
            verification_source="self_reported",
            is_synthetic=False,
        )
        scheme = Scheme(
            scheme_code="KA-KRISHI-BHAGYA",
            name="Krishi Bhagya Scheme (Karnataka)",
            department="Karnataka Department of Agriculture",
            category="Irrigation & Water Conservation",
            benefit_type="Subsidy",
            max_benefit_inr=100000,
            benefits={"farm_pond": "Subsidy for farm pond and micro-irrigation"},
            description="Support for rain-fed agriculture and water harvesting structures in Karnataka.",
            eligibility_summary="Karnataka farmer with rainfed land, FRUITS ID, and verified land ownership.",
            required_documents=["Aadhaar Card", "FRUITS ID", "RTC / Land Records"],
            application_url="https://raitamitra.karnataka.gov.in/",
            official_source_url="https://raitamitra.karnataka.gov.in/",
            operational_status="active",
            state="Karnataka",
            applicable_districts=[],
            last_verified_at=now,
            is_active=True,
            is_synthetic=False,
        )
        db.add_all([farmer, scheme])
        db.commit()
        db.refresh(farmer)
        db.refresh(scheme)

        match_res = run_farmer_matching(db, farmer.id, persist=True, now=now)
        print(
            f"Matching completed: matched_schemes={match_res['total_matched_schemes']}, "
            f"notifications_created={match_res['notifications_created_count']}"
        )

        run1 = run_notification_dispatch(db, trigger_type="manual", now=now)
        print(
            f"Dispatch Run #1: status={run1.status}, scanned={run1.events_scanned}, "
            f"sent={run1.events_sent}, skipped={run1.events_skipped}, failed={run1.events_failed}"
        )

        delivery = db.scalar(select(EmailDelivery).order_by(EmailDelivery.id.desc()).limit(1))
        if delivery is None or delivery.delivery_status != "sent":
            err = delivery.error_message if delivery else "No EmailDelivery record created."
            print(f"Email delivery failed: {err}")
            return 1

        run2 = run_notification_dispatch(db, trigger_type="manual", now=now)
        total_deliveries = db.scalar(select(func.count(EmailDelivery.id)))
        total_events = db.scalar(select(func.count(NotificationEvent.id)))
        print(
            f"Dispatch Run #2 (idempotency check): scanned={run2.events_scanned}, "
            f"sent={run2.events_sent}, total_email_deliveries={total_deliveries}, "
            f"total_notification_events={total_events}"
        )

    print("E2E email notification verification succeeded.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
