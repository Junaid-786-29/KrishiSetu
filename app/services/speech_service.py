import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
import io
import json
import os
import re
import socket
from typing import Any
from urllib import error as urllib_error
from urllib import request as urllib_request
import uuid
import wave

SPEECH_LOCALE_MAP: dict[str, str] = {
    "en": "en-IN",
    "kn": "kn-IN",
    "hi": "hi-IN",
}

ALLOWED_AUDIO_MIME_TYPES = frozenset(
    {
        "audio/webm",
        "audio/ogg",
        "audio/wav",
        "audio/x-wav",
        "audio/mp4",
        "audio/mpeg",
        "audio/mp3",
        "audio/aac",
        "audio/flac",
    }
)

MIME_EXTENSION_MAP: dict[str, str] = {
    "audio/webm": "webm",
    "audio/ogg": "ogg",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/mp4": "mp4",
    "audio/mpeg": "mp3",
    "audio/mp3": "mp3",
    "audio/aac": "aac",
    "audio/flac": "flac",
}

MAX_TTS_CHUNK_CHARS = 450
GEMINI_MAX_AUDIO_BYTES = 8 * 1024 * 1024
GEMINI_MAX_RECORD_SECONDS = 30
GEMINI_TRANSCRIBE_PROMPT = (
    "Transcribe the speech verbatim in the original language. "
    "Preserve Kannada, Hindi or English in its native script. "
    "Do not translate, summarize or answer the question. "
    "Return only the recognized spoken words."
)


class SpeechConfigurationError(ValueError):
    def __init__(self, message: str, error_code: str = "speech_config_error") -> None:
        super().__init__(message)
        self.error_code = error_code


class SpeechProviderError(RuntimeError):
    def __init__(self, message: str, status_code: int = 502, error_code: str = "speech_error") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code


@dataclass(frozen=True)
class SpeechConfig:
    provider: str
    sarvam_api_key: str = ""
    stt_model: str = "saaras:v4"
    tts_model: str = "bulbul:v4-flash"
    speaker_en: str = "simran_en_customer"
    speaker_kn: str = "shubh_enhi_ads"
    speaker_hi: str = "ishita_hi_devotional"
    max_audio_bytes: int = GEMINI_MAX_AUDIO_BYTES
    timeout_seconds: float = 15.0
    gemini_api_key: str = ""
    gemini_stt_model: str = "gemini-4-hydrogen"
    gemini_tts_model: str = "gemini-3.8-flash-tts"
    gemini_api_version: str = "v1beta"
    gemini_tts_voice: str = "Kore"
    groq_api_key: str = ""
    groq_stt_model: str = "whisper-large-v3-turbo"
    groq_tts_model: str = "canopylabs/orpheus-v1-english"
    groq_tts_voice: str = "troy"
    edge_voice_en: str = "en-IN-NeerjaNeural"
    edge_voice_kn: str = "kn-IN-SapnaNeural"
    edge_voice_hi: str = "hi-IN-SwaraNeural"


