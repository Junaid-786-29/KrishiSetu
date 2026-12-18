from datetime import datetime, timezone
import hashlib
import hmac
import os
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.models import (
    Farmer,
    FarmerNotificationPreference,
    NotificationEvent,
    User,
    WhatsAppDelivery,
    WhatsAppTemplate,
    WhatsAppWebhookEvent,
)
from app.services.whatsapp_provider import (
    BaseWhatsAppProvider,
    MetaWhatsAppCloudProvider,
    WhatsAppConfigurationError,
    WhatsAppProviderError,
)

E164_RE = re.compile(r"^\+[1-9]\d{7,14}$")
SUPPORTED_LANGUAGES = frozenset({"en", "kn"})
STATUS_RANK = {"queued": 0, "sent": 1, "delivered": 2, "read": 3, "failed": 4}

DEFAULT_TEMPLATE_DEFINITIONS: tuple[dict[str, Any], ...] = (
    {
        "event_type": "newly_matched_likely_eligible",
        "language_code": "en",
        "template_name": "krishisetu_newly_matched_en",
        "expected_param_count": 2,
        "description": "Newly matched verified scheme alert (English).",
    },
    {
        "event_type": "newly_matched_likely_eligible",
        "language_code": "kn",
        "template_name": "krishisetu_newly_matched_kn",
        "expected_param_count": 2,
        "description": "Newly matched verified scheme alert (Kannada).",
    },
    {
        "event_type": "missing_profile_information",
        "language_code": "en",
        "template_name": "krishisetu_missing_profile_en",
        "expected_param_count": 2,
        "description": "Missing farmer profile fields reminder (English).",
    },
    {
        "event_type": "missing_profile_information",
        "language_code": "kn",
        "template_name": "krishisetu_missing_profile_kn",
        "expected_param_count": 2,
        "description": "Missing farmer profile fields reminder (Kannada).",
    },
    {
        "event_type": "missing_required_documents",
        "language_code": "en",
        "template_name": "krishisetu_missing_documents_en",
        "expected_param_count": 2,
        "description": "Missing required documents reminder (English).",
    },
    {
        "event_type": "missing_required_documents",
        "language_code": "kn",
        "template_name": "krishisetu_missing_documents_kn",
        "expected_param_count": 2,
        "description": "Missing required documents reminder (Kannada).",
    },
    {
        "event_type": "eligibility_outcome_changed",
        "language_code": "en",
        "template_name": "krishisetu_outcome_changed_en",
        "expected_param_count": 3,
        "description": "Eligibility outcome changed alert (English).",
    },
    {
        "event_type": "eligibility_outcome_changed",
        "language_code": "kn",
        "template_name": "krishisetu_outcome_changed_kn",
        "expected_param_count": 3,
        "description": "Eligibility outcome changed alert (Kannada).",
    },
)


def validate_whatsapp_number(number: str | None) -> str | None:
    if number is None:
        return None
    cleaned = number.strip().replace(" ", "").replace("-", "")
    if not E164_RE.match(cleaned):
        raise ValueError("whatsapp_number must be in valid E.164 format (e.g., +919876543210).")
    return cleaned


def get_or_create_preference(db: Session, farmer_id: int) -> FarmerNotificationPreference:
    farmer = db.get(Farmer, farmer_id)
    if farmer is None:
        raise LookupError(f"Farmer with id={farmer_id} not found.")

    pref = db.scalar(
        select(FarmerNotificationPreference).where(
            FarmerNotificationPreference.farmer_id == farmer_id
        )
    )
    if pref is not None:
        return pref

    pref = FarmerNotificationPreference(
        farmer_id=farmer_id,
        whatsapp_number=None,
        whatsapp_number_verified=False,
        notifications_enabled=False,
        whatsapp_opt_in=False,
        opt_out=False,
        preferred_language="en",
    )
    try:
        db.add(pref)
        db.commit()
        db.refresh(pref)
        return pref
    except SQLAlchemyError:
        db.rollback()
        raise


