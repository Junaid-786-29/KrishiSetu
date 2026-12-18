from abc import ABC, abstractmethod
import json
import os
from typing import Literal
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from pydantic import BaseModel, Field, ValidationError

SchemeTypeLiteral = Literal["new", "update", "extension", "deadline_update", "other"]


class AIProviderError(RuntimeError):
    def __init__(self, message: str, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


class ExtractedSchemePayload(BaseModel):
    scheme_name: str | None = None
    description: str | None = None
    government_level: str | None = None
    department: str | None = None
    benefits: list[str] = Field(default_factory=list)
    financial_assistance: str | None = None
    eligibility_criteria: list[str] = Field(default_factory=list)
    required_documents: list[str] = Field(default_factory=list)
    application_process: str | None = None
    application_deadlines: list[str] = Field(default_factory=list)
    applicable_state: str | None = None
    applicable_districts: list[str] = Field(default_factory=list)
    applicable_locations: list[str] = Field(default_factory=list)
    official_application_url: str | None = None
    announcement_date: str | None = None
    scheme_type: SchemeTypeLiteral = "other"
    field_evidence: dict[str, str] = Field(default_factory=dict)
    unknown_fields: list[str] = Field(default_factory=list)
    conflicting_information: list[str] = Field(default_factory=list)
    confidence_score: float = Field(default=0.0, ge=0.0, le=1.0)


class BaseAIExtractionProvider(ABC):
    provider_name: str
    model_name: str

    @abstractmethod
    def extract(self, prompt_context: dict[str, str]) -> ExtractedSchemePayload:
        raise NotImplementedError


def build_extraction_prompt(prompt_context: dict[str, str]) -> str:
    return (
        "Extract structured agricultural scheme details strictly from the provided source text. "
        "Never invent missing details. Put missing field names in unknown_fields and leave their "
        "values null or empty. Put any contradictory statements in conflicting_information. "
        "Map each populated field name in field_evidence to an exact supporting quote from the text. "
        "Return valid JSON matching the schema.\n\n"
        f"Title: {prompt_context.get('title', '')}\n"
        f"Government Level: {prompt_context.get('government_level', '')}\n"
        f"Department: {prompt_context.get('department', '')}\n"
        f"Source URL: {prompt_context.get('source_url', '')}\n"
        f"Published At: {prompt_context.get('published_at', '')}\n"
        f"Summary: {prompt_context.get('summary', '')}\n"
        f"Source Excerpt:\n{prompt_context.get('source_excerpt', '')}"
    )


class OpenAICompatibleExtractionProvider(BaseAIExtractionProvider):
    def __init__(
        self,
        api_key: str,
        model_name: str,
        base_url: str,
        timeout_seconds: float,
    ) -> None:
        self.provider_name = "openai_compatible"
        self.api_key = api_key
        self.model_name = model_name
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds

    def extract(self, prompt_context: dict[str, str]) -> ExtractedSchemePayload:
        endpoint = f"{self.base_url}/chat/completions"
        body = json.dumps(
            {
                "model": self.model_name,
                "temperature": 0.0,
                "response_format": {"type": "json_object"},
                "messages": [
                    {
                        "role": "system",
                        "content": (
                            "You are a strict government scheme information extractor. "
                            "Output JSON only. Never fabricate eligibility rules, benefits, or URLs."
                        ),
                    },
                    {"role": "user", "content": build_extraction_prompt(prompt_context)},
                ],
            }
        ).encode("utf-8")

        req = Request(
            endpoint,
            data=body,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
                "Accept": "application/json",
                "User-Agent": "KrishiSetu/1.0",
            },
            method="POST",
        )
        try:
            with urlopen(req, timeout=self.timeout_seconds) as resp:
                raw_response = resp.read().decode("utf-8", errors="replace")
        except HTTPError as exc:
            retryable = exc.code in {429, 500, 502, 503, 504}
            if exc.code == 429:
                raise AIProviderError("AI provider rate limit exceeded (HTTP 429).", retryable=True) from exc
            raise AIProviderError(
                f"AI provider HTTP error {exc.code}.", retryable=retryable
            ) from exc
        except (TimeoutError, URLError, OSError) as exc:
            raise AIProviderError(f"AI provider network/timeout error: {exc}", retryable=True) from exc

        try:
            envelope = json.loads(raw_response)
            content = envelope["choices"][0]["message"]["content"]
            parsed_json = json.loads(content) if isinstance(content, str) else content
            return ExtractedSchemePayload.model_validate(parsed_json)
        except (KeyError, IndexError, TypeError, json.JSONDecodeError, ValidationError) as exc:
            raise AIProviderError(f"Malformed AI provider response: {exc}", retryable=False) from exc


def get_configured_ai_provider() -> BaseAIExtractionProvider:
    provider = os.getenv("KRISHISETU_AI_PROVIDER", "openai_compatible").strip().lower()
    if provider == "groq":
        api_key = os.getenv("KRISHISETU_GROQ_API_KEY", "").strip()
        model_name = os.getenv("KRISHISETU_GROQ_CHAT_MODEL", "openai/gpt-oss-20b").strip()
        base_url = os.getenv("KRISHISETU_GROQ_BASE_URL", "https://api.groq.com/openai/v1").strip()
    else:
        api_key = os.getenv("KRISHISETU_AI_API_KEY", "").strip()
        model_name = os.getenv("KRISHISETU_AI_MODEL", "gpt-4o-mini").strip()
        base_url = os.getenv("KRISHISETU_AI_BASE_URL", "https://api.openai.com/v1").strip()
    timeout_seconds = float(os.getenv("KRISHISETU_AI_TIMEOUT_SECONDS", "30"))

    if provider in {"openai_compatible", "groq"}:
        if not api_key:
            raise AIProviderError(
                "KRISHISETU_AI_API_KEY is not configured in environment.", retryable=False
            )
        return OpenAICompatibleExtractionProvider(
            api_key=api_key,
            model_name=model_name,
            base_url=base_url,
            timeout_seconds=timeout_seconds,
        )

    raise AIProviderError(f"Unsupported AI provider: {provider!r}", retryable=False)