def get_speech_config() -> SpeechConfig:
    raw_provider = (
        os.getenv("KRISHISETU_VOICE_PROVIDER")
        or os.getenv("KRISHISETU_SPEECH_PROVIDER")
        or "groq"
    ).strip().lower()
    if raw_provider not in {"browser", "sarvam", "groq", "gemini", "edge"}:
        raw_provider = "groq"

    gemini_key = os.getenv("KRISHISETU_AI_API_KEY", "").strip()
    groq_key = os.getenv("KRISHISETU_GROQ_API_KEY", "").strip()
    sarvam_key = os.getenv("KRISHISETU_SARVAM_API_KEY", "").strip()
    max_bytes_raw = (
        os.getenv("KRISHISETU_GEMINI_MAX_AUDIO_BYTES")
        or os.getenv("KRISHISETU_SARVAM_MAX_AUDIO_BYTES")
        or str(GEMINI_MAX_AUDIO_BYTES)
    )
    timeout_raw = (
        os.getenv("KRISHISETU_GROQ_TIMEOUT_SECONDS")
        or os.getenv("KRISHISETU_SARVAM_TIMEOUT_SECONDS")
        or "15"
    )

    return SpeechConfig(
        provider=raw_provider,
        sarvam_api_key=sarvam_key,
        stt_model=os.getenv("KRISHISETU_SARVAM_STT_MODEL", "saaras:v4").strip() or "saaras:v4",
        tts_model=os.getenv("KRISHISETU_SARVAM_TTS_MODEL", "bulbul:v4-flash").strip() or "bulbul:v4-flash",
        speaker_en=os.getenv("KRISHISETU_SARVAM_SPEAKER_EN", "simran_en_customer").strip() or "simran_en_customer",
        speaker_kn=os.getenv("KRISHISETU_SARVAM_SPEAKER_KN", "shubh_enhi_ads").strip() or "shubh_enhi_ads",
        speaker_hi=os.getenv("KRISHISETU_SARVAM_SPEAKER_HI", "ishita_hi_devotional").strip() or "ishita_hi_devotional",
        max_audio_bytes=max(65536, min(20 * 1024 * 1024, int(max_bytes_raw))),
        timeout_seconds=max(5.0, float(timeout_raw)),
        gemini_api_key=gemini_key,
        gemini_stt_model=os.getenv("KRISHISETU_GEMINI_STT_MODEL", "gemini-4-hydrogen").strip() or "gemini-4-hydrogen",
        gemini_tts_model=os.getenv("KRISHISETU_GEMINI_TTS_MODEL", "gemini-3.8-flash-tts").strip() or "gemini-3.8-flash-tts",
        gemini_api_version=os.getenv("KRISHISETU_GEMINI_API_VERSION", "v1beta").strip() or "v1beta",
        gemini_tts_voice=os.getenv("KRISHISETU_GEMINI_TTS_VOICE", "Kore").strip() or "Kore",
        groq_api_key=groq_key,
        groq_stt_model=os.getenv("KRISHISETU_GROQ_STT_MODEL", "whisper-large-v3-turbo").strip() or "whisper-large-v3-turbo",
        groq_tts_model=os.getenv("KRISHISETU_GROQ_TTS_MODEL", "canopylabs/orpheus-v1-english").strip() or "canopylabs/orpheus-v1-english",
        groq_tts_voice=os.getenv("KRISHISETU_GROQ_TTS_VOICE", "troy").strip() or "troy",
        edge_voice_en=os.getenv("KRISHISETU_EDGE_VOICE_EN", "en-IN-NeerjaNeural").strip() or "en-IN-NeerjaNeural",
        edge_voice_kn=os.getenv("KRISHISETU_EDGE_VOICE_KN", "kn-IN-SapnaNeural").strip() or "kn-IN-SapnaNeural",
        edge_voice_hi=os.getenv("KRISHISETU_EDGE_VOICE_HI", "hi-IN-SwaraNeural").strip() or "hi-IN-SwaraNeural",
    )


def get_sanitized_speech_status(cfg: SpeechConfig | None = None) -> dict[str, Any]:
    resolved = cfg or get_speech_config()
    return {
        "provider": resolved.provider,
        "groq_configured": bool(resolved.groq_api_key),
        "groq_stt_model": resolved.groq_stt_model if resolved.provider == "groq" else None,
        "groq_tts_model": resolved.groq_tts_model if resolved.provider == "groq" else None,
        "gemini_configured": bool(resolved.gemini_api_key),
        "sarvam_configured": bool(resolved.sarvam_api_key),
        "stt_model": resolved.groq_stt_model if resolved.provider == "groq" else (resolved.gemini_stt_model if resolved.provider == "gemini" else resolved.stt_model),
        "tts_model": resolved.groq_tts_model if resolved.provider == "groq" else (resolved.gemini_tts_model if resolved.provider == "gemini" else resolved.tts_model),
        "api_version": resolved.gemini_api_version,
        "max_audio_bytes": resolved.max_audio_bytes,
        "max_record_seconds": GEMINI_MAX_RECORD_SECONDS,
    }


def _normalize_mime_type(content_type: str | None) -> str:
    raw = (content_type or "audio/webm").split(";")[0].strip().lower()
    if raw not in ALLOWED_AUDIO_MIME_TYPES:
        raise SpeechConfigurationError(
            "Unsupported audio format. Please record using WebM, OGG, WAV, or MP4.",
            error_code="unsupported_audio_format",
        )
    return raw


def _resolve_locale(language: str | None) -> str:
    code = (language or "en").strip().lower()
    if code not in SPEECH_LOCALE_MAP:
        raise SpeechConfigurationError("Unsupported language for speech processing.", error_code="unsupported_language")
    return SPEECH_LOCALE_MAP[code]


def _redact_secret(text: str, secret: str) -> str:
    if not secret:
        return text
    return text.replace(secret, "[REDACTED]")


def _iter_gemini_nodes(obj: Any):
    if isinstance(obj, dict):
        yield obj
        for key in ("outputs", "steps", "content", "parts"):
            val = obj.get(key)
            if isinstance(val, list):
                for item in val:
                    yield from _iter_gemini_nodes(item)
    elif isinstance(obj, list):
        for item in obj:
            yield from _iter_gemini_nodes(item)