def update_farmer_whatsapp_preferences(
    db: Session,
    farmer_id: int,
    whatsapp_number: str | None = None,
    notifications_enabled: bool | None = None,
    whatsapp_opt_in: bool | None = None,
    opt_out: bool | None = None,
    preferred_language: str | None = None,
    consent_source: str = "farmer_portal",
) -> FarmerNotificationPreference:
    farmer = db.get(Farmer, farmer_id)
    if farmer is None:
        raise LookupError(f"Farmer with id={farmer_id} not found.")
    if farmer.is_synthetic and (whatsapp_opt_in is True or notifications_enabled is True):
        raise ValueError("Synthetic demo farmers cannot be opted into WhatsApp notifications.")

    pref = get_or_create_preference(db, farmer_id)
    now = datetime.now(timezone.utc)

    if preferred_language is not None:
        lang = preferred_language.strip().lower()
        if lang not in SUPPORTED_LANGUAGES:
            raise ValueError(f"Unsupported language: {preferred_language!r}. Allowed: en, kn.")
        pref.preferred_language = lang

    if whatsapp_number is not None:
        validated_num = validate_whatsapp_number(whatsapp_number)
        if validated_num != pref.whatsapp_number:
            pref.whatsapp_number = validated_num
            pref.whatsapp_number_verified = False

    if opt_out is True:
        pref.opt_out = True
        pref.opt_out_timestamp = now
        pref.whatsapp_opt_in = False
        pref.notifications_enabled = False
    elif whatsapp_opt_in is True:
        if not pref.whatsapp_number:
            raise ValueError("A valid whatsapp_number is required before opting in.")
        pref.whatsapp_opt_in = True
        pref.opt_out = False
        pref.consent_timestamp = now
        pref.consent_source = consent_source
    elif whatsapp_opt_in is False:
        pref.whatsapp_opt_in = False
        pref.notifications_enabled = False

    if notifications_enabled is not None and opt_out is not True:
        if notifications_enabled and (not pref.whatsapp_opt_in or pref.opt_out):
            raise ValueError("Cannot enable notifications without active WhatsApp opt-in.")
        pref.notifications_enabled = notifications_enabled

    try:
        pref.updated_at = now
        db.commit()
        db.refresh(pref)
        return pref
    except SQLAlchemyError:
        db.rollback()
        raise


def ensure_default_whatsapp_templates(db: Session) -> list[WhatsAppTemplate]:
    existing = {
        (t.event_type, t.language_code): t
        for t in db.scalars(select(WhatsAppTemplate)).all()
    }
    created_any = False
    for item in DEFAULT_TEMPLATE_DEFINITIONS:
        key = (item["event_type"], item["language_code"])
        if key not in existing:
            tpl = WhatsAppTemplate(
                event_type=item["event_type"],
                language_code=item["language_code"],
                template_name=item["template_name"],
                is_configured=False,
                is_approved=False,
                expected_param_count=item["expected_param_count"],
                description=item["description"],
            )
            db.add(tpl)
            created_any = True
    if created_any:
        db.commit()
    return list(
        db.scalars(
            select(WhatsAppTemplate).order_by(
                WhatsAppTemplate.event_type.asc(), WhatsAppTemplate.language_code.asc()
            )
        ).all()
    )


