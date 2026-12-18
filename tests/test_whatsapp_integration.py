import asyncio
import hashlib
import hmac
import io
import json
import os
import unittest
from unittest.mock import patch
from urllib import error as urllib_error

from fastapi import HTTPException
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.models import (
    Farmer,
    NotificationEvent,
    Scheme,
)
from app.routers.whatsapp import (
    WhatsAppPreferenceUpdateRequest,
    WhatsAppTemplateUpsertRequest,
    get_admin_whatsapp_status_endpoint,
    get_farmer_whatsapp_preferences_endpoint,
    list_whatsapp_deliveries_endpoint,
    list_whatsapp_templates_endpoint,
    receive_whatsapp_webhook_endpoint,
    update_farmer_whatsapp_preferences_endpoint,
    upsert_whatsapp_template_endpoint,
    verify_whatsapp_webhook_endpoint,
)
from app.services.auth_service import create_staff_or_admin_user, register_farmer_account
from app.services.whatsapp_provider import (
    MetaWhatsAppCloudProvider,
    WhatsAppConfig,
    WhatsAppConfigurationError,
    WhatsAppProviderError,
)
from app.services.whatsapp_service import (
    ensure_default_whatsapp_templates,
    send_notification_via_whatsapp,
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


class _FakeRequest:
    def __init__(self, body_bytes: bytes, headers: dict[str, str] | None = None) -> None:
        self._body = body_bytes
        self.headers = headers or {}

    async def body(self) -> bytes:
        return self._body


class _FakeHTTPResponse:
    def __init__(self, body: dict) -> None:
        self._raw = json.dumps(body).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *_args) -> None:
        return None


