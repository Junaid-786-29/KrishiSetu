from datetime import datetime, timedelta, timezone
import logging
import os
from threading import Lock
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.models import (
    EmailDelivery,
    Farmer,
    FarmerNotificationPreference,
    NotificationDispatchRun,
    NotificationEvent,
    Scheme,
    WhatsAppDelivery,
)
from app.services.email_service import (
    EmailConfigurationError,
    EmailDeliveryError,
    get_email_config,
    send_notification_via_email,
    validate_farmer_email,
)
from app.services.whatsapp_provider import (
    BaseWhatsAppProvider,
    WhatsAppConfigurationError,
    WhatsAppProviderError,
)
from app.services.whatsapp_service import (
    E164_RE,
    _resolve_template,
    send_notification_via_whatsapp,
)

logger = logging.getLogger("krishisetu.notifications")
_DISPATCH_LOCK = Lock()


def get_dispatcher_config() -> dict[str, Any]:
    return {
        "batch_size": max(1, int(os.getenv("KRISHISETU_NOTIF_BATCH_SIZE", "50"))),
        "max_retries": max(0, int(os.getenv("KRISHISETU_NOTIF_MAX_RETRIES", "3"))),
        "retry_delay_seconds": max(
            1, int(os.getenv("KRISHISETU_NOTIF_RETRY_DELAY_SECONDS", "300"))
        ),
        "public_base_url": os.getenv(
            "KRISHISETU_PUBLIC_BASE_URL", "http://localhost:8000"
        ).rstrip("/"),
    }


def _as_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def resolve_event_template_and_params(
    event: NotificationEvent,
    farmer: Farmer,
    scheme: Scheme,
    public_base_url: str,
) -> tuple[str, list[str]]:
    payload = event.payload or {}
    scheme_url = f"{public_base_url}/schemes/{scheme.id}"
    farmer_name = farmer.full_name
    scheme_name = scheme.name

    if event.event_type == "newly_matched_likely_eligible":
        outcome = event.new_outcome or "likely_eligible"
        return (
            "newly_matched_likely_eligible",
            [farmer_name, scheme_name, f"preliminary:{outcome}", scheme_url],
        )

    if event.event_type == "eligibility_outcome_changed":
        prev_out = event.previous_outcome or "unknown"
        new_out = event.new_outcome or "unknown"
        return (
            "eligibility_outcome_changed",
            [farmer_name, scheme_name, f"preliminary:{prev_out}->{new_out}", scheme_url],
        )

    if event.event_type == "missing_profile_or_document":
        missing_docs = list(payload.get("missing_documents") or []) + list(
            payload.get("unknown_documents") or []
        )
        missing_fields = list(payload.get("missing_fields") or [])
        if missing_docs:
            missing_summary = ", ".join(str(x) for x in missing_docs)
            return (
                "missing_required_documents",
                [farmer_name, scheme_name, missing_summary, scheme_url],
            )
        missing_summary = ", ".join(str(x) for x in missing_fields) or "profile details"
        return (
            "missing_profile_information",
            [farmer_name, scheme_name, missing_summary, scheme_url],
        )

    raise ValueError(f"Unsupported notification event_type: {event.event_type!r}")


def _check_event_eligibility_for_dispatch(
    db: Session,
    event: NotificationEvent,
    farmer: Farmer | None,
    scheme: Scheme | None,
) -> tuple[bool, str | None, FarmerNotificationPreference | None]:
    if farmer is None or scheme is None:
        return False, "Associated farmer or scheme no longer exists.", None
    if farmer.is_synthetic:
        return False, "Synthetic demonstration farmers are excluded from WhatsApp dispatch.", None
    if (
        not scheme.is_active
        or scheme.is_synthetic
        or scheme.operational_status != "active"
        or scheme.last_verified_at is None
    ):
        return False, "Scheme is no longer verified and operationally active.", None

    pref = db.scalar(
        select(FarmerNotificationPreference).where(
            FarmerNotificationPreference.farmer_id == farmer.id
        )
    )
    if pref is None:
        return False, "Farmer has not configured WhatsApp notification preferences.", None
    if pref.opt_out:
        return False, "Farmer has opted out of WhatsApp notifications.", pref
    if not pref.whatsapp_opt_in or not pref.notifications_enabled:
        return False, "Farmer WhatsApp opt-in or notifications preference is disabled.", pref
    if not pref.whatsapp_number or not E164_RE.match(pref.whatsapp_number):
        return False, "Farmer does not have a valid E.164 WhatsApp number.", pref
    if not pref.whatsapp_number_verified:
        return False, "Farmer WhatsApp number is not verified.", pref
    return True, None, pref