def upsert_whatsapp_template(
    db: Session,
    event_type: str,
    language_code: str,
    template_name: str,
    is_configured: bool,
    is_approved: bool,
    expected_param_count: int,
    admin_user: User,
    description: str = "",
) -> WhatsAppTemplate:
    if admin_user.role != "admin":
        raise PermissionError("Only an administrator can manage WhatsApp templates.")
    lang = language_code.strip().lower()
    if lang not in SUPPORTED_LANGUAGES:
        raise ValueError(f"Unsupported language_code: {language_code!r}")
    if is_approved and not is_configured:
        raise ValueError("A template must be configured before marking it as Meta-approved.")

    tpl = db.scalar(
        select(WhatsAppTemplate).where(
            WhatsAppTemplate.event_type == event_type,
            WhatsAppTemplate.language_code == lang,
        )
    )
    now = datetime.now(timezone.utc)
    try:
        if tpl is None:
            tpl = WhatsAppTemplate(
                event_type=event_type,
                language_code=lang,
                template_name=template_name.strip(),
                is_configured=is_configured,
                is_approved=is_approved,
                expected_param_count=expected_param_count,
                description=description,
                updated_by_user_id=admin_user.id,
            )
            db.add(tpl)
        else:
            tpl.template_name = template_name.strip()
            tpl.is_configured = is_configured
            tpl.is_approved = is_approved
            tpl.expected_param_count = expected_param_count
            if description:
                tpl.description = description
            tpl.updated_by_user_id = admin_user.id
            tpl.updated_at = now
        db.commit()
        db.refresh(tpl)
        return tpl
    except SQLAlchemyError:
        db.rollback()
        raise


def _resolve_template(
    db: Session,
    event_type: str,
    language_code: str,
) -> WhatsAppTemplate:
    tpl = db.scalar(
        select(WhatsAppTemplate).where(
            WhatsAppTemplate.event_type == event_type,
            WhatsAppTemplate.language_code == language_code,
        )
    )
    if tpl is None:
        raise ValueError(
            f"No WhatsApp template defined for event_type={event_type!r} and language={language_code!r}."
        )
    if not tpl.is_configured or not tpl.is_approved:
        raise ValueError(
            f"WhatsApp template {tpl.template_name!r} is not configured and Meta-approved."
        )
    return tpl


def _assert_farmer_consent(db: Session, farmer: Farmer) -> FarmerNotificationPreference:
    if farmer.is_synthetic:
        raise ValueError("Cannot send WhatsApp messages to synthetic demonstration farmers.")
    pref = db.scalar(
        select(FarmerNotificationPreference).where(
            FarmerNotificationPreference.farmer_id == farmer.id
        )
    )
    if pref is None:
        raise ValueError("Farmer has not provided explicit WhatsApp notification consent.")
    if pref.opt_out:
        raise ValueError("Farmer has opted out of WhatsApp notifications.")
    if not pref.whatsapp_opt_in or not pref.notifications_enabled:
        raise ValueError("Farmer WhatsApp consent or notifications preference is not enabled.")
    if not pref.whatsapp_number or not E164_RE.match(pref.whatsapp_number):
        raise ValueError("Farmer does not have a valid WhatsApp number configured.")
    return pref


def _build_event_template_params(event: NotificationEvent) -> tuple[str, list[str]]:
    payload = event.payload or {}
    scheme_name = str(payload.get("scheme_name") or "KrishiSetu Scheme")
    if event.event_type == "newly_matched_likely_eligible":
        return event.event_type, [scheme_name, str(payload.get("message") or "Preliminary match")]
    if event.event_type == "eligibility_outcome_changed":
        return event.event_type, [
            scheme_name,
            str(event.previous_outcome or "unknown"),
            str(event.new_outcome or "unknown"),
        ]
    if event.event_type == "missing_profile_or_document":
        missing_docs = payload.get("missing_documents") or payload.get("unknown_documents") or []
        missing_fields = payload.get("missing_fields") or []
        if missing_docs:
            return "missing_required_documents", [scheme_name, ", ".join(str(x) for x in missing_docs)]
        return "missing_profile_information", [
            scheme_name,
            ", ".join(str(x) for x in missing_fields) or "profile details",
        ]
    return event.event_type, [scheme_name]


