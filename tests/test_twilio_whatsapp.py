import asyncio
import base64
from datetime import datetime, timezone
import json
import os
import unittest
from unittest.mock import patch
from urllib import parse as urllib_parse

from fastapi import HTTPException
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.models import ConversationMessage, Farmer, Scheme
from app.routers.whatsapp import receive_twilio_whatsapp_webhook_endpoint
from app.services.auth_service import register_farmer_account
from app.services.twilio_whatsapp_service import (
    TwilioConfig,
    TwilioConfigurationError,
    compute_twilio_signature,
    normalize_twilio_whatsapp_number,
    send_twilio_whatsapp_message,
)
from app.services.whatsapp_service import update_farmer_whatsapp_preferences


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


class _FakeTwilioRequest:
    def __init__(self, body_bytes: bytes, headers: dict[str, str], path: str = "/api/whatsapp/twilio/webhook") -> None:
        self._body = body_bytes
        self.headers = headers
        self.url = type(
            "URL",
            (),
            {"scheme": "http", "netloc": "localhost:8000", "path": path, "query": ""},
        )()

    async def body(self) -> bytes:
        return self._body


class _FakeTwilioHTTPResponse:
    def __init__(self, sid: str = "SM12345") -> None:
        self._raw = json.dumps({"sid": sid, "status": "queued"}).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *_args) -> None:
        return None


