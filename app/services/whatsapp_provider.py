from dataclasses import dataclass
import json
import os
import socket
from typing import Any
from urllib import error as urllib_error
from urllib import request as urllib_request


class WhatsAppConfigurationError(ValueError):
    pass


class WhatsAppProviderError(RuntimeError):
    def __init__(
        self,
        message: str,
        error_code: str = "provider_error",
        retryable: bool = False,
        status_code: int | None = None,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.retryable = retryable
        self.status_code = status_code


@dataclass(frozen=True)
class WhatsAppConfig:
    access_token: str
    phone_number_id: str
    business_account_id: str
    api_version: str
    webhook_verify_token: str
    app_secret: str
    timeout_seconds: float
    max_retries: int


def get_whatsapp_config() -> WhatsAppConfig:
    return WhatsAppConfig(
        access_token=os.getenv("KRISHISETU_WHATSAPP_ACCESS_TOKEN", "").strip(),
        phone_number_id=os.getenv("KRISHISETU_WHATSAPP_PHONE_NUMBER_ID", "").strip(),
        business_account_id=os.getenv("KRISHISETU_WHATSAPP_BUSINESS_ACCOUNT_ID", "").strip(),
        api_version=os.getenv("KRISHISETU_WHATSAPP_API_VERSION", "v21.0").strip() or "v21.0",
        webhook_verify_token=os.getenv("KRISHISETU_WHATSAPP_WEBHOOK_VERIFY_TOKEN", "").strip(),
        app_secret=os.getenv("KRISHISETU_WHATSAPP_APP_SECRET", "").strip(),
        timeout_seconds=max(1.0, float(os.getenv("KRISHISETU_WHATSAPP_TIMEOUT_SECONDS", "15"))),
        max_retries=max(0, int(os.getenv("KRISHISETU_WHATSAPP_MAX_RETRIES", "2"))),
    )


def get_sanitized_whatsapp_status(cfg: WhatsAppConfig | None = None) -> dict[str, Any]:
    resolved = cfg or get_whatsapp_config()
    access_ok = bool(resolved.access_token)
    phone_ok = bool(resolved.phone_number_id)
    return {
        "access_token_configured": access_ok,
        "phone_number_id_configured": phone_ok,
        "business_account_id_configured": bool(resolved.business_account_id),
        "webhook_verify_token_configured": bool(resolved.webhook_verify_token),
        "app_secret_configured": bool(resolved.app_secret),
        "api_version": resolved.api_version,
        "timeout_seconds": resolved.timeout_seconds,
        "max_retries": resolved.max_retries,
        "is_ready_for_sending": access_ok and phone_ok,
    }


class BaseWhatsAppProvider:
    def send_template_message(
        self,
        to_number: str,
        template_name: str,
        language_code: str,
        parameters: list[str] | None = None,
    ) -> dict[str, Any]:
        raise NotImplementedError

    def send_text_message(
        self,
        to_number: str,
        text_body: str,
        has_active_user_session: bool = False,
    ) -> dict[str, Any]:
        raise NotImplementedError


class MetaWhatsAppCloudProvider(BaseWhatsAppProvider):
    def __init__(self, config: WhatsAppConfig | None = None) -> None:
        self.config = config or get_whatsapp_config()

    def _validate_send_credentials(self) -> None:
        missing: list[str] = []
        if not self.config.access_token:
            missing.append("KRISHISETU_WHATSAPP_ACCESS_TOKEN")
        if not self.config.phone_number_id:
            missing.append("KRISHISETU_WHATSAPP_PHONE_NUMBER_ID")
        if missing:
            raise WhatsAppConfigurationError(
                f"WhatsApp Cloud API credentials are missing: {', '.join(missing)}."
            )

    def _post_messages_api(self, body: dict[str, Any]) -> dict[str, Any]:
        self._validate_send_credentials()
        url = (
            f"https://graph.facebook.com/{self.config.api_version}"
            f"/{self.config.phone_number_id}/messages"
        )
        encoded = json.dumps(body).encode("utf-8")
        last_error: WhatsAppProviderError | None = None

        for attempt in range(self.config.max_retries + 1):
            req = urllib_request.Request(
                url,
                data=encoded,
                method="POST",
                headers={
                    "Authorization": f"Bearer {self.config.access_token}",
                    "Content-Type": "application/json",
                },
            )
            try:
                with urllib_request.urlopen(req, timeout=self.config.timeout_seconds) as resp:
                    raw = resp.read().decode("utf-8")
                    data = json.loads(raw)
                    messages = data.get("messages") or []
                    if not isinstance(messages, list) or not messages or not messages[0].get("id"):
                        raise WhatsAppProviderError(
                            "Meta WhatsApp API response did not include a provider message ID.",
                            error_code="invalid_response",
                            retryable=False,
                        )
                    return {
                        "provider_message_id": str(messages[0]["id"]),
                        "attempts": attempt + 1,
                    }
            except urllib_error.HTTPError as exc:
                err_code = f"http_{exc.code}"
                err_msg = f"Meta WhatsApp API returned HTTP {exc.code}."
                try:
                    err_body = json.loads(exc.read().decode("utf-8", errors="ignore"))
                    meta_err = err_body.get("error") or {}
                    if meta_err.get("code") is not None:
                        err_code = str(meta_err["code"])
                    if meta_err.get("message"):
                        err_msg = str(meta_err["message"])
                except Exception:
                    pass
                retryable = exc.code in {429, 500, 502, 503, 504}
                last_error = WhatsAppProviderError(
                    err_msg,
                    error_code=err_code,
                    retryable=retryable,
                    status_code=exc.code,
                )
            except (TimeoutError, socket.timeout) as exc:
                last_error = WhatsAppProviderError(
                    f"Meta WhatsApp API request timed out: {exc}",
                    error_code="timeout",
                    retryable=True,
                )
            except urllib_error.URLError as exc:
                reason = exc.reason
                is_timeout = isinstance(reason, (TimeoutError, socket.timeout))
                last_error = WhatsAppProviderError(
                    f"Meta WhatsApp API network error: {reason}",
                    error_code="timeout" if is_timeout else "network_error",
                    retryable=True,
                )
            except json.JSONDecodeError as exc:
                last_error = WhatsAppProviderError(
                    f"Malformed JSON from Meta WhatsApp API: {exc}",
                    error_code="invalid_json",
                    retryable=False,
                )

            if last_error and not last_error.retryable:
                raise last_error

        assert last_error is not None
        raise last_error

    def send_template_message(
        self,
        to_number: str,
        template_name: str,
        language_code: str,
        parameters: list[str] | None = None,
    ) -> dict[str, Any]:
        components: list[dict[str, Any]] = []
        if parameters:
            components.append(
                {
                    "type": "body",
                    "parameters": [{"type": "text", "text": str(p)} for p in parameters],
                }
            )
        payload: dict[str, Any] = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to_number.lstrip("+"),
            "type": "template",
            "template": {
                "name": template_name,
                "language": {"code": language_code},
                "components": components,
            },
        }
        return self._post_messages_api(payload)

    def send_text_message(
        self,
        to_number: str,
        text_body: str,
        has_active_user_session: bool = False,
    ) -> dict[str, Any]:
        if not has_active_user_session:
            raise ValueError(
                "Free-form WhatsApp text messages are only permitted within an active user-initiated conversation window."
            )
        payload: dict[str, Any] = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to_number.lstrip("+"),
            "type": "text",
            "text": {"preview_url": False, "body": text_body},
        }
        return self._post_messages_api(payload)