def send_notification_via_whatsapp(
    db: Session,
    notification_event_id: int,
    provider: BaseWhatsAppProvider | None = None,
    custom_event_and_params: tuple[str, list[str]] | None = None,
) -> WhatsAppDelivery:
    event = db.get(NotificationEvent, notification_event_id)
    if event is None:
        raise LookupError(f"NotificationEvent with id={notification_event_id} not found.")
    farmer = db.get(Farmer, event.farmer_id)
    if farmer is None:
        raise LookupError(f"Farmer with id={event.farmer_id} not found.")

    pref = _assert_farmer_consent(db, farmer)
    if custom_event_and_params is not None:
        template_event_type, parameters = custom_event_and_params
    else:
        template_event_type, parameters = _build_event_template_params(event)
    tpl = _resolve_template(db, template_event_type, pref.preferred_language)

    idempotency_key = f"notif:{event.id}:{tpl.template_name}:{pref.preferred_language}"
    existing = db.scalar(
        select(WhatsAppDelivery).where(WhatsAppDelivery.idempotency_key == idempotency_key)
    )
    if existing is not None and existing.delivery_status in {"sent", "delivered", "read"}:
        return existing

    resolved_provider = provider or MetaWhatsAppCloudProvider()
    now = datetime.now(timezone.utc)

    delivery = existing or WhatsAppDelivery(
        notification_event_id=event.id,
        farmer_id=farmer.id,
        idempotency_key=idempotency_key,
        recipient_number=pref.whatsapp_number,
        message_type="template",
        template_name=tpl.template_name,
        language_code=tpl.language_code,
        template_parameters=parameters,
        delivery_status="queued",
        queued_at=now,
    )
    if existing is None:
        db.add(delivery)
        db.flush()

    try:
        res = resolved_provider.send_template_message(
            to_number=pref.whatsapp_number,
            template_name=tpl.template_name,
            language_code=tpl.language_code,
            parameters=parameters,
        )
        delivery.provider_message_id = res["provider_message_id"]
        delivery.attempt_count += int(res.get("attempts", 1))
        delivery.delivery_status = "sent"
        delivery.sent_at = datetime.now(timezone.utc)
        delivery.error_code = None
        delivery.error_message = ""
        event.status = "sent"
        db.commit()
        db.refresh(delivery)
        return delivery
    except (WhatsAppConfigurationError, WhatsAppProviderError) as exc:
        delivery.attempt_count += 1
        delivery.delivery_status = "failed"
        delivery.failed_at = datetime.now(timezone.utc)
        delivery.error_code = getattr(exc, "error_code", "configuration_error")
        delivery.error_message = str(exc)
        db.commit()
        db.refresh(delivery)
        raise


def send_controlled_test_message(
    db: Session,
    to_number: str,
    template_event_type: str,
    language_code: str,
    parameters: list[str],
    explicit_consent_confirmed: bool,
    admin_user: User,
    idempotency_key: str | None = None,
    provider: BaseWhatsAppProvider | None = None,
) -> WhatsAppDelivery:
    if admin_user.role != "admin":
        raise PermissionError("Only an administrator can perform a controlled test send.")
    if not explicit_consent_confirmed:
        raise ValueError("Explicit recipient consent confirmation is required for a test send.")

    validated_num = validate_whatsapp_number(to_number)
    assert validated_num is not None
    lang = language_code.strip().lower()
    tpl = _resolve_template(db, template_event_type, lang)

    key = idempotency_key or (
        f"test:{validated_num}:{tpl.template_name}:{lang}:"
        f"{hashlib.sha256('|'.join(parameters).encode('utf-8')).hexdigest()[:12]}"
    )
    existing = db.scalar(select(WhatsAppDelivery).where(WhatsAppDelivery.idempotency_key == key))
    if existing is not None and existing.delivery_status in {"sent", "delivered", "read"}:
        return existing

    resolved_provider = provider or MetaWhatsAppCloudProvider()
    now = datetime.now(timezone.utc)
    delivery = existing or WhatsAppDelivery(
        notification_event_id=None,
        farmer_id=None,
        idempotency_key=key,
        recipient_number=validated_num,
        message_type="template",
        template_name=tpl.template_name,
        language_code=tpl.language_code,
        template_parameters=parameters,
        delivery_status="queued",
        queued_at=now,
    )
    if existing is None:
        db.add(delivery)
        db.flush()

    try:
        res = resolved_provider.send_template_message(
            to_number=validated_num,
            template_name=tpl.template_name,
            language_code=tpl.language_code,
            parameters=parameters,
        )
        delivery.provider_message_id = res["provider_message_id"]
        delivery.attempt_count += int(res.get("attempts", 1))
        delivery.delivery_status = "sent"
        delivery.sent_at = datetime.now(timezone.utc)
        delivery.error_code = None
        delivery.error_message = ""
        db.commit()
        db.refresh(delivery)
        return delivery
    except (WhatsAppConfigurationError, WhatsAppProviderError) as exc:
        delivery.attempt_count += 1
        delivery.delivery_status = "failed"
        delivery.failed_at = datetime.now(timezone.utc)
        delivery.error_code = getattr(exc, "error_code", "configuration_error")
        delivery.error_message = str(exc)
        db.commit()
        db.refresh(delivery)
        raise


