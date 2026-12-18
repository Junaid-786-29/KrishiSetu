"""
Native Google Gemini API provider for KrishiSetu conversational agent.
Uses the official Gemini API format (not OpenAI-compatible).
"""
import json
import os
from dataclasses import dataclass
from typing import Any, Optional
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


@dataclass(frozen=True)
class GeminiConfig:
    api_key: str
    model: str = "gemini-4-hydrogen"
    api_version: str = "v1beta"
    base_url: str = "https://generativelanguage.googleapis.com"
    timeout_seconds: float = 30.0
    max_output_tokens: int = 2048
    temperature: float = 0.3


class GeminiProviderError(RuntimeError):
    def __init__(self, message: str, retryable: bool = False, status_code: int = 502) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.status_code = status_code


def get_gemini_config() -> GeminiConfig:
    """Load Gemini configuration from environment variables."""
    api_key = os.getenv("KRISHISETU_AI_API_KEY", "").strip()
    model = (
        os.getenv("KRISHISETU_GEMINI_CHAT_MODEL")
        or os.getenv("KRISHISETU_AI_MODEL")
        or "gemini-4-hydrogen"
    ).strip() or "gemini-4-hydrogen"
    api_version = os.getenv("KRISHISETU_GEMINI_API_VERSION", "v1beta").strip() or "v1beta"
    timeout = float(
        os.getenv("KRISHISETU_GEMINI_CHAT_TIMEOUT_SECONDS")
        or os.getenv("KRISHISETU_AI_TIMEOUT_SECONDS")
        or "30"
    )

    return GeminiConfig(
        api_key=api_key,
        model=model,
        api_version=api_version,
        timeout_seconds=timeout,
    )


def _build_gemini_url(config: GeminiConfig) -> str:
    """Build the Gemini API endpoint URL."""
    return f"{config.base_url}/{config.api_version}/models/{config.model}:generateContent"


def _redact_secret(text: str, secret: str) -> str:
    """Redact API key from error messages."""
    if not secret:
        return text
    return text.replace(secret, "[REDACTED]")


def call_gemini_chat(
    config: GeminiConfig,
    system_instruction: str,
    conversation_history: list[dict[str, str]],
    tools: Optional[list[dict[str, Any]]] = None,
    tool_config: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """
    Call the native Gemini API for chat completion.
    
    Args:
        config: Gemini configuration
        system_instruction: System prompt for the model
        conversation_history: List of {"role": "user|model", "parts": [{"text": "..."}]}
        tools: Optional function declarations for tool use
        tool_config: Optional tool configuration
    
    Returns:
        Parsed Gemini response
    """
    if not config.api_key:
        raise GeminiProviderError("Gemini API key is not configured.", retryable=False, status_code=500)

    url = _build_gemini_url(config)
    
    # Build request payload in native Gemini format
    payload: dict[str, Any] = {
        "system_instruction": {"parts": [{"text": system_instruction}]},
        "contents": conversation_history,
        "generationConfig": {
            "temperature": config.temperature,
            "maxOutputTokens": config.max_output_tokens,
        },
    }
    
    if tools:
        payload["tools"] = [{"functionDeclarations": tools}]
    if tool_config:
        payload["toolConfig"] = tool_config

    body = json.dumps(payload).encode("utf-8")
    req = Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "x-goog-api-key": config.api_key,
        },
    )

    try:
        with urlopen(req, timeout=config.timeout_seconds) as resp:
            raw_response = resp.read().decode("utf-8", errors="replace")
    except HTTPError as exc:
        body = _redact_secret(exc.read().decode("utf-8", errors="replace"), config.api_key).lower()
        if exc.code in {401, 403}:
            raise GeminiProviderError(
                "Gemini API authentication failed. Check API key.",
                retryable=False,
                status_code=502,
            ) from exc
        if exc.code == 404:
            raise GeminiProviderError(
                f"Gemini model '{config.model}' not found or API version '{config.api_version}' unavailable.",
                retryable=False,
                status_code=502,
            ) from exc
        if exc.code == 429:
            raise GeminiProviderError(
                "Gemini API quota or rate limit exceeded.",
                retryable=True,
                status_code=429,
            ) from exc
        if exc.code >= 500:
            raise GeminiProviderError(
                f"Gemini API server error (HTTP {exc.code}).",
                retryable=True,
                status_code=502,
            ) from exc
        raise GeminiProviderError(
            f"Gemini API error (HTTP {exc.code}): {body}",
            retryable=False,
            status_code=502,
        ) from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise GeminiProviderError(
            f"Network error calling Gemini API: {exc}",
            retryable=True,
            status_code=504,
        ) from exc

    try:
        return json.loads(raw_response)
    except json.JSONDecodeError as exc:
        raise GeminiProviderError(
            "Gemini API returned invalid JSON response.",
            retryable=False,
            status_code=502,
        ) from exc


def extract_gemini_text(response: dict[str, Any]) -> str:
    """Extract text content from Gemini response."""
    candidates = response.get("candidates", [])
    if not candidates:
        return ""
    
    content = candidates[0].get("content", {})
    parts = content.get("parts", [])
    
    texts = []
    for part in parts:
        if "text" in part:
            texts.append(part["text"])
        elif "functionCall" in part:
            # Function calls are handled separately
            pass
    
    return "\n".join(texts).strip()


def extract_gemini_function_calls(response: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract function calls from Gemini response."""
    candidates = response.get("candidates", [])
    if not candidates:
        return []
    
    content = candidates[0].get("content", {})
    parts = content.get("parts", [])
    
    calls = []
    for part in parts:
        if "functionCall" in part:
            fc = part["functionCall"]
            calls.append({
                "name": fc.get("name"),
                "args": fc.get("args", {}),
            })
    
    return calls
