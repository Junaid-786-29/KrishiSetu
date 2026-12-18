import base64
import io
import json
import os
from pathlib import Path
import socket
import sys
from urllib import error as urllib_error
from urllib import request as urllib_request
import wave

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.env_loader import load_project_env  # noqa: E402

INTERACTIONS_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
TTS_MODEL = os.getenv("KRISHISETU_GEMINI_TTS_MODEL", "gemini-3.8-flash-tts").strip() or "gemini-3.8-flash-tts"
STT_MODEL = os.getenv("KRISHISETU_GEMINI_STT_MODEL", "gemini-4-hydrogen").strip() or "gemini-4-hydrogen"
TIMEOUT_SECONDS = float(os.getenv("KRISHISETU_GEMINI_TIMEOUT_SECONDS", "90") or "90")

TRANSCRIBE_PROMPT = (
    "Transcribe the speech verbatim in the original language. "
    "Preserve Kannada, Hindi or English in its native script. "
    "Do not translate, summarize or answer the question. "
    "Return only the recognized spoken words."
)


def _redact(text: str, secret: str) -> str:
    if not secret:
        return text
    return text.replace(secret, "[REDACTED]")


def _classify_http_error(status_code: int, body_text: str, secret: str) -> str:
    safe_body = _redact(body_text, secret)[:400]
    lower = safe_body.lower()
    if status_code in {401, 403}:
        if "api key" in lower or "unauthenticated" in lower:
            return f"Invalid API key or authentication (HTTP {status_code}): {safe_body}"
        return f"API permission or account restriction (HTTP {status_code}): {safe_body}"
    if status_code == 404:
        if "version" in lower or "v1beta" in lower:
            return f"Unsupported API version (HTTP 404): {safe_body}"
        return f"Model or endpoint not found (HTTP 404): {safe_body}"
    if status_code == 429:
        if "quota" in lower or "resource_exhausted" in lower:
            return f"Quota exceeded (HTTP 429): {safe_body}"
        return f"Rate limiting (HTTP 429): {safe_body}"
    if status_code == 400:
        if "audio" in lower or "mime" in lower:
            return f"Invalid audio format or request schema (HTTP 400): {safe_body}"
        return f"Bad request (HTTP 400): {safe_body}"
    return f"HTTP {status_code}: {safe_body}"