class TestTwilioWhatsApp(unittest.TestCase):
    def setUp(self) -> None:
        self.session_factory = _create_in_memory_session_factory()

    def _seed_farmer_and_scheme(self, db, username: str = "tw_f", is_synthetic: bool = False):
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
                benefits={},
                description="KCC",
                eligibility_summary="Cultivable land",
                required_documents=[],
                operational_status="active",
                state="All India",
                applicable_districts=[],
                last_verified_at=now,
                is_active=True,
                is_synthetic=False,
            )
            db.add(scheme)
        db.commit()
        db.refresh(farmer)
        return farmer

    def test_number_normalization_and_outbound_basic_auth(self) -> None:
        self.assertEqual(normalize_twilio_whatsapp_number("whatsapp:+91 98765-43210"), "+919876543210")
        self.assertEqual(normalize_twilio_whatsapp_number("919876543210"), "+919876543210")

        with self.assertRaises(TwilioConfigurationError):
            send_twilio_whatsapp_message(
                "+919876543210",
                "Hello",
                config=TwilioConfig("", "", "", "", 10.0),
            )

        cfg = TwilioConfig("AC123", "tok456", "whatsapp:+14155238886", "", 10.0)
        with patch(
            "app.services.twilio_whatsapp_service.urllib_request.urlopen",
            return_value=_FakeTwilioHTTPResponse("SM999"),
        ) as mock_open:
            res = send_twilio_whatsapp_message("+919876543210", "Test reply", config=cfg)
            self.assertEqual(res["provider_message_id"], "SM999")
            req = mock_open.call_args[0][0]
            expected_auth = "Basic " + base64.b64encode(b"AC123:tok456").decode("ascii")
            self.assertEqual(req.headers["Authorization"], expected_auth)
            self.assertIn("To=whatsapp%3A%2B919876543210", req.data.decode("utf-8"))

    def test_webhook_signature_dedup_unknown_and_verified_conversation(self) -> None:
        auth_token = "twilio_test_auth_token"
        external_url = "https://demo.ngrok.io/api/whatsapp/twilio/webhook"

        with self.session_factory() as db:
            farmer = self._seed_farmer_and_scheme(db, username="tw_verified", is_synthetic=False)
            syn_farmer = self._seed_farmer_and_scheme(db, username="tw_syn", is_synthetic=True)

            pref = update_farmer_whatsapp_preferences(
                db,
                farmer.id,
                whatsapp_number="+919876543210",
                whatsapp_opt_in=True,
                notifications_enabled=True,
            )
            pref.whatsapp_number_verified = True
            db.commit()

            with patch.dict(
                os.environ,
                {
                    "KRISHISETU_TWILIO_ACCOUNT_SID": "AC123",
                    "KRISHISETU_TWILIO_AUTH_TOKEN": auth_token,
                    "KRISHISETU_TWILIO_WHATSAPP_FROM": "whatsapp:+14155238886",
                },
                clear=False,
            ):
                # 1. Invalid signature rejected
                params = {
                    "MessageSid": "SM_BAD_SIG",
                    "From": "whatsapp:+919876543210",
                    "To": "whatsapp:+14155238886",
                    "Body": "Hi",
                    "NumMedia": "0",
                }
                raw = urllib_parse.urlencode(params).encode("utf-8")
                req_bad = _FakeTwilioRequest(
                    raw,
                    {
                        "X-Forwarded-Proto": "https",
                        "X-Forwarded-Host": "demo.ngrok.io",
                        "X-Twilio-Signature": "bad_sig",
                    },
                )
                with self.assertRaises(HTTPException) as ctx:
                    asyncio.run(receive_twilio_whatsapp_webhook_endpoint(req_bad, db=db))
                self.assertEqual(ctx.exception.status_code, 403)

                # 2. Valid signature for verified farmer -> language prompt, then English, then schemes
                with patch(
                    "app.routers.whatsapp.send_twilio_whatsapp_message"
                ) as mock_send:
                    for sid, body_txt in (
                        ("SM_MSG_1", "Hi"),
                        ("SM_MSG_2", "English"),
                        ("SM_MSG_3", "Show schemes"),
                    ):
                        p = {
                            "MessageSid": sid,
                            "From": "whatsapp:+919876543210",
                            "To": "whatsapp:+14155238886",
                            "Body": body_txt,
                            "NumMedia": "0",
                        }
                        sig = compute_twilio_signature(external_url, p, auth_token)
                        req_ok = _FakeTwilioRequest(
                            urllib_parse.urlencode(p).encode("utf-8"),
                            {
                                "X-Forwarded-Proto": "https",
                                "X-Forwarded-Host": "demo.ngrok.io",
                                "X-Twilio-Signature": sig,
                            },
                        )
                        resp = asyncio.run(receive_twilio_whatsapp_webhook_endpoint(req_ok, db=db))
                        self.assertEqual(resp.status_code, 200)
                        self.assertEqual(resp.body, b"<Response/>")

                    self.assertEqual(mock_send.call_count, 3)
                    self.assertIn("Kisan Credit Card", mock_send.call_args_list[-1].kwargs["body_text"])

                    # Duplicate MessageSid does not send another reply
                    p_dup = {
                        "MessageSid": "SM_MSG_3",
                        "From": "whatsapp:+919876543210",
                        "To": "whatsapp:+14155238886",
                        "Body": "Show schemes",
                        "NumMedia": "0",
                    }
                    sig_dup = compute_twilio_signature(external_url, p_dup, auth_token)
                    req_dup = _FakeTwilioRequest(
                        urllib_parse.urlencode(p_dup).encode("utf-8"),
                        {
                            "X-Forwarded-Proto": "https",
                            "X-Forwarded-Host": "demo.ngrok.io",
                            "X-Twilio-Signature": sig_dup,
                        },
                    )
                    asyncio.run(receive_twilio_whatsapp_webhook_endpoint(req_dup, db=db))
                    self.assertEqual(mock_send.call_count, 3)

                    # Unknown sender gets generic linking message
                    p_unk = {
                        "MessageSid": "SM_UNK_1",
                        "From": "whatsapp:+919999999999",
                        "To": "whatsapp:+14155238886",
                        "Body": "Show schemes",
                        "NumMedia": "0",
                    }
                    sig_unk = compute_twilio_signature(external_url, p_unk, auth_token)
                    req_unk = _FakeTwilioRequest(
                        urllib_parse.urlencode(p_unk).encode("utf-8"),
                        {
                            "X-Forwarded-Proto": "https",
                            "X-Forwarded-Host": "demo.ngrok.io",
                            "X-Twilio-Signature": sig_unk,
                        },
                    )
                    asyncio.run(receive_twilio_whatsapp_webhook_endpoint(req_unk, db=db))
                    self.assertIn("not linked", mock_send.call_args_list[-1].kwargs["body_text"])

                    # Synthetic farmer rejected even with test-contact mapping
                    with patch.dict(
                        os.environ,
                        {
                            "KRISHISETU_WHATSAPP_TEST_PHONE": "+919222222222",
                            "KRISHISETU_WHATSAPP_TEST_FARMER_ID": str(syn_farmer.id),
                        },
                        clear=False,
                    ):
                        p_syn = {
                            "MessageSid": "SM_SYN_1",
                            "From": "whatsapp:+919222222222",
                            "To": "whatsapp:+14155238886",
                            "Body": "Show schemes",
                            "NumMedia": "0",
                        }
                        sig_syn = compute_twilio_signature(external_url, p_syn, auth_token)
                        req_syn = _FakeTwilioRequest(
                            urllib_parse.urlencode(p_syn).encode("utf-8"),
                            {
                                "X-Forwarded-Proto": "https",
                                "X-Forwarded-Host": "demo.ngrok.io",
                                "X-Twilio-Signature": sig_syn,
                            },
                        )
                        asyncio.run(receive_twilio_whatsapp_webhook_endpoint(req_syn, db=db))
                        self.assertIn("not linked", mock_send.call_args_list[-1].kwargs["body_text"])

                # Conversation history preserved even if outbound Twilio send fails
                with patch(
                    "app.routers.whatsapp.send_twilio_whatsapp_message",
                    side_effect=TwilioConfigurationError("Missing creds"),
                ):
                    before_msgs = db.scalar(select(func.count(ConversationMessage.id)))
                    p_fail = {
                        "MessageSid": "SM_MSG_FAIL",
                        "From": "whatsapp:+919876543210",
                        "To": "whatsapp:+14155238886",
                        "Body": "Am I eligible?",
                        "NumMedia": "0",
                    }
                    sig_fail = compute_twilio_signature(external_url, p_fail, auth_token)
                    req_fail = _FakeTwilioRequest(
                        urllib_parse.urlencode(p_fail).encode("utf-8"),
                        {
                            "X-Forwarded-Proto": "https",
                            "X-Forwarded-Host": "demo.ngrok.io",
                            "X-Twilio-Signature": sig_fail,
                        },
                    )
                    resp_fail = asyncio.run(receive_twilio_whatsapp_webhook_endpoint(req_fail, db=db))
                    self.assertEqual(resp_fail.status_code, 200)
                    after_msgs = db.scalar(select(func.count(ConversationMessage.id)))
                    self.assertEqual(after_msgs, before_msgs + 2)


if __name__ == "__main__":
    unittest.main()
