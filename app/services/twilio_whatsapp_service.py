import base64
from dataclasses import dataclass
import hashlib
import hmac
import json
import os
import socket
from typing import Any
from urllib import error as urllib_error
from urllib import parse as urllib_parse
from urllib import request as urllib_request


class TwilioConfigurationError(ValueError):
    pass


class TwilioProviderError(RuntimeError):
    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class TwilioConfig:
    account_sid: str
    auth_token: str
    whatsapp_from: str
    webhook_url_override: str
    timeout_seconds: float


def get_twilio_config() -> TwilioConfig:
    return TwilioConfig(
        account_sid=os.getenv("KRISHISETU_TWILIO_ACCOUNT_SID", "").strip(),
        auth_token=os.getenv("KRISHISETU_TWILIO_AUTH_TOKEN", "").strip(),
        whatsapp_from=os.getenv("KRISHISETU_TWILIO_WHATSAPP_FROM", "").strip(),
        webhook_url_override=os.getenv("KRISHISETU_TWILIO_WEBHOOK_URL", "").strip(),
        timeout_seconds=max(1.0, float(os.getenv("KRISHISETU_WHATSAPP_TIMEOUT_SECONDS", "15"))),
    )


def normalize_twilio_whatsapp_number(value: str) -> str:
    cleaned = value.strip()
    if cleaned.lower().startswith("whatsapp:"):
        cleaned = cleaned[9:].strip()
    cleaned = cleaned.replace(" ", "").replace("-", "")
    if cleaned and not cleaned.startswith("+"):
        cleaned = f"+{cleaned}"
    return cleaned


def format_twilio_whatsapp_address(e164_number: str) -> str:
    cleaned = e164_number.strip()
    if cleaned.lower().startswith("whatsapp:"):
        return cleaned
    return f"whatsapp:{cleaned}"


def compute_twilio_signature(url: str, params: dict[str, str], auth_token: str) -> str:
    data = url + "".join(f"{key}{params[key]}" for key in sorted(params.keys()))
    digest = hmac.new(auth_token.encode("utf-8"), data.encode("utf-8"), hashlib.sha1).digest()
    return base64.b64encode(digest).decode("ascii")


def validate_twilio_signature(
    url: str,
    params: dict[str, str],
    signature_header: str | None,
    auth_token: str,
) -> bool:
    if not auth_token or not signature_header:
        return False
    expected = compute_twilio_signature(url, params, auth_token)
    return hmac.compare_digest(expected, signature_header.strip())


def send_twilio_whatsapp_message(
    to_number: str,
    body_text: str,
    config: TwilioConfig | None = None,
) -> dict[str, Any]:
    cfg = config or get_twilio_config()
    missing: list[str] = []
    if not cfg.account_sid:
        missing.append("KRISHISETU_TWILIO_ACCOUNT_SID")
    if not cfg.auth_token:
        missing.append("KRISHISETU_TWILIO_AUTH_TOKEN")
    if not cfg.whatsapp_from:
        missing.append("KRISHISETU_TWILIO_WHATSAPP_FROM")
    if missing:
        raise TwilioConfigurationError(
            f"Twilio WhatsApp credentials are missing: {', '.join(missing)}."
        )

    url = f"https://api.twilio.com/2010-04-01/Accounts/{cfg.account_sid}/Messages.json"
    form_data = urllib_parse.urlencode(
        {
            "From": format_twilio_whatsapp_address(cfg.whatsapp_from),
            "To": format_twilio_whatsapp_address(normalize_twilio_whatsapp_number(to_number)),
            "Body": body_text,
        }
    ).encode("utf-8")

    basic_token = base64.b64encode(
        f"{cfg.account_sid}:{cfg.auth_token}".encode("utf-8")
    ).decode("ascii")

    req = urllib_request.Request(
        url,
        data=form_data,
        method="POST",
        headers={
            "Authorization": f"Basic {basic_token}",
            "Content-Type": "application/x-www-form-urlencoded",
        },
    )
    try:
        with urllib_request.urlopen(req, timeout=cfg.timeout_seconds) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return {
                "provider_message_id": str(data.get("sid") or ""),
                "status": str(data.get("status") or "queued"),
            }
    except urllib_error.HTTPError as exc:
        raise TwilioProviderError(
            f"Twilio API returned HTTP {exc.code}.", status_code=exc.code
        ) from exc
    except (TimeoutError, socket.timeout, urllib_error.URLError) as exc:
        raise TwilioProviderError(f"Twilio API network/timeout error: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise TwilioProviderError(f"Malformed JSON from Twilio API: {exc}") from exc
