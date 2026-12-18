"""Groq Chat Completions client using Groq's OpenAI-compatible API."""
import json
import os
from dataclasses import dataclass
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


@dataclass(frozen=True)
class GroqConfig:
    api_key: str
    model: str = "openai/gpt-oss-20b"
    base_url: str = "https://api.groq.com/openai/v1"
    timeout_seconds: float = 12.0
    max_completion_tokens: int = 1200


class GroqProviderError(RuntimeError):
    def __init__(self, message: str, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


def get_groq_config() -> GroqConfig:
    return GroqConfig(
        api_key=os.getenv("KRISHISETU_GROQ_API_KEY", "").strip(),
        model=(os.getenv("KRISHISETU_GROQ_CHAT_MODEL") or "openai/gpt-oss-20b").strip(),
        base_url=(os.getenv("KRISHISETU_GROQ_BASE_URL") or "https://api.groq.com/openai/v1").strip().rstrip("/"),
        timeout_seconds=max(3.0, float(os.getenv("KRISHISETU_GROQ_CHAT_TIMEOUT_SECONDS", "12"))),
    )


def _flatten_conversation_history(history: list[dict[str, Any]]) -> list[dict[str, str]]:
    messages: list[dict[str, str]] = []
    for item in history:
        role = "assistant" if item.get("role") == "model" else "user"
        parts = item.get("parts") or []
        content = "\n".join(str(part.get("text", "")) for part in parts if isinstance(part, dict)).strip()
        if content:
            messages.append({"role": role, "content": content})
    return messages


def call_groq_chat(
    config: GroqConfig,
    system_instruction: str,
    conversation_history: list[dict[str, Any]],
) -> str:
    if not config.api_key:
        raise GroqProviderError("Groq API key is not configured.")

    payload = {
        "model": config.model,
        "messages": [
            {"role": "system", "content": system_instruction},
            *_flatten_conversation_history(conversation_history),
        ],
        "max_completion_tokens": config.max_completion_tokens,
        "reasoning_effort": "low",
        "stream": False,
    }
    request = Request(
        f"{config.base_url}/chat/completions",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": f"Bearer {config.api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "KrishiSetu/1.0",
        },
    )
    try:
        with urlopen(request, timeout=config.timeout_seconds) as response:
            envelope = json.loads(response.read().decode("utf-8", errors="replace"))
    except HTTPError as exc:
        if exc.code in {401, 403}:
            raise GroqProviderError("Groq API authentication failed.") from exc
        if exc.code == 404:
            raise GroqProviderError("Groq chat model or endpoint is unavailable.") from exc
        if exc.code == 429:
            raise GroqProviderError("Groq API quota or rate limit exceeded.", retryable=True) from exc
        raise GroqProviderError(f"Groq API request failed (HTTP {exc.code}).", retryable=exc.code >= 500) from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise GroqProviderError("Groq API request timed out or could not connect.", retryable=True) from exc
    except json.JSONDecodeError as exc:
        raise GroqProviderError("Groq API returned invalid JSON.") from exc

    try:
        answer = envelope["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise GroqProviderError("Groq API response did not contain an assistant answer.") from exc
    if not isinstance(answer, str) or not answer.strip():
        raise GroqProviderError("Groq returned an empty assistant answer.")
    return answer.strip()
