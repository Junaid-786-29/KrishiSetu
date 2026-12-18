import asyncio
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.models import Application, Farmer, FarmerDocument, Scheme, WhatsAppDelivery
from app.routers.conversations import (
    ConversationLanguageRequest,
    ConversationMessageRequest,
    get_portal_history_endpoint,
    send_portal_message_endpoint,
    update_portal_language_endpoint,
)
from app.routers.pages import assistant_page
from app.routers.whatsapp import receive_whatsapp_webhook_endpoint
from app.services.auth_service import create_staff_or_admin_user, register_farmer_account
from app.services.whatsapp_provider import BaseWhatsAppProvider
from app.services.whatsapp_service import process_webhook_payload, update_farmer_whatsapp_preferences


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


class _RecordingTextProvider(BaseWhatsAppProvider):
    def __init__(self) -> None:
        self.text_replies: list[dict] = []

    def send_text_message(
        self,
        to_number: str,
        text_body: str,
        has_active_user_session: bool = False,
    ) -> dict:
        self.text_replies.append(
            {
                "to": to_number,
                "body": text_body,
                "session": has_active_user_session,
            }
        )
        return {"provider_message_id": f"wamid.reply.{len(self.text_replies)}", "attempts": 1}


class _FakeRequest:
    def __init__(self, body_bytes: bytes, headers: dict[str, str] | None = None) -> None:
        self._body = body_bytes
        self.headers = headers or {}

    async def body(self) -> bytes:
        return self._body