def _pcm16_to_wav(pcm_bytes: bytes, sample_rate: int = 24000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def _post_gemini_interaction(api_key: str, api_version: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
    url = f"https://generativelanguage.googleapis.com/{api_version}/interactions"
    req = urllib_request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={
            "x-goog-api-key": api_key,
            "Content-Type": "application/json",
            "User-Agent": "KrishiSetu/1.0",
        },
    )
    try:
        with urllib_request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw)
    except urllib_error.HTTPError as exc:
        body = _redact_secret(exc.read().decode("utf-8", errors="replace"), api_key).lower()
        if exc.code in {401, 403}:
            raise SpeechProviderError(
                "Gemini API authentication or permission failed.",
                status_code=502,
                error_code="gemini_auth_failed",
            ) from exc
        if exc.code == 404:
            raise SpeechProviderError(
                "Configured Gemini voice model or API version is unavailable.",
                status_code=502,
                error_code="gemini_model_unavailable",
            ) from exc
        if exc.code == 429:
            raise SpeechProviderError(
                "Gemini voice quota or rate limit exceeded. Please try again later or type your message.",
                status_code=429,
                error_code="gemini_quota_exceeded",
            ) from exc
        if exc.code == 503:
            raise SpeechProviderError(
                "Gemini voice model is temporarily busy. Please try again shortly.",
                status_code=503,
                error_code="gemini_model_unavailable",
            ) from exc
        if exc.code == 400 and ("audio" in body or "mime" in body):
            raise SpeechProviderError(
                "Unsupported or invalid audio recording format.",
                status_code=400,
                error_code="unsupported_audio_format",
            ) from exc
        raise SpeechProviderError(
            "Gemini voice service returned an error.",
            status_code=502,
            error_code="gemini_provider_error",
        ) from exc
    except urllib_error.URLError as exc:
        if isinstance(exc.reason, socket.timeout):
            raise SpeechProviderError(
                "Gemini voice request timed out. Please try again.",
                status_code=504,
                error_code="gemini_timeout",
            ) from exc
        raise SpeechProviderError(
            "Unable to reach Gemini voice service. Check your internet connection.",
            status_code=502,
            error_code="gemini_network_error",
        ) from exc
    except (TimeoutError, socket.timeout) as exc:
        raise SpeechProviderError(
            "Gemini voice request timed out. Please try again.",
            status_code=504,
            error_code="gemini_timeout",
        ) from exc
    except json.JSONDecodeError as exc:
        raise SpeechProviderError(
            "Gemini voice service returned a malformed response.",
            status_code=502,
            error_code="gemini_invalid_response",
        ) from exc


def transcribe_audio_with_gemini(
    audio_bytes: bytes,
    content_type: str | None,
    language: str | None,
    config: SpeechConfig | None = None,
) -> dict[str, Any]:
    resolved = config or get_speech_config()
    if not resolved.gemini_api_key:
        raise SpeechConfigurationError(
            "Gemini API key is missing in server configuration.",
            error_code="gemini_key_missing",
        )
    if not audio_bytes:
        raise SpeechConfigurationError(
            "Recorded audio is empty. Please speak clearly and try again.",
            error_code="empty_audio",
        )
    if len(audio_bytes) > resolved.max_audio_bytes:
        raise SpeechConfigurationError(
            "Recorded audio exceeds the 8 MB upload limit.",
            error_code="audio_too_large",
        )

    mime = _normalize_mime_type(content_type)
    locale = _resolve_locale(language)
    encoded_audio = base64.b64encode(audio_bytes).decode("ascii")
    payload = {
        "model": resolved.gemini_stt_model,
        "input": [
            {
                "type": "user_input",
                "content": [
                    {"type": "text", "text": GEMINI_TRANSCRIBE_PROMPT},
                    {
                        "type": "audio",
                        "data": encoded_audio,
                        "mime_type": mime,
                    },
                ],
            }
        ],
        "generation_config": {
            "thinking_level": "low",
        },
    }

    try:
        resp = _post_gemini_interaction(
            api_key=resolved.gemini_api_key,
            api_version=resolved.gemini_api_version,
            payload=payload,
            timeout=resolved.timeout_seconds,
        )
    finally:
        del encoded_audio

    transcript = ""
    if isinstance(resp.get("output_text"), str) and resp["output_text"].strip():
        transcript = resp["output_text"].strip()
    else:
        texts: list[str] = []
        for node in _iter_gemini_nodes(resp):
            if node.get("type") == "user_input":
                continue
            if node.get("type") == "text" and isinstance(node.get("text"), str):
                texts.append(node["text"].strip())
        transcript = " ".join(t for t in texts if t).strip()

    if not transcript:
        raise SpeechProviderError(
            "No speech could be recognized from the recording.",
            status_code=502,
            error_code="gemini_empty_transcription",
        )

    return {
        "provider": "gemini",
        "model": resolved.gemini_stt_model,
        "transcript": transcript,
        "language_code": locale,
    }


