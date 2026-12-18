import asyncio
import base64
import json
import unittest
from unittest.mock import patch

from fastapi import HTTPException
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.dependencies.auth import require_roles
from app.models import ConversationMessage, ConversationSession, Farmer
from app.routers.conversations import (
    ConversationLanguageRequest,
    ConversationMessageRequest,
    TextToSpeechRequest,
    _stt_rate_limiter,
    _tts_rate_limiter,
    clear_portal_history_endpoint,
    get_portal_history_endpoint,
    get_speech_config_endpoint,
    send_portal_message_endpoint,
    text_to_speech_endpoint,
    update_portal_language_endpoint,
)
from app.services.auth_service import create_staff_or_admin_user, register_farmer_account
from app.services.conversation_service import get_or_create_conversation_session, handle_incoming_message
from app.services.speech_service import (
    SpeechConfig,
    SpeechConfigurationError,
    SpeechProviderError,
    get_sanitized_speech_status,
    synthesize_speech,
    synthesize_speech_with_gemini,
    synthesize_speech_with_groq,
    synthesize_speech_with_sarvam,
    transcribe_audio_with_gemini,
    transcribe_audio_with_groq,
    transcribe_audio_with_sarvam,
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


class _FakeHttpResponse:
    def __init__(self, payload: dict) -> None:
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None


def _sarvam_test_config(api_key: str = "test-secret-key", max_audio_bytes: int = 1024 * 1024) -> SpeechConfig:
    return SpeechConfig(
        provider="sarvam",
        sarvam_api_key=api_key,
        stt_model="saaras:v4",
        tts_model="bulbul:v4-flash",
        speaker_en="simran_en_customer",
        speaker_kn="shubh_enhi_ads",
        speaker_hi="ishita_hi_devotional",
        max_audio_bytes=max_audio_bytes,
        timeout_seconds=10.0,
    )


class TestSpeechService(unittest.TestCase):
    def test_sanitized_speech_status_never_exposes_api_key(self) -> None:
        cfg = _sarvam_test_config(api_key="super-secret-value-123")
        status_payload = get_sanitized_speech_status(cfg)
        self.assertEqual(status_payload["provider"], "sarvam")
        self.assertTrue(status_payload["sarvam_configured"])
        self.assertNotIn("super-secret-value-123", json.dumps(status_payload))

    def test_transcribe_audio_with_sarvam_mocked_and_validations(self) -> None:
        cfg = _sarvam_test_config()
        captured_urls: list[str] = []

        def _fake_urlopen(req, timeout=None):
            captured_urls.append(req.full_url)
            self.assertEqual(req.get_header("Api-subscription-key"), "test-secret-key")
            return _FakeHttpResponse({"transcript": "ನನ್ನ ಯೋಜನೆಗಳನ್ನು ತೋರಿಸಿ"})

        with patch("app.services.speech_service.urllib_request.urlopen", side_effect=_fake_urlopen):
            res = transcribe_audio_with_sarvam(
                audio_bytes=b"OggS-fake-audio-payload",
                content_type="audio/webm;codecs=opus",
                language="kn",
                config=cfg,
            )

        self.assertEqual(captured_urls, ["https://api.sarvam.ai/speech-to-text"])
        self.assertEqual(res["transcript"], "ನನ್ನ ಯೋಜನೆಗಳನ್ನು ತೋರಿಸಿ")
        self.assertEqual(res["language_code"], "kn-IN")

        with self.assertRaises(SpeechConfigurationError):
            transcribe_audio_with_sarvam(b"abc", "audio/webm", "en", config=_sarvam_test_config(api_key=""))
        with self.assertRaises(SpeechConfigurationError):
            transcribe_audio_with_sarvam(b"", "audio/webm", "en", config=cfg)
        with self.assertRaises(SpeechConfigurationError):
            transcribe_audio_with_sarvam(b"abc", "application/pdf", "en", config=cfg)
        with self.assertRaises(SpeechConfigurationError):
            transcribe_audio_with_sarvam(b"x" * 2048, "audio/webm", "en", config=_sarvam_test_config(max_audio_bytes=512))

    def test_synthesize_speech_with_sarvam_chunking_and_validation(self) -> None:
        cfg = _sarvam_test_config()
        sample_b64 = base64.b64encode(b"ID3-fake-mp3-data").decode("ascii")
        calls: list[dict] = []

        def _fake_urlopen(req, timeout=None):
            calls.append(json.loads(req.data.decode("utf-8")))
            return _FakeHttpResponse({"audios": [sample_b64]})

        long_text = " ".join(["यह एक परीक्षण वाक्य है।"] * 35)
        with patch("app.services.speech_service.urllib_request.urlopen", side_effect=_fake_urlopen):
            res = synthesize_speech_with_sarvam(text=long_text, language="hi", config=cfg)

        self.assertGreater(len(calls), 1)
        self.assertEqual(calls[0]["language_code"], "hi-IN")
        self.assertEqual(calls[0]["speaker"], "ishita_hi_devotional")
        self.assertEqual(calls[0]["model"], "bulbul:v4-flash")
        self.assertEqual(res["audio_chunks"], [sample_b64] * len(calls))

        with self.assertRaises(SpeechConfigurationError):
            synthesize_speech_with_sarvam("hello", "en", config=_sarvam_test_config(api_key=""))

        with patch(
            "app.services.speech_service.urllib_request.urlopen",
            return_value=_FakeHttpResponse({"audios": ["not-valid-base64!!!"]}),
        ):
            with self.assertRaises(SpeechProviderError):
                synthesize_speech_with_sarvam("hello", "en", config=cfg)

    def test_gemini_stt_and_tts_mocked(self) -> None:
        cfg = SpeechConfig(
            provider="gemini",
            gemini_api_key="gemini-secret-test-key",
            gemini_stt_model="gemini-4-hydrogen",
            gemini_tts_model="gemini-3.8-flash-tts",
            gemini_api_version="v1beta",
            gemini_tts_voice="Kore",
            max_audio_bytes=8 * 1024 * 1024,
            timeout_seconds=30.0,
        )
        status_payload = get_sanitized_speech_status(cfg)
        self.assertEqual(status_payload["provider"], "gemini")
        self.assertTrue(status_payload["gemini_configured"])
        self.assertNotIn("gemini-secret-test-key", json.dumps(status_payload))

        def _fake_stt_urlopen(req, timeout=None):
            self.assertEqual(req.full_url, "https://generativelanguage.googleapis.com/v1beta/interactions")
            self.assertEqual(req.get_header("X-goog-api-key"), "gemini-secret-test-key")
            body = json.loads(req.data.decode("utf-8"))
            self.assertEqual(body["model"], "gemini-4-hydrogen")
            return _FakeHttpResponse(
                {
                    "steps": [
                        {
                            "type": "model_turn",
                            "content": [{"type": "text", "text": "ನಮಸ್ಕಾರ ರೈತರೇ"}],
                        }
                    ]
                }
            )

        with patch("app.services.speech_service.urllib_request.urlopen", side_effect=_fake_stt_urlopen):
            stt_res = transcribe_audio_with_gemini(b"OggS-audio", "audio/webm;codecs=opus", "kn", config=cfg)
        self.assertEqual(stt_res["provider"], "gemini")
        self.assertEqual(stt_res["transcript"], "ನಮಸ್ಕಾರ ರೈತರೇ")
        self.assertEqual(stt_res["language_code"], "kn-IN")

        pcm_b64 = base64.b64encode(b"\x00\x01" * 100).decode("ascii")

        def _fake_tts_urlopen(req, timeout=None):
            body = json.loads(req.data.decode("utf-8"))
            self.assertEqual(body["model"], "gemini-3.8-flash-tts")
            return _FakeHttpResponse(
                {
                    "steps": [
                        {
                            "type": "model_turn",
                            "content": [{"type": "audio", "mime_type": "audio/l16", "data": pcm_b64}],
                        }
                    ]
                }
            )

        with patch("app.services.speech_service.urllib_request.urlopen", side_effect=_fake_tts_urlopen):
            tts_res = synthesize_speech_with_gemini("ನಮಸ್ಕಾರ ರೈತರೇ", "kn", config=cfg)
        self.assertEqual(tts_res["provider"], "gemini")
        self.assertEqual(tts_res["mime_type"], "audio/wav")
        self.assertEqual(len(tts_res["audio_chunks"]), 1)
        wav_bytes = base64.b64decode(tts_res["audio_chunks"][0])
        self.assertTrue(wav_bytes.startswith(b"RIFF"))

    def test_groq_stt_sends_user_agent_and_tts_handles_terms_required(self) -> None:
        import io
        from urllib import error as urllib_error

        cfg = SpeechConfig(
            provider="groq",
            groq_api_key="groq-secret-test-key",
            groq_stt_model="whisper-large-v3-turbo",
            groq_tts_model="canopylabs/orpheus-v1-english",
            groq_tts_voice="troy",
            max_audio_bytes=8 * 1024 * 1024,
            timeout_seconds=15.0,
        )

        def _fake_groq_stt(req, timeout=None):
            self.assertEqual(req.full_url, "https://api.groq.com/openai/v1/audio/transcriptions")
            self.assertEqual(req.get_header("User-agent"), "KrishiSetu/1.0")
            self.assertEqual(req.get_header("Authorization"), "Bearer groq-secret-test-key")
            return _FakeHttpResponse({"text": "Show Karnataka farmer schemes"})

        with patch("app.services.speech_service.urllib_request.urlopen", side_effect=_fake_groq_stt):
            res = transcribe_audio_with_groq(b"OggS-audio", "audio/webm;codecs=opus", "en", config=cfg)
        self.assertEqual(res["provider"], "groq")
        self.assertEqual(res["transcript"], "Show Karnataka farmer schemes")

        err_payload = json.dumps({"error": {"code": "model_terms_required", "message": "terms"}}).encode("utf-8")
        http_400 = urllib_error.HTTPError(
            "https://api.groq.com/openai/v1/audio/speech",
            400,
            "Bad Request",
            hdrs=None,
            fp=io.BytesIO(err_payload),
        )
        with patch("app.services.speech_service.urllib_request.urlopen", side_effect=http_400):
            with self.assertRaises(SpeechProviderError) as ctx:
                synthesize_speech_with_groq("Hello farmer", "en", config=cfg)
        self.assertEqual(ctx.exception.error_code, "groq_model_terms_required")

    def test_synthesize_speech_groq_routes_hindi_kannada_and_english_fallback_to_edge(self) -> None:
        cfg = SpeechConfig(
            provider="groq",
            groq_api_key="groq-secret-test-key",
            groq_stt_model="whisper-large-v3-turbo",
            groq_tts_model="canopylabs/orpheus-v1-english",
            groq_tts_voice="troy",
        )
        sample_mp3 = b"ID3-neural-mp3-audio"

        async def _fake_edge_chunk(text: str, voice: str) -> bytes:
            return f"{voice}:{text[:10]}".encode("utf-8") + sample_mp3

        with patch("app.services.speech_service._synthesize_edge_chunk_async", side_effect=_fake_edge_chunk):
            kn_res = synthesize_speech("ನಮಸ್ಕಾರ ರೈತರೇ", "kn", config=cfg)
            hi_res = synthesize_speech("नमस्ते किसान भाइयों", "hi", config=cfg)

            self.assertEqual(kn_res["provider"], "edge")
            self.assertEqual(kn_res["model"], "kn-IN-SapnaNeural")
            self.assertEqual(kn_res["mime_type"], "audio/mpeg")
            self.assertEqual(hi_res["provider"], "edge")
            self.assertEqual(hi_res["model"], "hi-IN-SwaraNeural")
            self.assertEqual(hi_res["mime_type"], "audio/mpeg")

            with patch(
                "app.services.speech_service.synthesize_speech_with_groq",
                side_effect=SpeechProviderError("terms", status_code=400, error_code="groq_model_terms_required"),
            ):
                en_res = synthesize_speech("Welcome to KrishiSetu", "en", config=cfg)
                self.assertEqual(en_res["provider"], "edge")
                self.assertEqual(en_res["model"], "en-IN-NeerjaNeural")


class TestClearChatAndSpeechEndpoints(unittest.TestCase):
    def setUp(self) -> None:
        self.SessionLocal = _create_in_memory_session_factory()
        _stt_rate_limiter._events.clear()
        _tts_rate_limiter._events.clear()

    def test_clear_portal_history_preserves_language_profile_other_channels_and_other_farmers(self) -> None:
        with self.SessionLocal() as db:
            user_a = register_farmer_account(
                db,
                username="farmer_clear_a",
                password="StrongPassword123!",
                full_name="Farmer A",
                district="Mandya",
            )
            user_b = register_farmer_account(
                db,
                username="farmer_clear_b",
                password="StrongPassword123!",
                full_name="Farmer B",
                district="Mysuru",
            )

            update_portal_language_endpoint(
                ConversationLanguageRequest(language="kn"),
                current_user=user_a,
                db=db,
            )
            send_portal_message_endpoint(
                ConversationMessageRequest(message_text="Show schemes"),
                current_user=user_a,
                db=db,
            )
            send_portal_message_endpoint(
                ConversationMessageRequest(message_text="Show schemes"),
                current_user=user_b,
                db=db,
            )

            farmer_a = db.scalar(select(Farmer).where(Farmer.id == user_a.farmer_id))
            wa_session = get_or_create_conversation_session(db, channel="whatsapp", farmer_id=farmer_a.id)
            handle_incoming_message(db, channel="whatsapp", farmer=farmer_a, message_text="hello")

            cleared = clear_portal_history_endpoint(current_user=user_a, db=db)
            self.assertEqual(cleared["preferred_language"], "kn")
            self.assertTrue(cleared["language_selected"])
            self.assertGreaterEqual(cleared["deleted_messages"], 2)

            history_a = get_portal_history_endpoint(limit=50, current_user=user_a, db=db)
            self.assertEqual(history_a.messages, [])
            self.assertEqual(history_a.preferred_language, "kn")

            history_b = get_portal_history_endpoint(limit=50, current_user=user_b, db=db)
            self.assertGreaterEqual(len(history_b.messages), 2)

            wa_msgs = db.scalars(
                select(ConversationMessage).where(ConversationMessage.session_id == wa_session.id)
            ).all()
            self.assertGreaterEqual(len(wa_msgs), 2)

            refreshed_farmer_a = db.scalar(select(Farmer).where(Farmer.id == farmer_a.id))
            self.assertEqual(refreshed_farmer_a.full_name, "Farmer A")

    def test_speech_endpoints_rate_limiting_and_rbac(self) -> None:
        with self.SessionLocal() as db:
            farmer_user = register_farmer_account(
                db,
                username="farmer_voice_1",
                password="StrongPassword123!",
                full_name="Voice Farmer",
                district="Hassan",
            )
            officer_user = create_staff_or_admin_user(
                db,
                username="officer_voice",
                password="StrongPassword123!",
                full_name="Officer Voice",
                role="department_officer",
            )

            status_res = get_speech_config_endpoint(current_user=farmer_user, db=db)
            self.assertIn(status_res["provider"], {"browser", "sarvam", "groq", "gemini"})

            _tts_rate_limiter.clear_all()
            for _ in range(30):
                self.assertTrue(_tts_rate_limiter.check_and_record(f"tts:{farmer_user.id}"))
            with self.assertRaises(HTTPException) as ctx:
                text_to_speech_endpoint(
                    TextToSpeechRequest(text="Hello farmer", language="en"),
                    current_user=farmer_user,
                    db=db,
                )
            self.assertEqual(ctx.exception.status_code, 429)

            farmer_checker = require_roles("farmer")
            with self.assertRaises(HTTPException) as forbidden_ctx:
                farmer_checker(current_user=officer_user)
            self.assertEqual(forbidden_ctx.exception.status_code, 403)
