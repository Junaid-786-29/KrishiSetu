from datetime import datetime, timedelta, timezone
import os
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.models import (
    Farmer,
    FarmerNotificationPreference,
    NotificationDispatchRun,
    NotificationEvent,
    Scheme,
)
from app.routers.whatsapp import (
    get_farmer_notification_delivery_status_endpoint,
    list_event_deliveries_endpoint,
    list_failed_notifications_endpoint,
    list_notification_dispatch_runs_endpoint,
    list_pending_notifications_endpoint,
    retry_failed_notification_endpoint,
    trigger_notification_dispatch_endpoint,
)
from app.services.auth_service import create_staff_or_admin_user, register_farmer_account
from app.services.notification_dispatcher import (
    retry_failed_notification,
    run_notification_dispatch,
)
from app.services.notification_scheduler import (
    DailyNotificationScheduler,
    get_notification_scheduler_config,
)
from app.services.whatsapp_provider import BaseWhatsAppProvider, WhatsAppProviderError
from app.services.whatsapp_service import (
    ensure_default_whatsapp_templates,
    update_farmer_whatsapp_preferences,
    upsert_whatsapp_template,
)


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


class _RecordingProvider(BaseWhatsAppProvider):
    def __init__(self, fail_mode: str | None = None) -> None:
        self.fail_mode = fail_mode
        self.calls: list[dict] = []

    def send_template_message(
        self,
        to_number: str,
        template_name: str,
        language_code: str,
        parameters: list[str] | None = None,
    ) -> dict:
        self.calls.append(
            {
                "to": to_number,
                "template_name": template_name,
                "language_code": language_code,
                "parameters": parameters or [],
            }
        )
        if self.fail_mode == "retryable":
            raise WhatsAppProviderError("Rate limit", error_code="429", retryable=True, status_code=429)
        if self.fail_mode == "permanent":
            raise WhatsAppProviderError("Invalid parameter", error_code="131000", retryable=False, status_code=400)
        return {"provider_message_id": f"wamid.mock.{len(self.calls)}", "attempts": 1}