def synthesize_speech_with_gemini(
    text: str,
    language: str | None,
    config: SpeechConfig | None = None,
) -> dict[str, Any]:
    resolved = config or get_speech_config()
    if not resolved.gemini_api_key:
        raise SpeechConfigurationError(
            "Gemini API key is missing in server configuration.",
            error_code="gemini_key_missing",
        )

    cleaned = re.sub(r"\s+", " ", (text or "")).strip()
    if not cleaned:
        raise SpeechConfigurationError("Text for speech playback cannot be empty.", error_code="empty_text")
    if len(cleaned) > 2500:
        cleaned = cleaned[:2500]

    locale = _resolve_locale(language)
    payload = {
        "model": resolved.gemini_tts_model,
        "input": [
            {
                "type": "user_input",
                "content": [
                    {
                        "type": "text",
                        "text": cleaned,
                        "annotations": [
                            {
                                "type": "speech_metadata",
                                "style": "clear, warm, natural, and friendly",
                            }
                        ],
                    }
                ],
            }
        ],
        "response_format": {
            "type": "audio",
            "mime_type": "audio/l16",
            "sample_rate": 24000,
        },
        "generation_config": {
            "speech_config": [
                {"voice": resolved.gemini_tts_voice}
            ]
        },
    }

    resp = _post_gemini_interaction(
        api_key=resolved.gemini_api_key,
        api_version=resolved.gemini_api_version,
        payload=payload,
        timeout=resolved.timeout_seconds,
    )

    raw_bytes: bytes | None = None
    audio_mime = "audio/l16"
    for node in _iter_gemini_nodes(resp):
        if node.get("type") == "audio" and node.get("data"):
            try:
                raw_bytes = base64.b64decode(node["data"], validate=True)
                audio_mime = str(node.get("mime_type") or "audio/l16")
                break
            except Exception as exc:
                raise SpeechProviderError(
                    "Gemini returned invalid audio data.",
                    status_code=502,
                    error_code="gemini_invalid_audio",
                ) from exc

    if not raw_bytes:
        raise SpeechProviderError(
            "Gemini did not return playable audio.",
            status_code=502,
            error_code="gemini_empty_audio",
        )

    if "l16" in audio_mime.lower() or "pcm" in audio_mime.lower():
        playable_bytes = _pcm16_to_wav(raw_bytes, 24000)
        out_mime = "audio/wav"
    else:
        playable_bytes = raw_bytes
        out_mime = audio_mime

    return {
        "provider": "gemini",
        "model": resolved.gemini_tts_model,
        "language_code": locale,
        "mime_type": out_mime,
        "audio_chunks": [base64.b64encode(playable_bytes).decode("ascii")],
    }


def _speaker_for_language(cfg: SpeechConfig, language: str) -> str:
    if language == "kn":
        return cfg.speaker_kn
    if language == "hi":
        return cfg.speaker_hi
    return cfg.speaker_en


def _build_multipart_form(
    fields: dict[str, str],
    file_field: str,
    filename: str,
    file_bytes: bytes,
    content_type: str,
) -> tuple[bytes, str]:
    boundary = f"----KrishiSetuBoundary{uuid.uuid4().hex}"
    parts: list[bytes] = []
    for name, value in fields.items():
        parts.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
                f"{value}\r\n"
            ).encode("utf-8")
        )
    parts.append(
        (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{file_field}"; filename="{filename}"\r\n'
            f"Content-Type: {content_type}\r\n\r\n"
        ).encode("utf-8")
    )
    parts.append(file_bytes)
    parts.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def _groq_error_code(exc: urllib_error.HTTPError) -> str:
    """Read only the structured provider code; never forward provider error text."""
    try:
        payload = json.loads(exc.read().decode("utf-8", errors="replace"))
        error = payload.get("error", {})
        if isinstance(error, dict):
            return str(error.get("code") or "")
    except (json.JSONDecodeError, AttributeError, TypeError, OSError):
        pass
    return ""


