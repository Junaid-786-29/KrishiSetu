from datetime import datetime
import hmac
import json
from typing import Any
from urllib import parse as urllib_parse

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies.auth import assert_farmer_access, require_roles
from app.models import (
    NotificationDispatchRun,
    NotificationEvent,
    User,
    WhatsAppDelivery,
    WhatsAppWebhookEvent,
)
from app.services.conversation_service import get_localized_text, handle_incoming_message
from app.services.notification_dispatcher import (
    retry_failed_notification,
    run_notification_dispatch,
)
from app.services.notification_scheduler import notification_scheduler
from app.services.twilio_whatsapp_service import (
    TwilioConfigurationError,
    TwilioProviderError,
    get_twilio_config,
    normalize_twilio_whatsapp_number,
    send_twilio_whatsapp_message,
    validate_twilio_signature,
)
from app.services.whatsapp_provider import (
    WhatsAppConfigurationError,
    WhatsAppProviderError,
    get_sanitized_whatsapp_status,
    get_whatsapp_config,
)
from app.services.whatsapp_service import (
    ensure_default_whatsapp_templates,
    get_or_create_preference,
    process_webhook_payload,
    resolve_whatsapp_farmer,
    send_controlled_test_message,
    update_farmer_whatsapp_preferences,
    upsert_whatsapp_template,
    verify_webhook_signature,
)

router = APIRouter(tags=["whatsapp"])


class WhatsAppPreferenceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    farmer_id: int
    whatsapp_number: str | None
    whatsapp_number_verified: bool
    notifications_enabled: bool
    whatsapp_opt_in: bool
    consent_timestamp: datetime | None
    consent_source: str | None
    opt_out: bool
    opt_out_timestamp: datetime | None
    preferred_language: str
    updated_at: datetime


class WhatsAppPreferenceUpdateRequest(BaseModel):
    whatsapp_number: str | None = Field(default=None, max_length=24)
    notifications_enabled: bool | None = None
    whatsapp_opt_in: bool | None = None
    opt_out: bool | None = None
    preferred_language: str | None = Field(default=None, max_length=8)


class WhatsAppTemplateResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    event_type: str
    language_code: str
    template_name: str
    is_configured: bool
    is_approved: bool
    expected_param_count: int
    description: str
    updated_at: datetime


class WhatsAppTemplateUpsertRequest(BaseModel):
    event_type: str = Field(min_length=2, max_length=48)
    language_code: str = Field(default="en", min_length=2, max_length=16)
    template_name: str = Field(min_length=2, max_length=128)
    is_configured: bool = True
    is_approved: bool = False
    expected_param_count: int = Field(default=2, ge=0, le=10)
    description: str = ""


class WhatsAppDeliveryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    notification_event_id: int | None
    farmer_id: int | None
    idempotency_key: str
    recipient_number: str
    message_type: str
    template_name: str | None
    language_code: str | None
    template_parameters: list[str]
    provider_message_id: str | None
    delivery_status: str
    attempt_count: int
    error_code: str | None
    error_message: str
    queued_at: datetime
    sent_at: datetime | None
    delivered_at: datetime | None
    read_at: datetime | None
    failed_at: datetime | None


class WhatsAppTestSendRequest(BaseModel):
    to_number: str = Field(min_length=8, max_length=24)
    template_event_type: str = Field(min_length=2, max_length=48)
    language_code: str = Field(default="en", min_length=2, max_length=16)
    parameters: list[str] = Field(default_factory=list)
    explicit_consent_confirmed: bool = False