class TestNotificationDispatcher(unittest.TestCase):
    def setUp(self) -> None:
        self.session_factory = _create_in_memory_session_factory()

    def _seed_base(self, db, username: str = "disp_farmer", verified: bool = True, lang: str = "en", is_synthetic: bool = False):
        user = register_farmer_account(
            db,
            username=username,
            password="StrongPassword123!",
            full_name=f"Farmer {username}",
            state="Karnataka",
            district="Mandya",
        )
        farmer = db.get(Farmer, user.farmer_id)
        farmer.is_synthetic = is_synthetic
        scheme = Scheme(
            scheme_code=f"DISP-{username.upper()}",
            name="Krishi Bhagya",
            department="Agriculture Department",
            category="Irrigation",
            benefit_type="Subsidy",
            max_benefit_inr=50000,
            benefits={},
            description="Verified scheme",
            eligibility_summary="Criteria",
            required_documents=[],
            operational_status="active",
            state="Karnataka",
            applicable_districts=[],
            last_verified_at=datetime.now(timezone.utc),
            is_active=True,
            is_synthetic=False,
        )
        db.add(scheme)
        db.flush()
        if not is_synthetic:
            pref = update_farmer_whatsapp_preferences(
                db,
                farmer.id,
                whatsapp_number="+919876543210",
                whatsapp_opt_in=True,
                notifications_enabled=True,
                preferred_language=lang,
            )
            pref.whatsapp_number_verified = verified
            db.commit()
        return user, farmer, scheme

    def test_pending_events_language_selection_and_duplicate_prevention(self) -> None:
        with self.session_factory() as db:
            admin = create_staff_or_admin_user(
                db, "disp_admin1", "AdminPass123!", role="admin", full_name="Disp Admin"
            )
            ensure_default_whatsapp_templates(db)
            for evt in (
                "newly_matched_likely_eligible",
                "eligibility_outcome_changed",
                "missing_profile_information",
                "missing_required_documents",
            ):
                for lang in ("en", "kn"):
                    upsert_whatsapp_template(
                        db,
                        event_type=evt,
                        language_code=lang,
                        template_name=f"ks_{evt}_{lang}",
                        is_configured=True,
                        is_approved=True,
                        expected_param_count=4,
                        admin_user=admin,
                    )

            user_en, farmer_en, scheme_en = self._seed_base(db, username="f_en", verified=True, lang="en")
            user_kn, farmer_kn, scheme_kn = self._seed_base(db, username="f_kn", verified=True, lang="kn")

            ev1 = NotificationEvent(
                farmer_id=farmer_en.id,
                scheme_id=scheme_en.id,
                event_type="newly_matched_likely_eligible",
                idempotency_key="disp-ev-1",
                new_outcome="likely_eligible",
                payload={"scheme_name": scheme_en.name},
                status="pending",
            )
            ev2 = NotificationEvent(
                farmer_id=farmer_kn.id,
                scheme_id=scheme_kn.id,
                event_type="missing_profile_or_document",
                idempotency_key="disp-ev-2",
                payload={"scheme_name": scheme_kn.name, "missing_documents": ["aadhaar_card"], "missing_fields": []},
                status="pending",
            )
            ev3 = NotificationEvent(
                farmer_id=farmer_en.id,
                scheme_id=scheme_en.id,
                event_type="missing_profile_or_document",
                idempotency_key="disp-ev-3",
                payload={"scheme_name": scheme_en.name, "missing_documents": [], "missing_fields": ["irrigation_type"]},
                status="pending",
            )
            db.add_all([ev1, ev2, ev3])
            db.commit()

            provider = _RecordingProvider()
            run1 = run_notification_dispatch(db, trigger_type="manual", provider=provider)
            self.assertEqual(run1.status, "completed")
            self.assertEqual(run1.events_scanned, 3)
            self.assertEqual(run1.events_sent, 3)
            self.assertEqual(len(provider.calls), 3)
            self.assertEqual(provider.calls[0]["template_name"], "ks_newly_matched_likely_eligible_en")
            self.assertEqual(provider.calls[1]["template_name"], "ks_missing_required_documents_kn")
            self.assertEqual(provider.calls[2]["template_name"], "ks_missing_profile_information_en")
            self.assertIn(f"/schemes/{scheme_en.id}", provider.calls[0]["parameters"][3])

            # Second run must not duplicate messages
            run2 = run_notification_dispatch(db, trigger_type="manual", provider=provider)
            self.assertEqual(run2.events_scanned, 0)
            self.assertEqual(len(provider.calls), 3)

            # Farmer delivery status endpoint shows 'sent' (not 'delivered')
            summary = get_farmer_notification_delivery_status_endpoint(
                farmer_id=farmer_en.id, current_user=user_en, db=db
            )
            self.assertEqual(summary.items[0].delivery_status, "sent")
            self.assertIsNone(summary.items[0].delivered_at)

            # Cross-farmer isolation
            with self.assertRaises(HTTPException) as ctx:
                get_farmer_notification_delivery_status_endpoint(
                    farmer_id=farmer_kn.id, current_user=user_en, db=db
                )
            self.assertEqual(ctx.exception.status_code, 403)

    def test_consent_opt_out_unverified_synthetic_and_unapproved_template_skipped(self) -> None:
        with self.session_factory() as db:
            admin = create_staff_or_admin_user(
                db, "disp_admin2", "AdminPass123!", role="admin", full_name="Disp Admin 2"
            )
            ensure_default_whatsapp_templates(db)
            # Only approve newly_matched_likely_eligible; leave eligibility_outcome_changed unapproved

            # 1. Unverified WhatsApp number
            _, f_unver, s_unver = self._seed_base(db, username="f_unver", verified=False)
            # 2. Opted out
            _, f_out, s_out = self._seed_base(db, username="f_out", verified=True)
            update_farmer_whatsapp_preferences(db, f_out.id, opt_out=True)
            # 3. Missing consent
            user_noconsent = register_farmer_account(
                db, "f_noconsent", "StrongPassword123!", "No Consent", "Karnataka", "Mandya"
            )
            f_noconsent = db.get(Farmer, user_noconsent.farmer_id)
            # 4. Synthetic farmer
            _, f_syn, s_syn = self._seed_base(db, username="f_syn", is_synthetic=True)
            # 5. Verified opted-in farmer for unapproved template test
            _, f_ok, s_ok = self._seed_base(db, username="f_ok", verified=True)

            events = [
                NotificationEvent(
                    farmer_id=f_unver.id, scheme_id=s_unver.id, event_type="newly_matched_likely_eligible",
                    idempotency_key="sk-1", status="pending", payload={}
                ),
                NotificationEvent(
                    farmer_id=f_out.id, scheme_id=s_out.id, event_type="newly_matched_likely_eligible",
                    idempotency_key="sk-2", status="pending", payload={}
                ),
                NotificationEvent(
                    farmer_id=f_noconsent.id, scheme_id=s_ok.id, event_type="newly_matched_likely_eligible",
                    idempotency_key="sk-3", status="pending", payload={}
                ),
                NotificationEvent(
                    farmer_id=f_syn.id, scheme_id=s_syn.id, event_type="newly_matched_likely_eligible",
                    idempotency_key="sk-4", status="pending", payload={}
                ),
                NotificationEvent(
                    farmer_id=f_ok.id, scheme_id=s_ok.id, event_type="eligibility_outcome_changed",
                    idempotency_key="sk-5", status="pending", payload={}
                ),
            ]
            db.add_all(events)
            db.commit()

            provider = _RecordingProvider()
            run = run_notification_dispatch(db, trigger_type="manual", provider=provider)
            self.assertEqual(run.events_sent, 0)
            self.assertEqual(run.events_skipped, 4)
            self.assertEqual(run.events_failed, 1)
            self.assertEqual(len(provider.calls), 0)

    def test_retryable_vs_permanent_failures_and_admin_retry(self) -> None:
        with self.session_factory() as db:
            admin = create_staff_or_admin_user(
                db, "disp_admin3", "AdminPass123!", role="admin", full_name="Disp Admin 3"
            )
            ensure_default_whatsapp_templates(db)
            upsert_whatsapp_template(
                db,
                event_type="newly_matched_likely_eligible",
                language_code="en",
                template_name="ks_newly_matched_en",
                is_configured=True,
                is_approved=True,
                expected_param_count=4,
                admin_user=admin,
            )
            _, farmer, scheme = self._seed_base(db, username="f_retry", verified=True)
            ev_temp = NotificationEvent(
                farmer_id=farmer.id, scheme_id=scheme.id, event_type="newly_matched_likely_eligible",
                idempotency_key="rt-1", status="pending", payload={"scheme_name": scheme.name}
            )
            ev_perm = NotificationEvent(
                farmer_id=farmer.id, scheme_id=scheme.id, event_type="newly_matched_likely_eligible",
                idempotency_key="rt-2", status="pending", payload={"scheme_name": scheme.name}
            )
            db.add_all([ev_temp, ev_perm])
            db.commit()

            # Retryable failure increments retry_count=1 and schedules next_retry_at
            run_temp = run_notification_dispatch(
                db, trigger_type="manual", batch_size=1, provider=_RecordingProvider(fail_mode="retryable")
            )
            self.assertEqual(run_temp.events_failed, 1)
            db.refresh(ev_temp)
            self.assertEqual(ev_temp.status, "failed")
            self.assertEqual(ev_temp.retry_count, 1)
            self.assertIsNotNone(ev_temp.next_retry_at)

            # Admin retry succeeds when provider recovers
            retried = retry_failed_notification(db, ev_temp.id, provider=_RecordingProvider())
            self.assertEqual(retried.status, "sent")

            # Permanent failure exhausts max_retries immediately
            run_perm = run_notification_dispatch(
                db, trigger_type="manual", provider=_RecordingProvider(fail_mode="permanent")
            )
            self.assertEqual(run_perm.events_failed, 1)
            db.refresh(ev_perm)
            self.assertEqual(ev_perm.status, "failed")
            self.assertIsNone(ev_perm.next_retry_at)
            with self.assertRaises(ValueError):
                retry_failed_notification(db, ev_perm.id, provider=_RecordingProvider())

    def test_concurrent_dispatch_protection_scheduler_and_admin_endpoints(self) -> None:
        with self.session_factory() as db:
            admin = create_staff_or_admin_user(
                db, "disp_admin4", "AdminPass123!", role="admin", full_name="Disp Admin 4"
            )
            farmer_user = register_farmer_account(
                db, "disp_f_rbac", "StrongPassword123!", "RBAC Farmer", "Karnataka", "Mandya"
            )

            # Concurrent/overlapping run blocked if a run is already 'running'
            active_run = NotificationDispatchRun(trigger_type="manual", status="running", batch_size=10)
            db.add(active_run)
            db.commit()

            with self.assertRaises(HTTPException) as conflict_ctx:
                trigger_notification_dispatch_endpoint(batch_size=10, _admin=admin, db=db)
            self.assertEqual(conflict_ctx.exception.status_code, 409)

            active_run.status = "completed"
            db.commit()

            runs_payload = list_notification_dispatch_runs_endpoint(limit=10, _admin=admin, db=db)
            self.assertEqual(len(runs_payload["runs"]), 1)
            pending_list = list_pending_notifications_endpoint(limit=10, _admin=admin, db=db)
            failed_list = list_failed_notifications_endpoint(limit=10, _admin=admin, db=db)
            self.assertIsInstance(pending_list, list)
            self.assertIsInstance(failed_list, list)
            self.assertEqual(list_event_deliveries_endpoint(event_id=9999, _admin=admin, db=db), [])

            with patch.dict(
                os.environ,
                {
                    "KRISHISETU_NOTIF_SCHEDULER_ENABLED": "false",
                    "KRISHISETU_NOTIF_DAILY_TIME": "09:00",
                    "KRISHISETU_NOTIF_TIMEZONE": "Asia/Kolkata",
                },
                clear=False,
            ):
                cfg = get_notification_scheduler_config()
                self.assertFalse(cfg["enabled"])
                self.assertEqual(cfg["daily_time"], "09:00")
                self.assertEqual(cfg["timezone"], "Asia/Kolkata")

                sched = DailyNotificationScheduler()
                self.assertTrue(sched.start())
                self.assertFalse(sched.start())
                self.assertTrue(sched.is_running())
                sched.stop()
                self.assertFalse(sched.is_running())

            # Keep farmer_user referenced to confirm role exists
            self.assertEqual(farmer_user.role, "farmer")


if __name__ == "__main__":
    unittest.main()