def _split_tts_chunks(text: str, max_len: int = MAX_TTS_CHUNK_CHARS) -> list[str]:
    cleaned = re.sub(r"\s+", " ", (text or "")).strip()
    if not cleaned:
        return []
    sentences = re.split(r"(?<=[.!?।])\s+", cleaned)
    chunks: list[str] = []
    current = ""
    for sentence in sentences:
        if not sentence:
            continue
        if len(sentence) > max_len:
            if current:
                chunks.append(current)
                current = ""
            words = sentence.split(" ")
            part = ""
            for word in words:
                candidate = f"{part} {word}".strip()
                if len(candidate) > max_len:
                    if part:
                        chunks.append(part)
                    part = word[:max_len]
                else:
                    part = candidate
            if part:
                chunks.append(part)
        elif len(f"{current} {sentence}".strip()) > max_len:
            if current:
                chunks.append(current)
            current = sentence
        else:
            current = f"{current} {sentence}".strip()
    if current:
        chunks.append(current)
    return chunks


def transcribe_audio_with_sarvam(
    audio_bytes: bytes,
    content_type: str | None,
    language: str | None,
    config: SpeechConfig | None = None,
) -> dict[str, Any]:
    resolved = config or get_speech_config()
    if not resolved.sarvam_api_key:
        raise SpeechConfigurationError("Sarvam speech recognition is not configured.")
    if not audio_bytes:
        raise SpeechConfigurationError("Recorded audio is empty.")
    if len(audio_bytes) > resolved.max_audio_bytes:
        raise SpeechConfigurationError("Recorded audio exceeds maximum allowed size.")

    mime = _normalize_mime_type(content_type)
    locale = _resolve_locale(language)
    ext = MIME_EXTENSION_MAP.get(mime, "webm")

    body, multipart_ct = _build_multipart_form(
        fields={
            "model": resolved.stt_model,
            "mode": "transcribe",
            "language_code": locale,
        },
        file_field="file",
        filename=f"speech.{ext}",
        file_bytes=audio_bytes,
        content_type=mime,
    )

    req = urllib_request.Request(
        "https://api.sarvam.ai/speech-to-text",
        data=body,
        method="POST",
        headers={
            "api-subscription-key": resolved.sarvam_api_key,
            "Content-Type": multipart_ct,
            "User-Agent": "KrishiSetu/1.0",
        },
    )
    try:
        with urllib_request.urlopen(req, timeout=resolved.timeout_seconds) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except urllib_error.HTTPError as exc:
        if exc.code in {401, 403}:
            raise SpeechProviderError("Speech provider authentication failed.", status_code=502, error_code="auth_failed") from exc
        if exc.code == 429:
            raise SpeechProviderError("Speech provider rate limit reached. Please try again shortly.", status_code=429, error_code="rate_limited") from exc
        raise SpeechProviderError("Speech recognition service returned an error.", status_code=502, error_code="stt_failed") from exc
    except (urllib_error.URLError, TimeoutError, socket.timeout) as exc:
        raise SpeechProviderError("Speech recognition service timed out or was unreachable.", status_code=504, error_code="stt_timeout") from exc
    except json.JSONDecodeError as exc:
        raise SpeechProviderError("Speech recognition returned a malformed response.", status_code=502, error_code="stt_invalid_json") from exc
    finally:
        del body

    transcript = str(payload.get("transcript") or "").strip()
    return {
        "provider": "sarvam",
        "transcript": transcript,
        "language_code": str(payload.get("language_code") or locale),
    }