def verify_webhook_signature(raw_body: bytes, signature_header: str | None, app_secret: str) -> bool:
    if not app_secret or not signature_header or not signature_header.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(
        app_secret.encode("utf-8"), raw_body, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected, signature_header.strip())


def resolve_whatsapp_farmer(db: Session, sender_number: str) -> Farmer | None:
    cleaned = sender_number.strip().replace(" ", "").replace("-", "")
    if not cleaned or "SYNTH-MOB-" in cleaned.upper():
        return None
    normalized = cleaned if cleaned.startswith("+") else f"+{cleaned}"
    if not E164_RE.match(normalized):
        return None

    test_phone = os.getenv("KRISHISETU_WHATSAPP_TEST_PHONE", "").strip()
    test_farmer_id_raw = os.getenv("KRISHISETU_WHATSAPP_TEST_FARMER_ID", "").strip()
    if test_phone and test_farmer_id_raw:
        norm_test = test_phone if test_phone.startswith("+") else f"+{test_phone}"
        if normalized == norm_test:
            try:
                test_farmer = db.get(Farmer, int(test_farmer_id_raw))
            except ValueError:
                test_farmer = None
            if test_farmer is not None and not test_farmer.is_synthetic:
                return test_farmer
            return None

    pref = db.scalar(
        select(FarmerNotificationPreference).where(
            FarmerNotificationPreference.whatsapp_number == normalized,
            FarmerNotificationPreference.whatsapp_number_verified.is_(True),
            FarmerNotificationPreference.whatsapp_opt_in.is_(True),
            FarmerNotificationPreference.opt_out.is_(False),
        )
    )
    if pref is None:
        return None
    farmer = db.get(Farmer, pref.farmer_id)
    if farmer is None or farmer.is_synthetic:
        return None
    return farmer


