from dataclasses import dataclass
from datetime import datetime, timezone
from email.message import EmailMessage
import os
import re
import smtplib
import socket
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import EligibilityAssessment, EmailDelivery, Farmer, NotificationEvent, Scheme

EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
SYNTHETIC_EMAIL_DOMAINS = frozenset({"example.com", "example.org", "example.net", "invalid", "local"})


class EmailConfigurationError(ValueError):
    pass


class EmailDeliveryError(RuntimeError):
    def __init__(self, message: str, retryable: bool = True) -> None:
        super().__init__(message)
        self.retryable = retryable


@dataclass(frozen=True)
class EmailConfig:
    enabled: bool
    host: str
    port: int
    username: str
    password: str
    sender_from: str
    use_tls: bool
    timeout_seconds: float


def get_email_config() -> EmailConfig:
    username = os.getenv("KRISHISETU_EMAIL_USERNAME", "").strip()
    sender_from = os.getenv("KRISHISETU_EMAIL_FROM", "").strip() or username
    return EmailConfig(
        enabled=os.getenv("KRISHISETU_EMAIL_ENABLED", "false").strip().lower() == "true",
        host=os.getenv("KRISHISETU_EMAIL_HOST", "smtp.gmail.com").strip() or "smtp.gmail.com",
        port=int(os.getenv("KRISHISETU_EMAIL_PORT", "587")),
        username=username,
        password=os.getenv("KRISHISETU_EMAIL_PASSWORD", "").strip(),
        sender_from=sender_from,
        use_tls=os.getenv("KRISHISETU_EMAIL_USE_TLS", "true").strip().lower() == "true",
        timeout_seconds=15.0,
    )


def validate_farmer_email(email: str | None) -> str | None:
    if not email:
        return None
    cleaned = email.strip().lower()
    if not EMAIL_RE.match(cleaned):
        return None
    domain = cleaned.split("@", 1)[1]
    if domain in SYNTHETIC_EMAIL_DOMAINS or "synth" in cleaned:
        return None
    return cleaned


def _sanitize_smtp_error(exc: Exception, cfg: EmailConfig) -> str:
    msg = f"{type(exc).__name__}: {exc}"
    for secret in (cfg.password, cfg.username):
        if secret:
            msg = msg.replace(secret, "[REDACTED]")
    return msg[:500]


def build_scheme_notification_email(
    db: Session,
    event: NotificationEvent,
    farmer: Farmer,
    scheme: Scheme,
    public_base_url: str,
) -> tuple[str, str]:
    assessment = db.scalar(
        select(EligibilityAssessment)
        .where(
            EligibilityAssessment.farmer_id == farmer.id,
            EligibilityAssessment.scheme_id == scheme.id,
            EligibilityAssessment.is_current.is_(True),
        )
        .order_by(EligibilityAssessment.assessed_at.desc(), EligibilityAssessment.id.desc())
        .limit(1)
    )
    outcome = (
        assessment.assessment_status
        if assessment is not None
        else (event.new_outcome or "unassessed")
    )
    explanation = (
        assessment.explanation
        if assessment is not None and assessment.explanation
        else str((event.payload or {}).get("message") or "Preliminary assessment recorded.")
    )
    req_docs = scheme.required_documents or []
    docs_text = (
        "\n".join(f"  - {doc}" for doc in req_docs)
        if req_docs
        else "  - Refer to the official scheme portal for required documents."
    )
    official_link = scheme.application_url or scheme.official_source_url or "Not available"
    portal_link = f"{public_base_url.rstrip('/')}/schemes/{scheme.id}"
    short_desc = (scheme.description or "").strip()
    if len(short_desc) > 280:
        short_desc = short_desc[:277].rstrip() + "..."

    subject = f"KrishiSetu Scheme Update: {scheme.name}"
    body = (
        f"Dear {farmer.full_name},\n\n"
        f"Here is a scheme update from KrishiSetu:\n\n"
        f"Scheme Name: {scheme.name}\n"
        f"Description: {short_desc}\n"
        f"Preliminary Eligibility Result: {outcome}\n"
        f"Eligibility Explanation: {explanation}\n\n"
        f"Required Documents:\n{docs_text}\n\n"
        f"Official Scheme / Application Link: {official_link}\n"
        f"KrishiSetu Scheme Details: {portal_link}\n\n"
        f"Disclaimer: This is a preliminary automated assessment based on available profile details "
        f"and does not constitute official government approval or sanction.\n"
    )
    return subject, body