def synthesize_speech_with_sarvam(
    text: str,
    language: str | None,
    config: SpeechConfig | None = None,
) -> dict[str, Any]:
    resolved = config or get_speech_config()
    if not resolved.sarvam_api_key:
        raise SpeechConfigurationError("Sarvam text-to-speech is not configured.")

    locale = _resolve_locale(language)
    lang_code = (language or "en").strip().lower()
    chunks = _split_tts_chunks(text)
    if not chunks:
        raise SpeechConfigurationError("Text for speech playback cannot be empty.")

    speaker = _speaker_for_language(resolved, lang_code)
    audio_chunks: list[str] = []

    for chunk in chunks[:8]:
        req_payload = json.dumps(
            {
                "text": chunk,
                "target_language_code": locale,
                "language_code": locale,
                "model": resolved.tts_model,
                "speaker": speaker,
                "output_audio_codec": "mp3",
            }
        ).encode("utf-8")

        req = urllib_request.Request(
            "https://api.sarvam.ai/text-to-speech",
            data=req_payload,
            method="POST",
            headers={
                "api-subscription-key": resolved.sarvam_api_key,
                "Content-Type": "application/json",
                "User-Agent": "KrishiSetu/1.0",
            },
        )
        try:
            with urllib_request.urlopen(req, timeout=resolved.timeout_seconds) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except urllib_error.HTTPError as exc:
            if exc.code in {401, 403}:
                raise SpeechProviderError("Speech synthesis authentication failed.", status_code=502, error_code="auth_failed") from exc
            if exc.code == 429:
                raise SpeechProviderError("Speech synthesis rate limit reached.", status_code=429, error_code="rate_limited") from exc
            raise SpeechProviderError("Speech synthesis service returned an error.", status_code=502, error_code="tts_failed") from exc
        except (urllib_error.URLError, TimeoutError, socket.timeout) as exc:
            raise SpeechProviderError("Speech synthesis service timed out.", status_code=504, error_code="tts_timeout") from exc
        except json.JSONDecodeError as exc:
            raise SpeechProviderError("Speech synthesis returned a malformed response.", status_code=502, error_code="tts_invalid_json") from exc

        audios = payload.get("audios") or []
        if not audios or not isinstance(audios[0], str):
            raise SpeechProviderError("Speech synthesis returned no audio data.", status_code=502, error_code="tts_empty")
        try:
            base64.b64decode(audios[0], validate=True)
        except Exception as exc:
            raise SpeechProviderError("Speech synthesis returned invalid audio encoding.", status_code=502, error_code="tts_invalid_audio") from exc
        audio_chunks.append(audios[0])

    return {
        "provider": "sarvam",
        "language_code": locale,
        "mime_type": "audio/mpeg",
        "audio_chunks": audio_chunks,
    }


def transcribe_audio_with_groq(
    audio_bytes: bytes,
    content_type: str | None,
    language: str | None,
    config: SpeechConfig | None = None,
) -> dict[str, Any]:
    resolved = config or get_speech_config()
    if not resolved.groq_api_key:
        raise SpeechConfigurationError("Groq speech recognition is not configured.", error_code="groq_key_missing")
    if not audio_bytes:
        raise SpeechConfigurationError("Recorded audio is empty.", error_code="empty_audio")
    if len(audio_bytes) > resolved.max_audio_bytes:
        raise SpeechConfigurationError("Recorded audio exceeds the upload limit.", error_code="audio_too_large")

    mime = _normalize_mime_type(content_type)
    language_code = (language or "en").strip().lower()
    extension = MIME_EXTENSION_MAP.get(mime, "webm")
    body, multipart_type = _build_multipart_form(
        fields={
            "model": resolved.groq_stt_model,
            "language": language_code,
            "response_format": "json",
            "temperature": "0",
        },
        file_field="file",
        filename=f"speech.{extension}",
        file_bytes=audio_bytes,
        content_type=mime,
    )
    req = urllib_request.Request(
        "https://api.groq.com/openai/v1/audio/transcriptions",
        data=body,
        method="POST",
        headers={
            "Authorization": f"Bearer {resolved.groq_api_key}",
            "Content-Type": multipart_type,
            "Accept": "application/json",
            "User-Agent": "KrishiSetu/1.0",
        },
    )
    try:
        with urllib_request.urlopen(req, timeout=resolved.timeout_seconds) as response:
            payload = json.loads(response.read().decode("utf-8", errors="replace"))
    except urllib_error.HTTPError as exc:
        if exc.code == 400:
            raise SpeechProviderError("Groq could not process the recorded audio format.", status_code=400, error_code="unsupported_audio_format") from exc
        if exc.code == 401:
            raise SpeechProviderError("Groq rejected the API key.", status_code=502, error_code="groq_invalid_key") from exc
        if exc.code == 403:
            provider_code = _groq_error_code(exc)
            if provider_code == "model_permission_blocked_org":
                if resolved.groq_stt_model != "whisper-large-v3":
                    fallback = replace(resolved, groq_stt_model="whisper-large-v3")
                    return transcribe_audio_with_groq(audio_bytes, content_type, language, config=fallback)
                raise SpeechProviderError("Groq organization permissions block the transcription model.", status_code=502, error_code="groq_model_blocked_org") from exc
            if provider_code == "model_permission_blocked_project":
                if resolved.groq_stt_model != "whisper-large-v3":
                    fallback = replace(resolved, groq_stt_model="whisper-large-v3")
                    return transcribe_audio_with_groq(audio_bytes, content_type, language, config=fallback)
                raise SpeechProviderError("Groq project permissions block the transcription model.", status_code=502, error_code="groq_model_blocked_project") from exc
            raise SpeechProviderError("Groq denied access for this API key.", status_code=502, error_code="groq_permission_denied") from exc
        if exc.code == 404:
            raise SpeechProviderError("Groq transcription model is unavailable.", status_code=502, error_code="groq_model_unavailable") from exc
        if exc.code == 429:
            raise SpeechProviderError("Groq speech rate limit reached.", status_code=429, error_code="groq_quota_exceeded") from exc
        raise SpeechProviderError("Groq transcription service returned an error.", status_code=502, error_code="groq_provider_error") from exc
    except (urllib_error.URLError, TimeoutError, socket.timeout) as exc:
        raise SpeechProviderError("Groq transcription timed out or was unreachable.", status_code=504, error_code="groq_timeout") from exc
    except json.JSONDecodeError as exc:
        raise SpeechProviderError("Groq returned a malformed transcription response.", status_code=502, error_code="groq_invalid_response") from exc
    finally:
        del body

    transcript = str(payload.get("text") or "").strip()
    if not transcript:
        raise SpeechProviderError("Groq did not recognize speech in the recording.", status_code=502, error_code="groq_empty_transcription")
    return {"provider": "groq", "model": resolved.groq_stt_model, "transcript": transcript, "language_code": language_code}


