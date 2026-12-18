import base64
from dataclasses import dataclass
import json
import os
import re
import socket
from typing import Any
from urllib import error as urllib_error
from urllib import request as urllib_request
import uuid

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


class SpeechConfigurationError(ValueError):
    pass


class SpeechProviderError(RuntimeError):
    def __init__(self, message: str, status_code: int = 502, error_code: str = "speech_error") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code


@dataclass(frozen=True)
class SpeechConfig:
    provider: str
    sarvam_api_key: str
    stt_model: str
    tts_model: str
    speaker_en: str
    speaker_kn: str
    speaker_hi: str
    max_audio_bytes: int
    timeout_seconds: float


def get_speech_config() -> SpeechConfig:
    provider = os.getenv("KRISHISETU_SPEECH_PROVIDER", "browser").strip().lower() or "browser"
    if provider not in {"browser", "sarvam"}:
        provider = "browser"
    return SpeechConfig(
        provider=provider,
        sarvam_api_key=os.getenv("KRISHISETU_SARVAM_API_KEY", "").strip(),
        stt_model=os.getenv("KRISHISETU_SARVAM_STT_MODEL", "saaras:v4").strip() or "saaras:v4",
        tts_model=os.getenv("KRISHISETU_SARVAM_TTS_MODEL", "bulbul:v4-flash").strip() or "bulbul:v4-flash",
        speaker_en=os.getenv("KRISHISETU_SARVAM_SPEAKER_EN", "simran_en_customer").strip() or "simran_en_customer",
        speaker_kn=os.getenv("KRISHISETU_SARVAM_SPEAKER_KN", "shubh_enhi_ads").strip() or "shubh_enhi_ads",
        speaker_hi=os.getenv("KRISHISETU_SARVAM_SPEAKER_HI", "ishita_hi_devotional").strip() or "ishita_hi_devotional",
        max_audio_bytes=max(65536, int(os.getenv("KRISHISETU_SARVAM_MAX_AUDIO_BYTES", str(5 * 1024 * 1024)))),
        timeout_seconds=max(5.0, float(os.getenv("KRISHISETU_SARVAM_TIMEOUT_SECONDS", "25"))),
    )


def get_sanitized_speech_status(cfg: SpeechConfig | None = None) -> dict[str, Any]:
    resolved = cfg or get_speech_config()
    sarvam_ready = bool(resolved.sarvam_api_key)
    return {
        "provider": resolved.provider,
        "sarvam_configured": sarvam_ready,
        "max_audio_bytes": resolved.max_audio_bytes,
        "max_recording_seconds": 30,
        "supported_languages": list(SPEECH_LOCALE_MAP.keys()),
        "locales": dict(SPEECH_LOCALE_MAP),
    }


def _normalize_mime_type(content_type: str | None) -> str:
    if not content_type:
        return ""
    return content_type.split(";", 1)[0].strip().lower()


def _resolve_speaker(cfg: SpeechConfig, lang: str) -> str:
    if lang == "kn":
        return cfg.speaker_kn
    if lang == "hi":
        return cfg.speaker_hi
    return cfg.speaker_en


def _chunk_tts_text(text: str, max_chars: int = MAX_TTS_CHUNK_CHARS) -> list[str]:
    cleaned = re.sub(r"\s+", " ", text).strip()
    if not cleaned:
        return []
    if len(cleaned) <= max_chars:
        return [cleaned]

    sentences = re.split(r"(?<=[.!?।])\s+", cleaned)
    chunks: list[str] = []
    current = ""
    for sentence in sentences:
        if len(sentence) > max_chars:
            if current:
                chunks.append(current.strip())
                current = ""
            for i in range(0, len(sentence), max_chars):
                chunks.append(sentence[i : i + max_chars].strip())
            continue
        candidate = f"{current} {sentence}".strip() if current else sentence
        if len(candidate) <= max_chars:
            current = candidate
        else:
            if current:
                chunks.append(current.strip())
            current = sentence
    if current:
        chunks.append(current.strip())
    return [c for c in chunks if c]