class TestConversationAgent(unittest.TestCase):
    def setUp(self) -> None:
        self.session_factory = _create_in_memory_session_factory()

    def _seed_farmer_and_scheme(self, db, username: str = "conv_f", is_synthetic: bool = False):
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
        farmer.landholding_acres = 2.0
        farmer.cultivation_role = "owner_cultivator"
        farmer.is_synthetic = is_synthetic
        scheme = db.scalar(select(Scheme).where(Scheme.scheme_code == "KCC"))
        if scheme is None:
            scheme = Scheme(
                scheme_code="KCC",
                name="Kisan Credit Card (KCC)",
                department="DA&FW",
                category="Credit",
                benefit_type="Credit",
                max_benefit_inr=300000,
                benefits={"credit": "Up to 3 lakh"},
                description="KCC",
                eligibility_summary="Cultivable land",
                required_documents=["Aadhaar Card"],
                application_url="https://myscheme.gov.in/schemes/kcc",
                official_source_url="https://myscheme.gov.in/schemes/kcc",
                operational_status="active",
                state="All India",
                applicable_districts=[],
                last_verified_at=now,
                is_active=True,
                is_synthetic=False,
            )
            db.add(scheme)
            db.flush()
        db.add(
            FarmerDocument(
                farmer_id=farmer.id,
                document_type="aadhaar_card",
                document_status="available",
                scheme_id=scheme.id,
            )
        )
        db.add(
            Application(
                application_number=f"KS-TRK-{username.upper()}",
                farmer_id=farmer.id,
                scheme_id=scheme.id,
                status="submitted",
                status_source="self_reported",
                remarks="Submitted at bank",
                farmer_notes="Submitted at bank",
            )
        )
        db.commit()
        db.refresh(farmer)
        return user, farmer, scheme

    def test_portal_multilingual_intents_and_ai_disabled_fallback(self) -> None:
        with self.session_factory() as db:
            user, _, _ = self._seed_farmer_and_scheme(db, username="conv_portal")

            # Assistant page renders
            page = assistant_page(_FakeRequest(b""))
            self.assertEqual(page.status_code, 200)
            self.assertIn("chat-history", page.body.decode("utf-8"))

            with patch.dict(
                os.environ,
                {"KRISHISETU_AI_API_KEY": "", "KRISHISETU_GROQ_API_KEY": ""},
                clear=False,
            ):
                # 1. First interaction prompts for language
                r1 = send_portal_message_endpoint(
                    ConversationMessageRequest(message_text="Hi"), current_user=user, db=db
                )
                self.assertEqual(r1["intent"], "language_prompt")
                self.assertIn("English", r1["reply_text"])
                self.assertIn("ಕನ್ನಡ", r1["reply_text"])
                self.assertIn("हिंदी", r1["reply_text"])

                # 2. Select Kannada
                r2 = send_portal_message_endpoint(
                    ConversationMessageRequest(message_text="ಕನ್ನಡ"), current_user=user, db=db
                )
                self.assertEqual(r2["preferred_language"], "kn")

                # 3. Switch to Hindi
                r_hi = update_portal_language_endpoint(
                    ConversationLanguageRequest(language="hi"), current_user=user, db=db
                )
                self.assertEqual(r_hi["preferred_language"], "hi")
                r_hi_schemes = send_portal_message_endpoint(
                    ConversationMessageRequest(message_text="योजनाएं दिखाओ"),
                    current_user=user,
                    db=db,
                )
                self.assertEqual(r_hi_schemes["intent"], "scheme_discovery")
                self.assertIn("Kisan Credit Card", r_hi_schemes["reply_text"])

                # 4. Switch to English and test remaining intents
                update_portal_language_endpoint(
                    ConversationLanguageRequest(language="en"), current_user=user, db=db
                )
                r_elig = send_portal_message_endpoint(
                    ConversationMessageRequest(message_text="Am I eligible?"),
                    current_user=user,
                    db=db,
                )
                self.assertEqual(r_elig["intent"], "eligibility_check")
                self.assertIn("manual_verification", r_elig["reply_text"])

                r_docs = send_portal_message_endpoint(
                    ConversationMessageRequest(message_text="Which documents do I need?"),
                    current_user=user,
                    db=db,
                )
                self.assertEqual(r_docs["intent"], "document_readiness")
                self.assertIn("Kisan Credit Card", r_docs["reply_text"])

                r_plan = send_portal_message_endpoint(
                    ConversationMessageRequest(message_text="How do I apply?"),
                    current_user=user,
                    db=db,
                )
                self.assertEqual(r_plan["intent"], "application_assistance")
                self.assertIn("does not submit applications", r_plan["reply_text"])

                r_track = send_portal_message_endpoint(
                    ConversationMessageRequest(message_text="Track my application"),
                    current_user=user,
                    db=db,
                )
                self.assertEqual(r_track["intent"], "application_tracking")
                self.assertIn("self_reported", r_track["reply_text"])

                history = get_portal_history_endpoint(limit=50, current_user=user, db=db)
                self.assertGreaterEqual(len(history.messages), 10)

            # Non-farmer roles are denied portal conversation access
            officer = create_staff_or_admin_user(
                db, "conv_officer", "OfficerPass123!", role="department_officer", full_name="Officer"
            )
            dep = send_portal_message_endpoint.__annotations__
            self.assertIsNotNone(dep)
            from app.routers.conversations import router as conv_router

            for route in conv_router.routes:
                checker = route.dependant.dependencies[0].call
                with self.assertRaises(HTTPException) as ctx:
                    checker(current_user=officer)
                self.assertEqual(ctx.exception.status_code, 403)

    def test_whatsapp_inbound_identity_dedup_synthetic_rejection_and_status_compat(self) -> None:
        with self.session_factory() as db:
            _, farmer, _ = self._seed_farmer_and_scheme(db, username="conv_wa", is_synthetic=False)
            _, syn_farmer, _ = self._seed_farmer_and_scheme(
                db, username="conv_syn", is_synthetic=True
            )
            pref = update_farmer_whatsapp_preferences(
                db,
                farmer.id,
                whatsapp_number="+919876543210",
                whatsapp_opt_in=True,
                notifications_enabled=True,
            )
            pref.whatsapp_number_verified = True
            db.commit()

            provider = _RecordingTextProvider()

            # 1. Unknown number receives safe unlinked response without leaking PII
            unknown_payload = {
                "object": "whatsapp_business_account",
                "entry": [
                    {
                        "changes": [
                            {
                                "value": {
                                    "messages": [
                                        {
                                            "from": "919999999999",
                                            "id": "wamid.in.unknown",
                                            "timestamp": "1734451000",
                                            "type": "text",
                                            "text": {"body": "Track my application"},
                                        }
                                    ]
                                }
                            }
                        ]
                    }
                ],
            }
            res_unk = process_webhook_payload(db, unknown_payload, provider=provider)
            self.assertEqual(res_unk["inbound_messages_processed"], 1)
            self.assertNotIn("KS-TRK-", provider.text_replies[-1]["body"])

            # 2. Explicit test contact mapping rejected for synthetic farmer, accepted for real farmer
            with patch.dict(
                os.environ,
                {
                    "KRISHISETU_WHATSAPP_TEST_PHONE": "+919111111111",
                    "KRISHISETU_WHATSAPP_TEST_FARMER_ID": str(syn_farmer.id),
                },
                clear=False,
            ):
                syn_payload = {
                    "object": "whatsapp_business_account",
                    "entry": [
                        {
                            "changes": [
                                {
                                    "value": {
                                        "messages": [
                                            {
                                                "from": "919111111111",
                                                "id": "wamid.in.syn",
                                                "timestamp": "1734451010",
                                                "type": "text",
                                                "text": {"body": "Show schemes"},
                                            }
                                        ]
                                    }
                                }
                            ]
                        }
                    ],
                }
                process_webhook_payload(db, syn_payload, provider=provider)
                self.assertIn("not linked", provider.text_replies[-1]["body"])

            with patch.dict(
                os.environ,
                {
                    "KRISHISETU_WHATSAPP_TEST_PHONE": "+919111111111",
                    "KRISHISETU_WHATSAPP_TEST_FARMER_ID": str(farmer.id),
                },
                clear=False,
            ):
                test_payload = {
                    "object": "whatsapp_business_account",
                    "entry": [
                        {
                            "changes": [
                                {
                                    "value": {
                                        "messages": [
                                            {
                                                "from": "919111111111",
                                                "id": "wamid.in.test1",
                                                "timestamp": "1734451020",
                                                "type": "text",
                                                "text": {"body": "English"},
                                            }
                                        ]
                                    }
                                }
                            ]
                        }
                    ],
                }
                res_test = process_webhook_payload(db, test_payload, provider=provider)
                self.assertEqual(res_test["inbound_messages_processed"], 1)
                self.assertTrue(provider.text_replies[-1]["session"])
                self.assertIn("English", provider.text_replies[-1]["body"])

                # Duplicate inbound message ID is skipped
                res_dup = process_webhook_payload(db, test_payload, provider=provider)
                self.assertEqual(res_dup["duplicate_events"], 1)
                self.assertEqual(res_dup["inbound_messages_processed"], 0)

            # 3. Webhook signature validation + delivery status compatibility
            delivery = WhatsAppDelivery(
                farmer_id=farmer.id,
                idempotency_key="conv-status-compat",
                recipient_number="+919876543210",
                provider_message_id="wamid.out.1",
                delivery_status="sent",
            )
            db.add(delivery)
            db.commit()

            status_body = json.dumps(
                {
                    "object": "whatsapp_business_account",
                    "entry": [
                        {
                            "changes": [
                                {
                                    "value": {
                                        "statuses": [
                                            {
                                                "id": "wamid.out.1",
                                                "status": "delivered",
                                                "timestamp": "1734452000",
                                            }
                                        ]
                                    }
                                }
                            ]
                        }
                    ],
                }
            ).encode("utf-8")
            with patch.dict(
                os.environ,
                {"KRISHISETU_WHATSAPP_APP_SECRET": "conv_secret"},
                clear=False,
            ):
                with self.assertRaises(HTTPException) as bad_sig:
                    asyncio.run(
                        receive_whatsapp_webhook_endpoint(
                            _FakeRequest(status_body, {"X-Hub-Signature-256": "sha256=bad"}),
                            db=db,
                        )
                    )
                self.assertEqual(bad_sig.exception.status_code, 403)

                sig = "sha256=" + hmac.new(b"conv_secret", status_body, hashlib.sha256).hexdigest()
                ok_res = asyncio.run(
                    receive_whatsapp_webhook_endpoint(
                        _FakeRequest(status_body, {"X-Hub-Signature-256": sig}),
                        db=db,
                    )
                )
                self.assertEqual(ok_res["updated_deliveries"], 1)
                db.refresh(delivery)
                self.assertEqual(delivery.delivery_status, "delivered")

    def test_hindi_and_kannada_scheme_queries_use_groq_with_user_agent(self) -> None:
        from app.services.groq_provider import GroqConfig, call_groq_chat

        class _FakeGroqHTTP:
            def __init__(self, text: str) -> None:
                self._raw = json.dumps({"choices": [{"message": {"content": text}}]}).encode("utf-8")

            def read(self) -> bytes:
                return self._raw

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb) -> None:
                return None

        captured_headers: list[dict] = []

        def _fake_urlopen(req, timeout=None):
            captured_headers.append(dict(req.header_items()))
            body = json.loads(req.data.decode("utf-8"))
            sys_prompt = body["messages"][0]["content"]
            if "ಕನ್ನಡ" in sys_prompt:
                return _FakeGroqHTTP("ಕರ್ನಾಟಕದ ರೈತರಿಗೆ ಕೆಸಿಸಿ ಯೋಜನೆ ಲಭ್ಯವಿದೆ.")
            return _FakeGroqHTTP("किसानों के लिए केसीसी योजना उपलब्ध है।")

        cfg = GroqConfig(api_key="groq-test-key", model="openai/gpt-oss-20b")
        with patch("app.services.groq_provider.urlopen", side_effect=_fake_urlopen):
            direct = call_groq_chat(cfg, "Reply cleanly.", [{"role": "user", "parts": [{"text": "Hi"}]}])
        self.assertEqual(direct, "किसानों के लिए केसीसी योजना उपलब्ध है।")
        self.assertEqual(captured_headers[0].get("User-agent"), "KrishiSetu/1.0")

        with self.session_factory() as db:
            user, _, _ = self._seed_farmer_and_scheme(db, username="conv_ai_lang")
            with patch.dict(os.environ, {"KRISHISETU_GROQ_API_KEY": "groq-test-key"}, clear=False):
                with patch("app.services.groq_provider.urlopen", side_effect=_fake_urlopen):
                    update_portal_language_endpoint(
                        ConversationLanguageRequest(language="kn"), current_user=user, db=db
                    )
                    kn_res = send_portal_message_endpoint(
                        ConversationMessageRequest(message_text="ರೈತರಿಗೆ ಯಾವ ಯೋಜನೆಗಳಿವೆ?"),
                        current_user=user,
                        db=db,
                    )
                    self.assertIn("ಕೆಸಿಸಿ", kn_res["reply_text"])
                    self.assertEqual(kn_res["metadata"]["response_model"], "openai/gpt-oss-20b")

                    update_portal_language_endpoint(
                        ConversationLanguageRequest(language="hi"), current_user=user, db=db
                    )
                    hi_res = send_portal_message_endpoint(
                        ConversationMessageRequest(message_text="किसान योजना बताएं"),
                        current_user=user,
                        db=db,
                    )
                    self.assertIn("केसीसी", hi_res["reply_text"])
                    self.assertEqual(hi_res["metadata"]["response_model"], "openai/gpt-oss-20b")


if __name__ == "__main__":
    unittest.main()