def synthesize_speech_with_groq(
    text: str,
    language: str | None,
    config: SpeechConfig | None = None,
) -> dict[str, Any]:
    resolved = config or get_speech_config()
    if not resolved.groq_api_key:
        raise SpeechConfigurationError("Groq speech output is not configured.", error_code="groq_key_missing")
    language_code = (language or "en").strip().lower()
    if language_code != "en":
        raise SpeechProviderError("Groq speech output is currently configured for English only.", status_code=400, error_code="groq_tts_unsupported")

    chunks = _split_tts_chunks(text, max_len=180)
    if not chunks:
        raise SpeechConfigurationError("Text for speech playback cannot be empty.", error_code="empty_text")

    audio_chunks: list[str] = []
    for chunk in chunks[:8]:
        body = json.dumps({
            "model": resolved.groq_tts_model,
            "input": chunk,
            "voice": resolved.groq_tts_voice,
            "response_format": "wav",
        }).encode("utf-8")
        req = urllib_request.Request(
            "https://api.groq.com/openai/v1/audio/speech",
            data=body,
            method="POST",
            headers={
                "Authorization": f"Bearer {resolved.groq_api_key}",
                "Content-Type": "application/json",
                "User-Agent": "KrishiSetu/1.0",
            },
        )
        try:
            with urllib_request.urlopen(req, timeout=resolved.timeout_seconds) as response:
                wav_data = response.read()
        except urllib_error.HTTPError as exc:
            if exc.code == 400:
                provider_code = _groq_error_code(exc)
                if provider_code == "model_terms_required":
                    raise SpeechProviderError(
                        "Groq speech model terms need acceptance in Groq Console.",
                        status_code=400,
                        error_code="groq_model_terms_required",
                    ) from exc
                raise SpeechProviderError("Groq could not generate speech for this request.", status_code=400, error_code="groq_provider_error") from exc
            if exc.code == 401:
                raise SpeechProviderError("Groq rejected the API key.", status_code=502, error_code="groq_invalid_key") from exc
            if exc.code == 403:
                provider_code = _groq_error_code(exc)
                if provider_code == "model_permission_blocked_org":
                    raise SpeechProviderError("Groq organization permissions block the speech model.", status_code=502, error_code="groq_model_blocked_org") from exc
                if provider_code == "model_permission_blocked_project":
                    raise SpeechProviderError("Groq project permissions block the speech model.", status_code=502, error_code="groq_model_blocked_project") from exc
                raise SpeechProviderError("Groq denied access for this API key.", status_code=502, error_code="groq_permission_denied") from exc
            if exc.code == 404:
                raise SpeechProviderError("Groq speech model is unavailable.", status_code=502, error_code="groq_model_unavailable") from exc
            if exc.code == 429:
                raise SpeechProviderError("Groq speech rate limit reached.", status_code=429, error_code="groq_quota_exceeded") from exc
            raise SpeechProviderError("Groq speech service returned an error.", status_code=502, error_code="groq_provider_error") from exc
        except (urllib_error.URLError, TimeoutError, socket.timeout) as exc:
            raise SpeechProviderError("Groq speech generation timed out or was unreachable.", status_code=504, error_code="groq_timeout") from exc
        if not wav_data:
            raise SpeechProviderError("Groq returned an empty audio response.", status_code=502, error_code="groq_empty_audio")
        audio_chunks.append(base64.b64encode(wav_data).decode("ascii"))

    return {
        "provider": "groq",
        "model": resolved.groq_tts_model,
        "language_code": "en",
        "mime_type": "audio/wav",
        "audio_chunks": audio_chunks,
    }