def _post_interaction(api_key: str, payload: dict) -> dict:
    req = urllib_request.Request(
        INTERACTIONS_URL,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={
            "x-goog-api-key": api_key,
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib_request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw)
    except urllib_error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(_classify_http_error(exc.code, body, api_key)) from exc
    except urllib_error.URLError as exc:
        if isinstance(exc.reason, socket.timeout):
            raise TimeoutError("Request timeout while contacting Gemini API.") from exc
        raise ConnectionError(f"Network connectivity failure: {_redact(str(exc.reason), api_key)}") from exc
    except (TimeoutError, socket.timeout) as exc:
        raise TimeoutError("Request timeout while contacting Gemini API.") from exc


def _iter_response_nodes(obj):
    if isinstance(obj, dict):
        yield obj
        for key in ("outputs", "steps", "content", "parts"):
            val = obj.get(key)
            if isinstance(val, list):
                for item in val:
                    yield from _iter_response_nodes(item)
    elif isinstance(obj, list):
        for item in obj:
            yield from _iter_response_nodes(item)


def _extract_audio_from_response(resp: dict) -> tuple[bytes, str]:
    for node in _iter_response_nodes(resp):
        if node.get("type") == "audio" and node.get("data"):
            raw_bytes = base64.b64decode(node["data"], validate=True)
            mime = str(node.get("mime_type") or "audio/l16")
            return raw_bytes, mime
        inline = node.get("inline_data") or node.get("inlineData")
        if isinstance(inline, dict) and inline.get("data"):
            mime = str(inline.get("mime_type") or inline.get("mimeType") or "audio/l16")
            if mime.startswith("audio/"):
                raw_bytes = base64.b64decode(inline["data"], validate=True)
                return raw_bytes, mime
    step_summary = [
        {"keys": list(s.keys()), "type": s.get("type")}
        for s in (resp.get("steps") or resp.get("outputs") or [])
        if isinstance(s, dict)
    ]
    raise ValueError(
        f"Empty or malformed model response: no audio output found "
        f"(status={resp.get('status')}, steps={step_summary})"
    )


def _extract_text_from_response(resp: dict) -> str:
    if isinstance(resp.get("output_text"), str) and resp["output_text"].strip():
        return resp["output_text"].strip()
    texts: list[str] = []
    for node in _iter_response_nodes(resp):
        if node.get("type") == "user_input":
            continue
        if node.get("type") == "text" and isinstance(node.get("text"), str):
            texts.append(node["text"].strip())
    joined = " ".join(t for t in texts if t).strip()
    if not joined:
        step_summary = [
            {"keys": list(s.keys()), "type": s.get("type")}
            for s in (resp.get("steps") or resp.get("outputs") or [])
            if isinstance(s, dict)
        ]
        raise ValueError(
            f"Empty or malformed model response: no text output found "
            f"(status={resp.get('status')}, steps={step_summary})"
        )
    return joined


def _pcm16_to_wav(pcm_bytes: bytes, sample_rate: int = 24000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def _run_tts(api_key: str, text: str) -> tuple[bytes, str]:
    payload = {
        "model": TTS_MODEL,
        "input": [
            {
                "type": "user_input",
                "content": [
                    {
                        "type": "text",
                        "text": text,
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
                {"voice": "Kore"}
            ]
        },
    }
    resp = _post_interaction(api_key, payload)
    audio_bytes, mime = _extract_audio_from_response(resp)
    if not audio_bytes:
        raise ValueError("Audio output was empty.")
    if "l16" in mime.lower() or "pcm" in mime.lower():
        return _pcm16_to_wav(audio_bytes, 24000), "audio/wav"
    return audio_bytes, mime


def _run_stt(api_key: str, audio_bytes: bytes, mime_type: str) -> str:
    payload = {
        "model": STT_MODEL,
        "input": [
            {
                "type": "user_input",
                "content": [
                    {"type": "text", "text": TRANSCRIBE_PROMPT},
                    {
                        "type": "audio",
                        "data": base64.b64encode(audio_bytes).decode("ascii"),
                        "mime_type": mime_type,
                    },
                ],
            }
        ],
        "generation_config": {
            "thinking_level": "low",
        },
    }
    resp = _post_interaction(api_key, payload)
    return _extract_text_from_response(resp)


def main() -> int:
    load_project_env()
    api_key = os.getenv("KRISHISETU_AI_API_KEY", "").strip()
    if not api_key:
        print("Gemini API authentication: FAILED (KRISHISETU_AI_API_KEY is missing or empty)")
        return 1

    hi_sentence = "नमस्ते, किसान भाइयों। मैं कृषि योजनाओं में आपकी सहायता कर सकता हूँ।"
    kn_sentence = "ನಮಸ್ಕಾರ ರೈತರೇ. ಸರ್ಕಾರಿ ಯೋಜನೆಗಳ ಬಗ್ಗೆ ನಿಮಗೆ ಸಹಾಯ ಮಾಡುತ್ತೇನೆ."

    results: dict[str, str] = {}
    hi_audio: tuple[bytes, str] | None = None
    kn_audio: tuple[bytes, str] | None = None

    try:
        hi_audio = _run_tts(api_key, hi_sentence)
        print(f"Gemini API authentication: SUCCESS")
        print(f"Hindi TTS: SUCCESS (bytes={len(hi_audio[0])}, mime={hi_audio[1]})")
        results["hi_tts"] = "SUCCESS"
    except Exception as exc:
        print(f"Hindi TTS: FAILED - {exc}")
        results["hi_tts"] = "FAILED"

    try:
        kn_audio = _run_tts(api_key, kn_sentence)
        print(f"Kannada TTS: SUCCESS (bytes={len(kn_audio[0])}, mime={kn_audio[1]})")
        results["kn_tts"] = "SUCCESS"
    except Exception as exc:
        print(f"Kannada TTS: FAILED - {exc}")
        results["kn_tts"] = "FAILED"

    if hi_audio is not None:
        try:
            hi_text = _run_stt(api_key, hi_audio[0], hi_audio[1])
            print(f"Hindi STT: SUCCESS (transcript={hi_text!r})")
            results["hi_stt"] = "SUCCESS"
        except Exception as exc:
            print(f"Hindi STT: FAILED - {exc}")
            results["hi_stt"] = "FAILED"
    else:
        print("Hindi STT: SKIPPED (Hindi TTS failed)")
        results["hi_stt"] = "SKIPPED"

    if kn_audio is not None:
        try:
            kn_text = _run_stt(api_key, kn_audio[0], kn_audio[1])
            print(f"Kannada STT: SUCCESS (transcript={kn_text!r})")
            results["kn_stt"] = "SUCCESS"
        except Exception as exc:
            print(f"Kannada STT: FAILED - {exc}")
            results["kn_stt"] = "FAILED"
    else:
        print("Kannada STT: SKIPPED (Kannada TTS failed)")
        results["kn_stt"] = "SKIPPED"

    all_ok = all(v == "SUCCESS" for v in results.values())
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