def _dispatch_single_event(
    db: Session,
    event: NotificationEvent,
    cfg: dict[str, Any],
    provider: BaseWhatsAppProvider | None,
    now: datetime,
) -> str:
    farmer = db.get(Farmer, event.farmer_id)
    scheme = db.get(Scheme, event.scheme_id)

    wa_outcome = "skipped"
    wa_error: str | None = None
    wa_retryable = False

    existing_wa_sent = db.scalar(
        select(WhatsAppDelivery).where(
            WhatsAppDelivery.notification_event_id == event.id,
            WhatsAppDelivery.delivery_status.in_(["sent", "delivered", "read"]),
        )
    )
    if existing_wa_sent is not None:
        wa_outcome = "already_sent"
    else:
        can_send_wa, wa_skip_reason, pref = _check_event_eligibility_for_dispatch(
            db, event, farmer, scheme
        )
        if not can_send_wa or pref is None or farmer is None or scheme is None:
            wa_outcome = "skipped"
            wa_error = wa_skip_reason
        else:
            try:
                template_event_type, params = resolve_event_template_and_params(
                    event, farmer, scheme, cfg["public_base_url"]
                )
                _resolve_template(db, template_event_type, pref.preferred_language)
                send_notification_via_whatsapp(
                    db=db,
                    notification_event_id=event.id,
                    provider=provider,
                    custom_event_and_params=(template_event_type, params),
                )
                wa_outcome = "sent"
            except WhatsAppProviderError as exc:
                wa_outcome = "failed"
                wa_retryable = exc.retryable
                wa_error = str(exc)
            except (WhatsAppConfigurationError, ValueError) as exc:
                wa_outcome = "failed"
                wa_retryable = False
                wa_error = str(exc)

    email_outcome = "skipped"
    email_error: str | None = None
    email_retryable = False
    email_cfg = get_email_config()
    if email_cfg.enabled and farmer is not None and scheme is not None:
        existing_email_sent = db.scalar(
            select(EmailDelivery).where(
                EmailDelivery.notification_event_id == event.id,
                EmailDelivery.delivery_status == "sent",
            )
        )
        if existing_email_sent is not None:
            email_outcome = "already_sent"
        elif (
            not farmer.is_synthetic
            and scheme.is_active
            and not scheme.is_synthetic
            and scheme.operational_status == "active"
            and scheme.last_verified_at is not None
            and validate_farmer_email(farmer.email)
        ):
            try:
                send_notification_via_email(
                    db=db,
                    event=event,
                    farmer=farmer,
                    scheme=scheme,
                    public_base_url=cfg["public_base_url"],
                    config=email_cfg,
                )
                email_outcome = "sent"
            except EmailDeliveryError as exc:
                email_outcome = "failed"
                email_retryable = exc.retryable
                email_error = str(exc)
            except (EmailConfigurationError, ValueError) as exc:
                email_outcome = "failed"
                email_retryable = False
                email_error = str(exc)

    if wa_outcome == "sent" or email_outcome == "sent":
        event.status = "sent"
        event.dispatched_at = datetime.now(timezone.utc)
        event.next_retry_at = None
        event.last_error = ""
        db.commit()
        return "sent"

    if wa_outcome == "already_sent" or email_outcome == "already_sent":
        event.status = "sent"
        event.dispatched_at = event.dispatched_at or now
        event.last_error = ""
        db.commit()
        return "skipped"

    if wa_outcome == "failed" or email_outcome == "failed":
        combined_err = "; ".join(err for err in (wa_error, email_error) if err)
        event.last_error = combined_err
        retryable = (wa_outcome == "failed" and wa_retryable) or (
            email_outcome == "failed" and email_retryable
        )
        if retryable and event.retry_count < cfg["max_retries"]:
            event.retry_count += 1
            event.status = "failed"
            event.next_retry_at = now + timedelta(
                seconds=cfg["retry_delay_seconds"] * event.retry_count
            )
        else:
            event.status = "failed"
            event.retry_count = cfg["max_retries"]
            event.next_retry_at = None
        db.commit()
        return "failed"

    event.status = "skipped"
    event.last_error = wa_error or "Not eligible for dispatch."
    event.next_retry_at = None
    db.commit()
    return "skipped"