@router.get(
    "/api/whatsapp/farmers/{farmer_id}/preferences",
    response_model=WhatsAppPreferenceResponse,
)
def get_farmer_whatsapp_preferences_endpoint(
    farmer_id: int,
    current_user: User = Depends(require_roles("farmer", "admin")),
    db: Session = Depends(get_db),
) -> WhatsAppPreferenceResponse:
    assert_farmer_access(current_user, farmer_id)
    try:
        pref = get_or_create_preference(db, farmer_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return WhatsAppPreferenceResponse.model_validate(pref)


@router.put(
    "/api/whatsapp/farmers/{farmer_id}/preferences",
    response_model=WhatsAppPreferenceResponse,
)
def update_farmer_whatsapp_preferences_endpoint(
    farmer_id: int,
    payload: WhatsAppPreferenceUpdateRequest,
    current_user: User = Depends(require_roles("farmer", "admin")),
    db: Session = Depends(get_db),
) -> WhatsAppPreferenceResponse:
    assert_farmer_access(current_user, farmer_id)
    try:
        pref = update_farmer_whatsapp_preferences(
            db=db,
            farmer_id=farmer_id,
            whatsapp_number=payload.whatsapp_number,
            notifications_enabled=payload.notifications_enabled,
            whatsapp_opt_in=payload.whatsapp_opt_in,
            opt_out=payload.opt_out,
            preferred_language=payload.preferred_language,
            consent_source="farmer_portal" if current_user.role == "farmer" else "admin_portal",
        )
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return WhatsAppPreferenceResponse.model_validate(pref)


@router.get("/api/admin/whatsapp/status")
def get_admin_whatsapp_status_endpoint(
    _admin: User = Depends(require_roles("admin")),
) -> dict[str, Any]:
    return get_sanitized_whatsapp_status()


@router.get("/api/admin/whatsapp/templates", response_model=list[WhatsAppTemplateResponse])
def list_whatsapp_templates_endpoint(
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> list[WhatsAppTemplateResponse]:
    templates = ensure_default_whatsapp_templates(db)
    return [WhatsAppTemplateResponse.model_validate(t) for t in templates]


@router.put("/api/admin/whatsapp/templates", response_model=WhatsAppTemplateResponse)
def upsert_whatsapp_template_endpoint(
    payload: WhatsAppTemplateUpsertRequest,
    admin_user: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> WhatsAppTemplateResponse:
    try:
        tpl = upsert_whatsapp_template(
            db=db,
            event_type=payload.event_type,
            language_code=payload.language_code,
            template_name=payload.template_name,
            is_configured=payload.is_configured,
            is_approved=payload.is_approved,
            expected_param_count=payload.expected_param_count,
            admin_user=admin_user,
            description=payload.description,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return WhatsAppTemplateResponse.model_validate(tpl)


@router.get("/api/admin/whatsapp/deliveries", response_model=list[WhatsAppDeliveryResponse])
def list_whatsapp_deliveries_endpoint(
    limit: int = Query(default=50, ge=1, le=200),
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> list[WhatsAppDeliveryResponse]:
    rows = list(
        db.scalars(
            select(WhatsAppDelivery).order_by(WhatsAppDelivery.id.desc()).limit(limit)
        ).all()
    )
    return [WhatsAppDeliveryResponse.model_validate(r) for r in rows]


@router.post("/api/admin/whatsapp/test-send", response_model=WhatsAppDeliveryResponse)
def admin_whatsapp_test_send_endpoint(
    payload: WhatsAppTestSendRequest,
    admin_user: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> WhatsAppDeliveryResponse:
    try:
        delivery = send_controlled_test_message(
            db=db,
            to_number=payload.to_number,
            template_event_type=payload.template_event_type,
            language_code=payload.language_code,
            parameters=payload.parameters,
            explicit_consent_confirmed=payload.explicit_consent_confirmed,
            admin_user=admin_user,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except (ValueError, WhatsAppConfigurationError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except WhatsAppProviderError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
    return WhatsAppDeliveryResponse.model_validate(delivery)


@router.get("/api/whatsapp/webhook")
def verify_whatsapp_webhook_endpoint(
    hub_mode: str | None = Query(default=None, alias="hub.mode"),
    hub_verify_token: str | None = Query(default=None, alias="hub.verify_token"),
    hub_challenge: str | None = Query(default=None, alias="hub.challenge"),
) -> Response:
    cfg = get_whatsapp_config()
    if (
        hub_mode != "subscribe"
        or not cfg.webhook_verify_token
        or not hub_verify_token
        or not hmac.compare_digest(cfg.webhook_verify_token, hub_verify_token)
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Webhook verification failed.",
        )
    return Response(content=hub_challenge or "", media_type="text/plain")


@router.post("/api/whatsapp/webhook")
async def receive_whatsapp_webhook_endpoint(
    request: Request,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    raw_body = await request.body()
    cfg = get_whatsapp_config()
    signature = request.headers.get("X-Hub-Signature-256")
    if not verify_webhook_signature(raw_body, signature, cfg.app_secret):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid or missing webhook signature.",
        )
    try:
        payload = json.loads(raw_body.decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("Webhook payload must be a JSON object.")
        result = process_webhook_payload(db, payload)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return {"status": "ok", **result}


def _resolve_external_twilio_url(request: Request, override_url: str) -> str:
    if override_url:
        return override_url
    proto = request.headers.get("X-Forwarded-Proto") or request.url.scheme
    host = request.headers.get("X-Forwarded-Host") or request.headers.get("Host") or request.url.netloc
    path = request.url.path
    query = f"?{request.url.query}" if request.url.query else ""
    return f"{proto}://{host}{path}{query}"


@router.post("/api/whatsapp/twilio/webhook")
async def receive_twilio_whatsapp_webhook_endpoint(
    request: Request,
    db: Session = Depends(get_db),
) -> Response:
    raw_body = await request.body()
    try:
        parsed_qs = urllib_parse.parse_qs(raw_body.decode("utf-8"), keep_blank_values=True)
    except UnicodeDecodeError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid form encoding."
        ) from exc

    params = {k: vals[-1] for k, vals in parsed_qs.items() if vals}
    cfg = get_twilio_config()
    external_url = _resolve_external_twilio_url(request, cfg.webhook_url_override)
    signature = request.headers.get("X-Twilio-Signature")
    if not validate_twilio_signature(external_url, params, signature, cfg.auth_token):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid or missing Twilio webhook signature.",
        )

    message_sid = str(params.get("MessageSid") or "").strip()
    raw_from = str(params.get("From") or "").strip()
    body_text = str(params.get("Body") or "").strip()
    num_media = int(str(params.get("NumMedia") or "0") or "0")

    if not message_sid or not raw_from:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing required Twilio parameters (MessageSid, From).",
        )

    sender_e164 = normalize_twilio_whatsapp_number(raw_from)
    dedup_key = f"twilio_msg:{message_sid}"
    if db.scalar(select(WhatsAppWebhookEvent.id).where(WhatsAppWebhookEvent.dedup_key == dedup_key)):
        return Response(content="<Response/>", media_type="application/xml")

    wh_event = WhatsAppWebhookEvent(
        dedup_key=dedup_key,
        provider_message_id=message_sid,
        status="twilio_inbound",
        status_timestamp=None,
        raw_summary={"sid": message_sid, "num_media": num_media},
    )
    try:
        with db.begin_nested():
            db.add(wh_event)
            db.flush()
    except IntegrityError:
        return Response(content="<Response/>", media_type="application/xml")

    farmer = resolve_whatsapp_farmer(db, sender_e164)
    if num_media > 0 and not body_text:
        reply_text = (
            get_localized_text("en", "unsupported_media")
            if farmer is not None
            else get_localized_text("en", "unlinked_whatsapp")
        )
    else:
        conv_res = handle_incoming_message(
            db=db,
            channel="whatsapp",
            farmer=farmer,
            message_text=body_text or "help",
            external_contact=sender_e164,
            external_message_id=message_sid,
        )
        reply_text = conv_res.get("reply_text") or ""

    db.commit()

    if reply_text:
        try:
            send_twilio_whatsapp_message(
                to_number=sender_e164,
                body_text=reply_text,
                config=cfg,
            )
        except (TwilioConfigurationError, TwilioProviderError):
            pass

    return Response(content="<Response/>", media_type="application/xml")


class DispatchRunResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    trigger_type: str
    status: str
    batch_size: int
    events_scanned: int
    events_sent: int
    events_skipped: int
    events_failed: int
    error_summary: str
    started_at: datetime
    completed_at: datetime | None


class AdminNotificationEventResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    farmer_id: int
    scheme_id: int
    event_type: str
    status: str
    retry_count: int
    next_retry_at: datetime | None
    last_error: str
    dispatched_at: datetime | None
    created_at: datetime


class FarmerNotificationDeliveryItem(BaseModel):
    event_id: int
    scheme_id: int
    event_type: str
    event_status: str
    scheme_name: str
    delivery_status: str | None
    sent_at: datetime | None
    delivered_at: datetime | None
    read_at: datetime | None
    failed_at: datetime | None
    created_at: datetime


class FarmerNotificationStatusSummary(BaseModel):
    farmer_id: int
    whatsapp_opt_in: bool
    notifications_enabled: bool
    opt_out: bool
    whatsapp_number_verified: bool
    preferred_language: str
    items: list[FarmerNotificationDeliveryItem]


@router.post("/api/admin/notifications/dispatch", response_model=DispatchRunResponse)
def trigger_notification_dispatch_endpoint(
    batch_size: int | None = Query(default=None, ge=1, le=500),
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> DispatchRunResponse:
    try:
        run = run_notification_dispatch(
            db=db,
            trigger_type="manual",
            batch_size=batch_size,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    return DispatchRunResponse.model_validate(run)


@router.get("/api/admin/notifications/dispatch-runs")
def list_notification_dispatch_runs_endpoint(
    limit: int = Query(default=20, ge=1, le=100),
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    runs = list(
        db.scalars(
            select(NotificationDispatchRun)
            .order_by(NotificationDispatchRun.id.desc())
            .limit(limit)
        ).all()
    )
    return {
        "scheduler": notification_scheduler.status(),
        "runs": [DispatchRunResponse.model_validate(r) for r in runs],
    }


@router.get(
    "/api/admin/notifications/pending",
    response_model=list[AdminNotificationEventResponse],
)
def list_pending_notifications_endpoint(
    limit: int = Query(default=50, ge=1, le=200),
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> list[AdminNotificationEventResponse]:
    rows = list(
        db.scalars(
            select(NotificationEvent)
            .where(NotificationEvent.status == "pending")
            .order_by(NotificationEvent.created_at.asc(), NotificationEvent.id.asc())
            .limit(limit)
        ).all()
    )
    return [AdminNotificationEventResponse.model_validate(r) for r in rows]


@router.get(
    "/api/admin/notifications/failed",
    response_model=list[AdminNotificationEventResponse],
)
def list_failed_notifications_endpoint(
    limit: int = Query(default=50, ge=1, le=200),
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> list[AdminNotificationEventResponse]:
    rows = list(
        db.scalars(
            select(NotificationEvent)
            .where(NotificationEvent.status == "failed")
            .order_by(NotificationEvent.created_at.desc(), NotificationEvent.id.desc())
            .limit(limit)
        ).all()
    )
    return [AdminNotificationEventResponse.model_validate(r) for r in rows]


@router.post(
    "/api/admin/notifications/{event_id}/retry",
    response_model=AdminNotificationEventResponse,
)
def retry_failed_notification_endpoint(
    event_id: int,
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> AdminNotificationEventResponse:
    try:
        event = retry_failed_notification(db=db, event_id=event_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return AdminNotificationEventResponse.model_validate(event)


@router.get(
    "/api/admin/notifications/{event_id}/deliveries",
    response_model=list[WhatsAppDeliveryResponse],
)
def list_event_deliveries_endpoint(
    event_id: int,
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> list[WhatsAppDeliveryResponse]:
    rows = list(
        db.scalars(
            select(WhatsAppDelivery)
            .where(WhatsAppDelivery.notification_event_id == event_id)
            .order_by(WhatsAppDelivery.id.desc())
        ).all()
    )
    return [WhatsAppDeliveryResponse.model_validate(r) for r in rows]


@router.get(
    "/api/admin/notifications/farmers/{farmer_id}/deliveries",
    response_model=list[WhatsAppDeliveryResponse],
)
def list_admin_farmer_deliveries_endpoint(
    farmer_id: int,
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> list[WhatsAppDeliveryResponse]:
    rows = list(
        db.scalars(
            select(WhatsAppDelivery)
            .where(WhatsAppDelivery.farmer_id == farmer_id)
            .order_by(WhatsAppDelivery.id.desc())
        ).all()
    )
    return [WhatsAppDeliveryResponse.model_validate(r) for r in rows]


@router.get(
    "/api/whatsapp/farmers/{farmer_id}/notifications",
    response_model=FarmerNotificationStatusSummary,
)
def get_farmer_notification_delivery_status_endpoint(
    farmer_id: int,
    current_user: User = Depends(require_roles("farmer", "admin")),
    db: Session = Depends(get_db),
) -> FarmerNotificationStatusSummary:
    assert_farmer_access(current_user, farmer_id)
    try:
        pref = get_or_create_preference(db, farmer_id)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    events = list(
        db.scalars(
            select(NotificationEvent)
            .where(NotificationEvent.farmer_id == farmer_id)
            .order_by(NotificationEvent.created_at.desc(), NotificationEvent.id.desc())
            .limit(20)
        ).all()
    )
    items: list[FarmerNotificationDeliveryItem] = []
    for ev in events:
        latest_delivery = db.scalar(
            select(WhatsAppDelivery)
            .where(WhatsAppDelivery.notification_event_id == ev.id)
            .order_by(WhatsAppDelivery.id.desc())
            .limit(1)
        )
        items.append(
            FarmerNotificationDeliveryItem(
                event_id=ev.id,
                scheme_id=ev.scheme_id,
                event_type=ev.event_type,
                event_status=ev.status,
                scheme_name=str((ev.payload or {}).get("scheme_name") or f"Scheme #{ev.scheme_id}"),
                delivery_status=latest_delivery.delivery_status if latest_delivery else None,
                sent_at=latest_delivery.sent_at if latest_delivery else None,
                delivered_at=latest_delivery.delivered_at if latest_delivery else None,
                read_at=latest_delivery.read_at if latest_delivery else None,
                failed_at=latest_delivery.failed_at if latest_delivery else None,
                created_at=ev.created_at,
            )
        )

    return FarmerNotificationStatusSummary(
        farmer_id=farmer_id,
        whatsapp_opt_in=pref.whatsapp_opt_in,
        notifications_enabled=pref.notifications_enabled,
        opt_out=pref.opt_out,
        whatsapp_number_verified=pref.whatsapp_number_verified,
        preferred_language=pref.preferred_language,
        items=items,
    )