def _edge_voice_for_language(cfg: SpeechConfig, language: str) -> str:
    if language == "kn":
        return cfg.edge_voice_kn
    if language == "hi":
        return cfg.edge_voice_hi
    return cfg.edge_voice_en


async def _synthesize_edge_chunk_async(text: str, voice: str) -> bytes:
    import edge_tts

    communicate = edge_tts.Communicate(text, voice)
    audio_parts: list[bytes] = []
    async for chunk in communicate.stream():
        if chunk.get("type") == "audio" and chunk.get("data"):
            audio_parts.append(chunk["data"])
    return b"".join(audio_parts)


def _run_coro_sync(coro, timeout: float) -> bytes:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(asyncio.wait_for(coro, timeout=timeout))
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(lambda: asyncio.run(asyncio.wait_for(coro, timeout=timeout)))
        return future.result(timeout=timeout + 2.0)


def synthesize_speech_with_edge(
    text: str,
    language: str | None,
    config: SpeechConfig | None = None,
) -> dict[str, Any]:
    resolved = config or get_speech_config()
    locale = _resolve_locale(language)
    lang_code = (language or "en").strip().lower()
    cleaned_input = re.sub(r"https?://\S+", "", text or "")
    cleaned_input = re.sub(r"[*_`#>]", " ", cleaned_input)
    chunks = _split_tts_chunks(cleaned_input, max_len=450)
    if not chunks:
        raise SpeechConfigurationError("Text for speech playback cannot be empty.", error_code="empty_text")

    voice = _edge_voice_for_language(resolved, lang_code)
    audio_chunks: list[str] = []
    for chunk in chunks[:8]:
        try:
            mp3_bytes = _run_coro_sync(
                _synthesize_edge_chunk_async(chunk, voice),
                timeout=max(10.0, resolved.timeout_seconds),
            )
        except Exception as exc:
            raise SpeechProviderError(
                "Neural speech playback is temporarily unavailable.",
                status_code=502,
                error_code="edge_tts_error",
            ) from exc
        if not mp3_bytes:
            raise SpeechProviderError(
                "Speech playback returned empty audio.",
                status_code=502,
                error_code="edge_empty_audio",
            )
        audio_chunks.append(base64.b64encode(mp3_bytes).decode("ascii"))

    return {
        "provider": "edge",
        "model": voice,
        "language_code": locale,
        "mime_type": "audio/mpeg",
        "audio_chunks": audio_chunks,
    }


def transcribe_audio(
    audio_bytes: bytes,
    content_type: str | None,
    language: str | None,
    config: SpeechConfig | None = None,
) -> dict[str, Any]:
    resolved = config or get_speech_config()
    if resolved.provider == "groq":
        return transcribe_audio_with_groq(audio_bytes, content_type, language, config=resolved)
    if resolved.provider == "sarvam":
        return transcribe_audio_with_sarvam(audio_bytes, content_type, language, config=resolved)
    if resolved.provider == "gemini":
        return transcribe_audio_with_gemini(audio_bytes, content_type, language, config=resolved)
    raise SpeechConfigurationError("Cloud speech transcription is disabled.", error_code="speech_disabled")


def synthesize_speech(
    text: str,
    language: str | None,
    config: SpeechConfig | None = None,
) -> dict[str, Any]:
    resolved = config or get_speech_config()
    lang_code = (language or "en").strip().lower()
    if resolved.provider == "groq":
        if lang_code != "en":
            return synthesize_speech_with_edge(text, lang_code, config=resolved)
        try:
            return synthesize_speech_with_groq(text, lang_code, config=resolved)
        except SpeechProviderError as exc:
            if exc.error_code in {"groq_model_terms_required", "groq_permission_denied", "groq_model_unavailable", "groq_quota_exceeded"}:
                try:
                    return synthesize_speech_with_edge(text, lang_code, config=resolved)
                except SpeechProviderError:
                    raise exc
            raise
    if resolved.provider == "edge":
        return synthesize_speech_with_edge(text, lang_code, config=resolved)
    if resolved.provider == "sarvam":
        return synthesize_speech_with_sarvam(text, language, config=resolved)
    if resolved.provider == "gemini":
        return synthesize_speech_with_gemini(text, language, config=resolved)
    raise SpeechConfigurationError("Cloud speech synthesis is disabled.", error_code="speech_disabled")