def transcribe_audio_with_sarvam(
    audio_bytes: bytes,
    content_type: str | None,
    language: str,
    config: SpeechConfig | None = None,
) -> dict[str, Any]:
    cfg = config or get_speech_config()
    if cfg.provider != "sarvam":
        raise SpeechConfigurationError("Sarvam speech recognition is not enabled (KRISHISETU_SPEECH_PROVIDER != sarvam).")
    if not cfg.sarvam_api_key:
        raise SpeechConfigurationError("KRISHISETU_SARVAM_API_KEY is not configured.")

    lang = language.strip().lower()
    if lang not in SPEECH_LOCALE_MAP:
        raise ValueError(f"Unsupported language: {language!r}")

    mime = _normalize_mime_type(content_type)
    if mime not in ALLOWED_AUDIO_MIME_TYPES:
        raise ValueError(f"Unsupported audio MIME type: {mime or 'unknown'}")
    if not audio_bytes:
        raise ValueError("Audio recording is empty.")
    if len(audio_bytes) > cfg.max_audio_bytes:
        raise ValueError(f"Audio recording exceeds maximum allowed size of {cfg.max_audio_bytes} bytes.")

    ext = MIME_EXTENSION_MAP.get(mime, "webm")
    boundary = f"----KrishiSetuBoundary{uuid.uuid4().hex}"
    fields = {
        "model": cfg.stt_model,
        "mode": "transcribe",
        "language_code": SPEECH_LOCALE_MAP[lang],
    }

    parts: list[bytes] = []
    for k, v in fields.items():
        parts.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{k}"\r\n\r\n'
                f"{v}\r\n"
            ).encode("utf-8")
        )
    parts.append(
        (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="audio.{ext}"\r\n'
            f"Content-Type: {mime}\r\n\r\n"
        ).encode("utf-8")
    )
    parts.append(audio_bytes)
    parts.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
    body = b"".join(parts)

    req = urllib_request.Request(
        "https://api.sarvam.ai/speech-to-text",
        data=body,
        method="POST",
        headers={
            "api-subscription-key": cfg.sarvam_api_key,
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        },
    )
    try:
        with urllib_request.urlopen(req, timeout=cfg.timeout_seconds) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            transcript = str(data.get("transcript") or "").strip()
            return {
                "transcript": transcript,
                "language_code": SPEECH_LOCALE_MAP[lang],
                "provider": "sarvam",
            }
    except urllib_error.HTTPError as exc:
        if exc.code in {401, 403}:
            raise SpeechProviderError("Sarvam authentication failed.", status_code=502, error_code="sarvam_auth") from exc
        if exc.code == 402:
            raise SpeechProviderError("Sarvam credits exhausted.", status_code=402, error_code="sarvam_credits") from exc
        if exc.code == 429:
            raise SpeechProviderError("Sarvam rate limit exceeded.", status_code=429, error_code="sarvam_rate_limit") from exc
        raise SpeechProviderError(f"Sarvam STT returned HTTP {exc.code}.", status_code=502, error_code="sarvam_http") from exc
    except (TimeoutError, socket.timeout, urllib_error.URLError) as exc:
        raise SpeechProviderError(f"Sarvam STT network/timeout error: {exc}", status_code=504, error_code="sarvam_timeout") from exc
    except json.JSONDecodeError as exc:
        raise SpeechProviderError("Malformed JSON from Sarvam STT.", status_code=502, error_code="sarvam_invalid_json") from exc
    finally:
        del body
        del parts


def synthesize_speech_with_sarvam(
    text: str,
    language: str,
    config: SpeechConfig | None = None,
) -> dict[str, Any]:
    cfg = config or get_speech_config()
    if cfg.provider != "sarvam":
        raise SpeechConfigurationError("Sarvam text-to-speech is not enabled (KRISHISETU_SPEECH_PROVIDER != sarvam).")
    if not cfg.sarvam_api_key:
        raise SpeechConfigurationError("KRISHISETU_SARVAM_API_KEY is not configured.")

    lang = language.strip().lower()
    if lang not in SPEECH_LOCALE_MAP:
        raise ValueError(f"Unsupported language: {language!r}")

    chunks = _chunk_tts_text(text)
    if not chunks:
        raise ValueError("Text for speech synthesis must not be empty.")
    if len(chunks) > 8:
        chunks = chunks[:8]

    speaker = _resolve_speaker(cfg, lang)
    locale = SPEECH_LOCALE_MAP[lang]
    audio_chunks_b64: list[str] = []

    for chunk in chunks:
        payload = json.dumps(
            {
                "text": chunk,
                "target_language_code": locale,
                "language_code": locale,
                "model": cfg.tts_model,
                "speaker": speaker,
                "output_audio_codec": "mp3",
            }
        ).encode("utf-8")
        req = urllib_request.Request(
            "https://api.sarvam.ai/text-to-speech",
            data=payload,
            method="POST",
            headers={
                "api-subscription-key": cfg.sarvam_api_key,
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib_request.urlopen(req, timeout=cfg.timeout_seconds) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            audios = data.get("audios") or []
            if not isinstance(audios, list) or not audios or not isinstance(audios[0], str):
                raise SpeechProviderError("Sarvam TTS response did not include audio data.", status_code=502, error_code="sarvam_empty_audio")
            base64.b64decode(audios[0], validate=True)
            audio_chunks_b64.append(audios[0])
        except urllib_error.HTTPError as exc:
            if exc.code in {401, 403}:
                raise SpeechProviderError("Sarvam authentication failed.", status_code=502, error_code="sarvam_auth") from exc
            if exc.code == 402:
                raise SpeechProviderError("Sarvam credits exhausted.", status_code=402, error_code="sarvam_credits") from exc
            if exc.code == 429:
                raise SpeechProviderError("Sarvam rate limit exceeded.", status_code=429, error_code="sarvam_rate_limit") from exc
            raise SpeechProviderError(f"Sarvam TTS returned HTTP {exc.code}.", status_code=502, error_code="sarvam_http") from exc
        except (TimeoutError, socket.timeout, urllib_error.URLError) as exc:
            raise SpeechProviderError(f"Sarvam TTS network/timeout error: {exc}", status_code=504, error_code="sarvam_timeout") from exc
        except (json.JSONDecodeError, ValueError) as exc:
            raise SpeechProviderError("Malformed audio payload from Sarvam TTS.", status_code=502, error_code="sarvam_invalid_audio") from exc

    return {
        "provider": "sarvam",
        "content_type": "audio/mpeg",
        "language_code": locale,
        "speaker": speaker,
        "audio_chunks_base64": audio_chunks_b64,
    }