def send_smtp_email(
    to_email: str,
    subject: str,
    body_text: str,
    config: EmailConfig | None = None,
) -> None:
    cfg = config or get_email_config()
    if not cfg.enabled:
        raise EmailConfigurationError("Email notifications are disabled (KRISHISETU_EMAIL_ENABLED=false).")
    missing: list[str] = []
    if not cfg.host:
        missing.append("KRISHISETU_EMAIL_HOST")
    if not cfg.username:
        missing.append("KRISHISETU_EMAIL_USERNAME")
    if not cfg.password:
        missing.append("KRISHISETU_EMAIL_PASSWORD")
    if not cfg.sender_from:
        missing.append("KRISHISETU_EMAIL_FROM")
    if missing:
        raise EmailConfigurationError(
            f"SMTP email configuration is incomplete: {', '.join(missing)}."
        )

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = cfg.sender_from
    msg["To"] = to_email
    msg.set_content(body_text)

    try:
        with smtplib.SMTP(cfg.host, cfg.port, timeout=cfg.timeout_seconds) as server:
            if cfg.use_tls:
                server.starttls()
            server.login(cfg.username, cfg.password)
            server.send_message(msg)
    except smtplib.SMTPAuthenticationError as exc:
        raise EmailDeliveryError(
            f"SMTP authentication failed: {_sanitize_smtp_error(exc, cfg)}",
            retryable=False,
        ) from exc
    except (smtplib.SMTPException, TimeoutError, socket.timeout, OSError) as exc:
        raise EmailDeliveryError(
            f"SMTP delivery failed: {_sanitize_smtp_error(exc, cfg)}",
            retryable=True,
        ) from exc


def send_notification_via_email(
    db: Session,
    event: NotificationEvent,
    farmer: Farmer,
    scheme: Scheme,
    public_base_url: str,
    config: EmailConfig | None = None,
) -> EmailDelivery:
    if farmer.is_synthetic:
        raise ValueError("Synthetic demonstration farmers are excluded from email dispatch.")
    if (
        not scheme.is_active
        or scheme.is_synthetic
        or scheme.operational_status != "active"
        or scheme.last_verified_at is None
    ):
        raise ValueError("Scheme is not verified and operationally active.")

    valid_email = validate_farmer_email(farmer.email)
    if not valid_email:
        raise ValueError("Farmer does not have a valid non-synthetic email address.")

    idempotency_key = f"email:notif:{event.id}"
    existing = db.scalar(
        select(EmailDelivery).where(EmailDelivery.idempotency_key == idempotency_key)
    )
    if existing is not None and existing.delivery_status == "sent":
        return existing

    subject, body_text = build_scheme_notification_email(
        db=db,
        event=event,
        farmer=farmer,
        scheme=scheme,
        public_base_url=public_base_url,
    )

    delivery = existing or EmailDelivery(
        notification_event_id=event.id,
        farmer_id=farmer.id,
        idempotency_key=idempotency_key,
        recipient_email=valid_email,
        subject=subject,
        delivery_status="queued",
    )
    if existing is None:
        db.add(delivery)
        db.flush()

    try:
        send_smtp_email(
            to_email=valid_email,
            subject=subject,
            body_text=body_text,
            config=config,
        )
        delivery.delivery_status = "sent"
        delivery.attempt_count += 1
        delivery.sent_at = datetime.now(timezone.utc)
        delivery.error_message = ""
        db.commit()
        db.refresh(delivery)
        return delivery
    except (EmailConfigurationError, EmailDeliveryError) as exc:
        delivery.delivery_status = "failed"
        delivery.attempt_count += 1
        delivery.failed_at = datetime.now(timezone.utc)
        delivery.error_message = str(exc)
        db.commit()
        db.refresh(delivery)
        raise
