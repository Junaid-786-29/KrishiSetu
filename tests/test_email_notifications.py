from datetime import datetime, timezone
import os
import smtplib
import unittest
from unittest.mock import MagicMock, patch

from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.models import (
    EligibilityAssessment,
    EmailDelivery,
    Farmer,
    NotificationEvent,
    Scheme,
)
from app.routers.admin_agent import (
    admin_agent_overview_endpoint,
    admin_redacted_email_deliveries_endpoint,
)
from app.services.auth_service import create_staff_or_admin_user, register_farmer_account
from app.services.notification_dispatcher import run_notification_dispatch


def _create_in_memory_session_factory():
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


class TestEmailNotifications(unittest.TestCase):
    def setUp(self) -> None:
        self.session_factory = _create_in_memory_session_factory()

    def _seed_event(
        self,
        db,
        username: str,
        email: str | None,
        is_synthetic: bool = False,
        scheme_active: bool = True,
    ):
        now = datetime.now(timezone.utc)
        user = register_farmer_account(
            db,
            username=username,
            password="StrongPassword123!",
            full_name=f"Farmer {username}",
            state="Karnataka",
            district="Mandya",
        )
        farmer = db.get(Farmer, user.farmer_id)
        farmer.email = email
        farmer.is_synthetic = is_synthetic
        scheme = Scheme(
            scheme_code=f"EM-{username.upper()}",
            name="Karnataka Krishi Bhagya",
            department="Agriculture Department",
            category="Irrigation",
            benefit_type="Subsidy",
            max_benefit_inr=50000,
            benefits={},
            description="Farm pond and irrigation support.",
            eligibility_summary="Rainfed Karnataka farmers",
            required_documents=["Aadhaar Card", "FRUITS ID"],
            application_url="https://raitamitra.karnataka.gov.in/",
            official_source_url="https://raitamitra.karnataka.gov.in/",
            operational_status="active" if scheme_active else "unconfirmed",
            state="Karnataka",
            applicable_districts=[],
            last_verified_at=now if scheme_active else None,
            is_active=scheme_active,
            is_synthetic=False,
        )
        db.add(scheme)
        db.flush()
        db.add(
            EligibilityAssessment(
                farmer_id=farmer.id,
                scheme_id=scheme.id,
                rule_version="1.0.0",
                is_eligible=True,
                match_score=1.0,
                assessment_status="likely_eligible",
                explanation="Matched Karnataka residence and rainfed criteria.",
                is_current=True,
            )
        )
        ev = NotificationEvent(
            farmer_id=farmer.id,
            scheme_id=scheme.id,
            event_type="newly_matched_likely_eligible",
            idempotency_key=f"em-evt-{username}",
            new_outcome="likely_eligible",
            payload={"scheme_name": scheme.name},
            status="pending",
        )
        db.add(ev)
        db.commit()
        return farmer, scheme, ev

    def test_gmail_smtp_dispatch_idempotency_and_admin_visibility(self) -> None:
        with self.session_factory() as db:
            admin = create_staff_or_admin_user(
                db, "em_admin", "AdminPass123!", role="admin", full_name="Email Admin"
            )
            _, _, ev_ok = self._seed_event(db, "em_real", "farmer.real@gmail.com")
            _, _, ev_syn = self._seed_event(
                db, "em_syn", "real.looking@gmail.com", is_synthetic=True
            )
            _, _, ev_unver = self._seed_event(
                db, "em_unver", "farmer.unver@gmail.com", scheme_active=False
            )

            mock_smtp_instance = MagicMock()
            mock_smtp_cls = MagicMock()
            mock_smtp_cls.return_value.__enter__.return_value = mock_smtp_instance

            with patch.dict(
                os.environ,
                {
                    "KRISHISETU_EMAIL_ENABLED": "true",
                    "KRISHISETU_EMAIL_HOST": "smtp.gmail.com",
                    "KRISHISETU_EMAIL_PORT": "587",
                    "KRISHISETU_EMAIL_USERNAME": "alerts@gmail.com",
                    "KRISHISETU_EMAIL_PASSWORD": "super-secret-app-password",
                    "KRISHISETU_EMAIL_FROM": "alerts@gmail.com",
                    "KRISHISETU_EMAIL_USE_TLS": "true",
                },
                clear=False,
            ), patch("app.services.email_service.smtplib.SMTP", mock_smtp_cls):
                run1 = run_notification_dispatch(db, trigger_type="manual")
                self.assertEqual(run1.events_sent, 1)
                self.assertEqual(run1.events_skipped, 2)
                self.assertEqual(mock_smtp_instance.starttls.call_count, 1)
                self.assertEqual(mock_smtp_instance.login.call_count, 1)
                self.assertEqual(mock_smtp_instance.send_message.call_count, 1)

                sent_msg = mock_smtp_instance.send_message.call_args[0][0]
                body = sent_msg.get_content()
                self.assertIn("Karnataka Krishi Bhagya", body)
                self.assertIn("likely_eligible", body)
                self.assertIn("FRUITS ID", body)
                self.assertIn("https://raitamitra.karnataka.gov.in/", body)

                # Repeat dispatch must not duplicate email
                run2 = run_notification_dispatch(db, trigger_type="manual")
                self.assertEqual(run2.events_scanned, 0)
                self.assertEqual(mock_smtp_instance.send_message.call_count, 1)

                db.refresh(ev_ok)
                db.refresh(ev_syn)
                db.refresh(ev_unver)
                self.assertEqual(ev_ok.status, "sent")
                self.assertEqual(ev_syn.status, "skipped")
                self.assertEqual(ev_unver.status, "skipped")

                ov = admin_agent_overview_endpoint(_admin=admin, db=db)
                self.assertEqual(ov["email_notifications"]["sent"], 1)
                deliveries = admin_redacted_email_deliveries_endpoint(limit=10, _admin=admin, db=db)
                self.assertEqual(len(deliveries), 1)
                self.assertEqual(deliveries[0]["delivery_status"], "sent")

    def test_smtp_failure_redacts_credentials_and_records_failed(self) -> None:
        with self.session_factory() as db:
            admin = create_staff_or_admin_user(
                db, "em_admin_fail", "AdminPass123!", role="admin", full_name="Email Admin Fail"
            )
            _, _, ev = self._seed_event(db, "em_fail", "farmer.fail@gmail.com")

            mock_smtp_instance = MagicMock()
            mock_smtp_instance.login.side_effect = smtplib.SMTPAuthenticationError(
                535, b"Bad credentials for alerts@gmail.com with super-secret-app-password"
            )
            mock_smtp_cls = MagicMock()
            mock_smtp_cls.return_value.__enter__.return_value = mock_smtp_instance

            with patch.dict(
                os.environ,
                {
                    "KRISHISETU_EMAIL_ENABLED": "true",
                    "KRISHISETU_EMAIL_HOST": "smtp.gmail.com",
                    "KRISHISETU_EMAIL_PORT": "587",
                    "KRISHISETU_EMAIL_USERNAME": "alerts@gmail.com",
                    "KRISHISETU_EMAIL_PASSWORD": "super-secret-app-password",
                    "KRISHISETU_EMAIL_FROM": "alerts@gmail.com",
                    "KRISHISETU_EMAIL_USE_TLS": "true",
                },
                clear=False,
            ), patch("app.services.email_service.smtplib.SMTP", mock_smtp_cls):
                run = run_notification_dispatch(db, trigger_type="manual")
                self.assertEqual(run.events_failed, 1)
                db.refresh(ev)
                self.assertEqual(ev.status, "failed")
                self.assertNotIn("super-secret-app-password", ev.last_error)

                rec = db.scalar(select(EmailDelivery).where(EmailDelivery.notification_event_id == ev.id))
                self.assertIsNotNone(rec)
                self.assertEqual(rec.delivery_status, "failed")
                self.assertNotIn("super-secret-app-password", rec.error_message)
                self.assertEqual(
                    db.scalar(select(func.count(EmailDelivery.id))),
                    1,
                )


if __name__ == "__main__":
    unittest.main()