def process_webhook_payload(
    db: Session,
    payload: dict[str, Any],
    provider: BaseWhatsAppProvider | None = None,
) -> dict[str, int]:
    if payload.get("object") != "whatsapp_business_account":
        raise ValueError("Invalid WhatsApp webhook payload object.")

    entries = payload.get("entry")
    if not isinstance(entries, list):
        raise ValueError("Invalid WhatsApp webhook payload: 'entry' must be a list.")

    from app.services.conversation_service import get_localized_text, handle_incoming_message

    resolved_provider = provider or MetaWhatsAppCloudProvider()
    processed = 0
    duplicates = 0
    updated_deliveries = 0
    inbound_messages_processed = 0

    for entry in entries:
        for change in entry.get("changes") or []:
            value = change.get("value") or {}
            for st in value.get("statuses") or []:
                msg_id = str(st.get("id") or "").strip()
                status_val = str(st.get("status") or "").strip().lower()
                ts = str(st.get("timestamp") or "").strip()
                if not msg_id or status_val not in {"sent", "delivered", "read", "failed"}:
                    continue

                dedup_key = f"{msg_id}:{status_val}:{ts}"
                if db.scalar(
                    select(WhatsAppWebhookEvent.id).where(
                        WhatsAppWebhookEvent.dedup_key == dedup_key
                    )
                ):
                    duplicates += 1
                    continue

                errors = st.get("errors") or []
                err_code = str(errors[0].get("code")) if errors and isinstance(errors[0], dict) else None
                err_title = (
                    str(errors[0].get("title") or errors[0].get("message") or "")
                    if errors and isinstance(errors[0], dict)
                    else ""
                )

                wh_event = WhatsAppWebhookEvent(
                    dedup_key=dedup_key,
                    provider_message_id=msg_id,
                    status=status_val,
                    status_timestamp=ts,
                    raw_summary={"id": msg_id, "status": status_val, "timestamp": ts},
                )
                try:
                    with db.begin_nested():
                        db.add(wh_event)
                        db.flush()
                except IntegrityError:
                    duplicates += 1
                    continue

                processed += 1
                delivery = db.scalar(
                    select(WhatsAppDelivery).where(
                        WhatsAppDelivery.provider_message_id == msg_id
                    )
                )
                if delivery is not None:
                    now = datetime.now(timezone.utc)
                    current_rank = STATUS_RANK.get(delivery.delivery_status, 0)
                    new_rank = STATUS_RANK.get(status_val, 0)
                    if status_val == "failed":
                        delivery.delivery_status = "failed"
                        delivery.failed_at = now
                        delivery.error_code = err_code or "webhook_failed"
                        delivery.error_message = err_title or "Delivery failed per webhook."
                        updated_deliveries += 1
                    elif new_rank > current_rank and delivery.delivery_status != "failed":
                        delivery.delivery_status = status_val
                        if status_val == "sent" and delivery.sent_at is None:
                            delivery.sent_at = now
                        elif status_val == "delivered":
                            delivery.delivered_at = now
                        elif status_val == "read":
                            if delivery.delivered_at is None:
                                delivery.delivered_at = now
                            delivery.read_at = now
                        updated_deliveries += 1

            for msg in value.get("messages") or []:
                msg_id = str(msg.get("id") or "").strip()
                sender = str(msg.get("from") or "").strip()
                msg_type = str(msg.get("type") or "").strip().lower()
                ts = str(msg.get("timestamp") or "").strip()
                if not msg_id or not sender:
                    continue

                dedup_key = f"msg:{msg_id}"
                if db.scalar(
                    select(WhatsAppWebhookEvent.id).where(
                        WhatsAppWebhookEvent.dedup_key == dedup_key
                    )
                ):
                    duplicates += 1
                    continue

                wh_event = WhatsAppWebhookEvent(
                    dedup_key=dedup_key,
                    provider_message_id=msg_id,
                    status=f"inbound_{msg_type or 'unknown'}",
                    status_timestamp=ts,
                    raw_summary={"id": msg_id, "type": msg_type, "timestamp": ts},
                )
                try:
                    with db.begin_nested():
                        db.add(wh_event)
                        db.flush()
                except IntegrityError:
                    duplicates += 1
                    continue

                processed += 1
                inbound_messages_processed += 1
                farmer = resolve_whatsapp_farmer(db, sender)

                if msg_type != "text":
                    reply_text = (
                        get_localized_text("en", "unsupported_media")
                        if farmer is not None
                        else get_localized_text("en", "unlinked_whatsapp")
                    )
                else:
                    body = str((msg.get("text") or {}).get("body") or "").strip()
                    conv_res = handle_incoming_message(
                        db=db,
                        channel="whatsapp",
                        farmer=farmer,
                        message_text=body or "help",
                        external_contact=sender if sender.startswith("+") else f"+{sender}",
                        external_message_id=msg_id,
                    )
                    reply_text = conv_res.get("reply_text") or ""

                if reply_text:
                    try:
                        resolved_provider.send_text_message(
                            to_number=sender,
                            text_body=reply_text,
                            has_active_user_session=True,
                        )
                    except (WhatsAppConfigurationError, WhatsAppProviderError, ValueError):
                        pass

    db.commit()
    return {
        "processed_events": processed,
        "duplicate_events": duplicates,
        "updated_deliveries": updated_deliveries,
        "inbound_messages_processed": inbound_messages_processed,
    }