class TestWhatsAppIntegration(unittest.TestCase):
    def setUp(self) -> None:
        self.session_factory = _create_in_memory_session_factory()

    def _seed_farmer_scheme_event(self, db, username: str = "wa_farmer", is_synthetic: bool = False):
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
            scheme_code=f"SCH-{username.upper()}",
            name="Karnataka Krishi Bhagya",
            department="Agriculture Department",
            category="Irrigation",
            benefit_type="Subsidy",
            max_benefit_inr=50000,
            benefits={},
            description="Test scheme",
            eligibility_summary="Test",
            required_documents=[],
            operational_status="active",
            state="Karnataka",
            applicable_districts=[],
            is_active=True,
            is_synthetic=False,
        )
        db.add(scheme)
        db.flush()
        event_rec = NotificationEvent(
            farmer_id=farmer.id,
            scheme_id=scheme.id,
            event_type="newly_matched_likely_eligible",
            idempotency_key=f"evt-{username}-1",
            scheme_version=1,
            rule_version="1.0.0",
            payload={"scheme_name": scheme.name, "message": "Preliminary match"},
            status="pending",
            is_read=False,
        )
        db.add(event_rec)
        db.commit()
        db.refresh(farmer)
        db.refresh(event_rec)
        return user, farmer, event_rec

    def test_missing_provider_credentials_and_sanitized_status(self) -> None:
        with self.session_factory() as db:
            admin = create_staff_or_admin_user(
                db, "wa_admin_cred", "AdminPass123!", role="admin", full_name="WA Admin"
            )
            with patch.dict(
                os.environ,
                {
                    "KRISHISETU_WHATSAPP_ACCESS_TOKEN": "",
                    "KRISHISETU_WHATSAPP_PHONE_NUMBER_ID": "",
                    "KRISHISETU_WHATSAPP_APP_SECRET": "super-secret-value",
                },
                clear=False,
            ):
                status_payload = get_admin_whatsapp_status_endpoint(_admin=admin)
                self.assertFalse(status_payload["is_ready_for_sending"])
                self.assertTrue(status_payload["app_secret_configured"])
                self.assertNotIn("super-secret-value", json.dumps(status_payload))

                provider = MetaWhatsAppCloudProvider()
                with self.assertRaises(WhatsAppConfigurationError):
                    provider.send_template_message(
                        to_number="+919876543210",
                        template_name="krishisetu_newly_matched_en",
                        language_code="en",
                        parameters=["Scheme", "Msg"],
                    )

    def test_consent_opt_out_and_synthetic_farmer_protection(self) -> None:
        with self.session_factory() as db:
            admin = create_staff_or_admin_user(
                db, "wa_admin_c", "AdminPass123!", role="admin", full_name="WA Admin C"
            )
            _, farmer, event_rec = self._seed_farmer_scheme_event(db, username="wa_consent")
            _, syn_farmer, syn_event = self._seed_farmer_scheme_event(
                db, username="wa_syn", is_synthetic=True
            )

            ensure_default_whatsapp_templates(db)
            upsert_whatsapp_template(
                db,
                event_type="newly_matched_likely_eligible",
                language_code="en",
                template_name="krishisetu_newly_matched_en",
                is_configured=True,
                is_approved=True,
                expected_param_count=2,
                admin_user=admin,
            )

            # Cannot send without explicit consent
            with self.assertRaises(ValueError):
                send_notification_via_whatsapp(db, event_rec.id)

            # Cannot opt in without valid E.164 WhatsApp number
            with self.assertRaises(ValueError):
                update_farmer_whatsapp_preferences(db, farmer.id, whatsapp_opt_in=True)
            with self.assertRaises(ValueError):
                update_farmer_whatsapp_preferences(db, farmer.id, whatsapp_number="98765")

            # Synthetic farmers cannot opt in
            with self.assertRaises(ValueError):
                update_farmer_whatsapp_preferences(
                    db,
                    syn_farmer.id,
                    whatsapp_number="+919876543211",
                    whatsapp_opt_in=True,
                )
            with self.assertRaises(ValueError):
                send_notification_via_whatsapp(db, syn_event.id)

            # Valid opt-in then opt-out immediately prevents future sends
            pref = update_farmer_whatsapp_preferences(
                db,
                farmer.id,
                whatsapp_number="+919876543210",
                whatsapp_opt_in=True,
                notifications_enabled=True,
            )
            self.assertTrue(pref.whatsapp_opt_in)
            self.assertIsNotNone(pref.consent_timestamp)

            pref_out = update_farmer_whatsapp_preferences(db, farmer.id, opt_out=True)
            self.assertTrue(pref_out.opt_out)
            self.assertFalse(pref_out.whatsapp_opt_in)
            self.assertFalse(pref_out.notifications_enabled)

            with self.assertRaises(ValueError):
                send_notification_via_whatsapp(db, event_rec.id)

            # Existing NotificationEvent remains pending when not sent
            db.refresh(event_rec)
            self.assertEqual(event_rec.status, "pending")

    def test_unapproved_template_rejected_and_send_prevents_duplicates(self) -> None:
        with self.session_factory() as db:
            admin = create_staff_or_admin_user(
                db, "wa_admin_t", "AdminPass123!", role="admin", full_name="WA Admin T"
            )
            _, farmer, event_rec = self._seed_farmer_scheme_event(db, username="wa_tpl")
            update_farmer_whatsapp_preferences(
                db,
                farmer.id,
                whatsapp_number="+919876543210",
                whatsapp_opt_in=True,
                notifications_enabled=True,
                preferred_language="en",
            )
            ensure_default_whatsapp_templates(db)

            # Unapproved template must be rejected
            with self.assertRaises(ValueError):
                send_notification_via_whatsapp(db, event_rec.id)

            upsert_whatsapp_template(
                db,
                event_type="newly_matched_likely_eligible",
                language_code="en",
                template_name="krishisetu_newly_matched_en",
                is_configured=True,
                is_approved=True,
                expected_param_count=2,
                admin_user=admin,
            )

            cfg = WhatsAppConfig(
                access_token="tok",
                phone_number_id="123456",
                business_account_id="waba",
                api_version="v21.0",
                webhook_verify_token="verify_tok",
                app_secret="app_sec",
                timeout_seconds=5.0,
                max_retries=1,
            )
            provider = MetaWhatsAppCloudProvider(config=cfg)

            with patch(
                "app.services.whatsapp_provider.urllib_request.urlopen",
                return_value=_FakeHTTPResponse({"messages": [{"id": "wamid.abc123"}]}),
            ) as mock_urlopen:
                d1 = send_notification_via_whatsapp(db, event_rec.id, provider=provider)
                self.assertEqual(d1.delivery_status, "sent")
                self.assertEqual(d1.provider_message_id, "wamid.abc123")
                self.assertIsNone(d1.delivered_at)
                self.assertEqual(mock_urlopen.call_count, 1)

                # Duplicate send attempt does not re-call provider
                d2 = send_notification_via_whatsapp(db, event_rec.id, provider=provider)
                self.assertEqual(d2.id, d1.id)
                self.assertEqual(mock_urlopen.call_count, 1)

    def test_provider_timeout_and_http_error_recorded_as_failed(self) -> None:
        with self.session_factory() as db:
            admin = create_staff_or_admin_user(
                db, "wa_admin_err", "AdminPass123!", role="admin", full_name="WA Admin Err"
            )
            _, farmer, event_rec = self._seed_farmer_scheme_event(db, username="wa_err")
            update_farmer_whatsapp_preferences(
                db,
                farmer.id,
                whatsapp_number="+919876543210",
                whatsapp_opt_in=True,
                notifications_enabled=True,
            )
            ensure_default_whatsapp_templates(db)
            upsert_whatsapp_template(
                db,
                event_type="newly_matched_likely_eligible",
                language_code="en",
                template_name="krishisetu_newly_matched_en",
                is_configured=True,
                is_approved=True,
                expected_param_count=2,
                admin_user=admin,
            )

            cfg = WhatsAppConfig(
                access_token="tok",
                phone_number_id="123456",
                business_account_id="waba",
                api_version="v21.0",
                webhook_verify_token="verify_tok",
                app_secret="app_sec",
                timeout_seconds=1.0,
                max_retries=1,
            )
            provider = MetaWhatsAppCloudProvider(config=cfg)

            with patch(
                "app.services.whatsapp_provider.urllib_request.urlopen",
                side_effect=TimeoutError("timed out"),
            ) as mock_timeout:
                with self.assertRaises(WhatsAppProviderError):
                    send_notification_via_whatsapp(db, event_rec.id, provider=provider)
                self.assertEqual(mock_timeout.call_count, 2)

            deliveries = list_whatsapp_deliveries_endpoint(limit=10, _admin=admin, db=db)
            self.assertEqual(len(deliveries), 1)
            self.assertEqual(deliveries[0].delivery_status, "failed")
            self.assertEqual(deliveries[0].error_code, "timeout")

            http_err = urllib_error.HTTPError(
                url="https://graph.facebook.com",
                code=429,
                msg="Too Many Requests",
                hdrs={},
                fp=io.BytesIO(b'{"error":{"code":130429,"message":"Rate limit hit"}}'),
            )
            with patch(
                "app.services.whatsapp_provider.urllib_request.urlopen",
                side_effect=http_err,
            ):
                with self.assertRaises(WhatsAppProviderError):
                    send_notification_via_whatsapp(db, event_rec.id, provider=provider)

    def test_webhook_signature_dedup_and_status_transitions(self) -> None:
        with self.session_factory() as db:
            admin = create_staff_or_admin_user(
                db, "wa_admin_wh", "AdminPass123!", role="admin", full_name="WA Admin WH"
            )
            _, farmer, event_rec = self._seed_farmer_scheme_event(db, username="wa_wh")
            update_farmer_whatsapp_preferences(
                db,
                farmer.id,
                whatsapp_number="+919876543210",
                whatsapp_opt_in=True,
                notifications_enabled=True,
            )
            ensure_default_whatsapp_templates(db)
            upsert_whatsapp_template(
                db,
                event_type="newly_matched_likely_eligible",
                language_code="en",
                template_name="krishisetu_newly_matched_en",
                is_configured=True,
                is_approved=True,
                expected_param_count=2,
                admin_user=admin,
            )
            cfg = WhatsAppConfig(
                access_token="tok",
                phone_number_id="123456",
                business_account_id="waba",
                api_version="v21.0",
                webhook_verify_token="my_verify_token",
                app_secret="my_app_secret",
                timeout_seconds=5.0,
                max_retries=0,
            )
            provider = MetaWhatsAppCloudProvider(config=cfg)
            with patch(
                "app.services.whatsapp_provider.urllib_request.urlopen",
                return_value=_FakeHTTPResponse({"messages": [{"id": "wamid.wh1"}]}),
            ):
                delivery = send_notification_via_whatsapp(db, event_rec.id, provider=provider)

            with patch.dict(
                os.environ,
                {
                    "KRISHISETU_WHATSAPP_WEBHOOK_VERIFY_TOKEN": "my_verify_token",
                    "KRISHISETU_WHATSAPP_APP_SECRET": "my_app_secret",
                },
                clear=False,
            ):
                # GET verification
                with self.assertRaises(HTTPException) as bad_ctx:
                    verify_whatsapp_webhook_endpoint(
                        hub_mode="subscribe", hub_verify_token="wrong", hub_challenge="123"
                    )
                self.assertEqual(bad_ctx.exception.status_code, 403)

                ok_verify = verify_whatsapp_webhook_endpoint(
                    hub_mode="subscribe",
                    hub_verify_token="my_verify_token",
                    hub_challenge="999",
                )
                self.assertEqual(ok_verify.status_code, 200)
                self.assertEqual(ok_verify.body, b"999")

                # POST invalid signature rejected
                wh_payload = {
                    "object": "whatsapp_business_account",
                    "entry": [
                        {
                            "changes": [
                                {
                                    "value": {
                                        "statuses": [
                                            {
                                                "id": "wamid.wh1",
                                                "status": "delivered",
                                                "timestamp": "1734450000",
                                            }
                                        ]
                                    }
                                }
                            ]
                        }
                    ],
                }
                raw_body = json.dumps(wh_payload).encode("utf-8")
                with self.assertRaises(HTTPException) as sig_ctx:
                    asyncio.run(
                        receive_whatsapp_webhook_endpoint(
                            _FakeRequest(raw_body, {"X-Hub-Signature-256": "sha256=invalid"}),
                            db=db,
                        )
                    )
                self.assertEqual(sig_ctx.exception.status_code, 403)

                # Valid signature updates delivery to delivered
                sig = "sha256=" + hmac.new(b"my_app_secret", raw_body, hashlib.sha256).hexdigest()
                ok_post = asyncio.run(
                    receive_whatsapp_webhook_endpoint(
                        _FakeRequest(raw_body, {"X-Hub-Signature-256": sig}),
                        db=db,
                    )
                )
                self.assertEqual(ok_post["processed_events"], 1)
                self.assertEqual(ok_post["updated_deliveries"], 1)

                db.refresh(delivery)
                self.assertEqual(delivery.delivery_status, "delivered")
                self.assertIsNotNone(delivery.delivered_at)

                # Duplicate webhook event ignored
                dup_post = asyncio.run(
                    receive_whatsapp_webhook_endpoint(
                        _FakeRequest(raw_body, {"X-Hub-Signature-256": sig}),
                        db=db,
                    )
                )
                self.assertEqual(dup_post["duplicate_events"], 1)
                self.assertEqual(dup_post["processed_events"], 0)

                # Read status transition
                read_payload = {
                    "object": "whatsapp_business_account",
                    "entry": [
                        {
                            "changes": [
                                {
                                    "value": {
                                        "statuses": [
                                            {
                                                "id": "wamid.wh1",
                                                "status": "read",
                                                "timestamp": "1734450060",
                                            }
                                        ]
                                    }
                                }
                            ]
                        }
                    ],
                }
                read_raw = json.dumps(read_payload).encode("utf-8")
                read_sig = "sha256=" + hmac.new(b"my_app_secret", read_raw, hashlib.sha256).hexdigest()
                ok_read = asyncio.run(
                    receive_whatsapp_webhook_endpoint(
                        _FakeRequest(read_raw, {"X-Hub-Signature-256": read_sig}),
                        db=db,
                    )
                )
                self.assertEqual(ok_read["updated_deliveries"], 1)
                db.refresh(delivery)
                self.assertEqual(delivery.delivery_status, "read")
                self.assertIsNotNone(delivery.read_at)

    def test_farmer_isolation_and_admin_endpoints(self) -> None:
        with self.session_factory() as db:
            user_a, farmer_a, _ = self._seed_farmer_scheme_event(db, username="wa_iso_a")
            user_b, farmer_b, _ = self._seed_farmer_scheme_event(db, username="wa_iso_b")
            admin = create_staff_or_admin_user(
                db, "wa_admin_iso", "AdminPass123!", role="admin", full_name="WA Admin Iso"
            )

            pref = update_farmer_whatsapp_preferences_endpoint(
                farmer_id=farmer_a.id,
                payload=WhatsAppPreferenceUpdateRequest(
                    whatsapp_number="+919876543210",
                    whatsapp_opt_in=True,
                    notifications_enabled=True,
                    preferred_language="kn",
                ),
                current_user=user_a,
                db=db,
            )
            self.assertEqual(pref.preferred_language, "kn")
            self.assertTrue(pref.whatsapp_opt_in)

            got = get_farmer_whatsapp_preferences_endpoint(
                farmer_id=farmer_a.id, current_user=user_a, db=db
            )
            self.assertEqual(got.farmer_id, farmer_a.id)

            with self.assertRaises(HTTPException) as ctx:
                get_farmer_whatsapp_preferences_endpoint(
                    farmer_id=farmer_b.id, current_user=user_a, db=db
                )
            self.assertEqual(ctx.exception.status_code, 403)

            with self.assertRaises(HTTPException) as ctx2:
                update_farmer_whatsapp_preferences_endpoint(
                    farmer_id=farmer_a.id,
                    payload=WhatsAppPreferenceUpdateRequest(opt_out=True),
                    current_user=user_b,
                    db=db,
                )
            self.assertEqual(ctx2.exception.status_code, 403)

            templates = list_whatsapp_templates_endpoint(_admin=admin, db=db)
            self.assertGreaterEqual(len(templates), 8)

            updated_tpl = upsert_whatsapp_template_endpoint(
                payload=WhatsAppTemplateUpsertRequest(
                    event_type="newly_matched_likely_eligible",
                    language_code="kn",
                    template_name="krishisetu_newly_matched_kn_v2",
                    is_configured=True,
                    is_approved=True,
                    expected_param_count=2,
                ),
                admin_user=admin,
                db=db,
            )
            self.assertTrue(updated_tpl.is_approved)


if __name__ == "__main__":
    unittest.main()