def run_notification_dispatch(
    db: Session,
    trigger_type: str = "manual",
    batch_size: int | None = None,
    provider: BaseWhatsAppProvider | None = None,
    include_retryable_failed: bool = True,
    now: datetime | None = None,
) -> NotificationDispatchRun:
    if not _DISPATCH_LOCK.acquire(blocking=False):
        raise RuntimeError("A notification dispatch run is already in progress.")

    try:
        active_run = db.scalar(
            select(NotificationDispatchRun).where(NotificationDispatchRun.status == "running")
        )
        if active_run is not None:
            raise RuntimeError("A notification dispatch run is already in progress.")

        cfg = get_dispatcher_config()
        resolved_batch_size = batch_size if batch_size is not None else cfg["batch_size"]
        ref_now = _as_utc(now) or datetime.now(timezone.utc)

        run = NotificationDispatchRun(
            trigger_type=trigger_type,
            status="running",
            batch_size=resolved_batch_size,
            started_at=ref_now,
        )
        db.add(run)
        db.commit()
        db.refresh(run)

        try:
            if include_retryable_failed:
                stmt = (
                    select(NotificationEvent)
                    .where(
                        or_(
                            NotificationEvent.status == "pending",
                            (
                                (NotificationEvent.status == "failed")
                                & (NotificationEvent.retry_count < cfg["max_retries"])
                                & (
                                    NotificationEvent.next_retry_at.is_(None)
                                    | (NotificationEvent.next_retry_at <= ref_now)
                                )
                            ),
                        )
                    )
                    .order_by(NotificationEvent.created_at.asc(), NotificationEvent.id.asc())
                    .limit(resolved_batch_size)
                )
            else:
                stmt = (
                    select(NotificationEvent)
                    .where(NotificationEvent.status == "pending")
                    .order_by(NotificationEvent.created_at.asc(), NotificationEvent.id.asc())
                    .limit(resolved_batch_size)
                )

            events = list(db.scalars(stmt).all())
            run.events_scanned = len(events)

            for event in events:
                outcome = _dispatch_single_event(db, event, cfg, provider, ref_now)
                if outcome == "sent":
                    run.events_sent += 1
                elif outcome == "skipped":
                    run.events_skipped += 1
                else:
                    run.events_failed += 1

            run.completed_at = datetime.now(timezone.utc)
            run.status = "completed_with_errors" if run.events_failed > 0 else "completed"
            db.commit()
            db.refresh(run)
            logger.info(
                "notifications.dispatch_completed run_id=%s trigger=%s scanned=%s sent=%s skipped=%s failed=%s",
                run.id,
                trigger_type,
                run.events_scanned,
                run.events_sent,
                run.events_skipped,
                run.events_failed,
            )
            return run
        except SQLAlchemyError as exc:
            db.rollback()
            run.status = "failed"
            run.error_summary = str(exc)
            run.completed_at = datetime.now(timezone.utc)
            db.add(run)
            db.commit()
            db.refresh(run)
            raise
    finally:
        _DISPATCH_LOCK.release()


def retry_failed_notification(
    db: Session,
    event_id: int,
    provider: BaseWhatsAppProvider | None = None,
) -> NotificationEvent:
    event = db.get(NotificationEvent, event_id)
    if event is None:
        raise LookupError(f"NotificationEvent with id={event_id} not found.")
    if event.status == "sent":
        return event
    if event.status != "failed":
        raise ValueError(f"NotificationEvent {event_id} has status={event.status!r} and is not failed.")

    cfg = get_dispatcher_config()
    if event.retry_count >= cfg["max_retries"]:
        raise ValueError(
            f"NotificationEvent {event_id} has reached max retries ({cfg['max_retries']})."
        )

    now = datetime.now(timezone.utc)
    _dispatch_single_event(db, event, cfg, provider, now)
    db.refresh(event)
    return event
