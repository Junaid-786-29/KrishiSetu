from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies.auth import require_roles
from app.models import OfficialDocument, SchemeVersion, User
from app.routers.documents_admin import OfficialDocumentResponse, SchemeVersionResponse
from app.services.admin_agent_service import (
    get_admin_agent_overview,
    get_matching_monitoring_summary,
    get_operational_audit_feed,
    redact_sensitive_text,
)

router = APIRouter(prefix="/api/admin/agent-dashboard", tags=["admin-agent-dashboard"])


@router.get("/overview")
def admin_agent_overview_endpoint(
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return get_admin_agent_overview(db)


@router.get("/scheme-versions", response_model=list[SchemeVersionResponse])
def list_all_scheme_versions_endpoint(
    approval_status: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> list[SchemeVersionResponse]:
    stmt = select(SchemeVersion).order_by(SchemeVersion.id.desc()).limit(limit)
    if approval_status:
        stmt = stmt.where(SchemeVersion.approval_status == approval_status)
    rows = list(db.scalars(stmt).all())
    return [SchemeVersionResponse.model_validate(r) for r in rows]


@router.get("/documents", response_model=list[OfficialDocumentResponse])
def list_all_official_documents_endpoint(
    processing_status: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> list[OfficialDocumentResponse]:
    stmt = select(OfficialDocument).order_by(OfficialDocument.id.desc()).limit(limit)
    if processing_status:
        stmt = stmt.where(OfficialDocument.processing_status == processing_status)
    rows = list(db.scalars(stmt).all())
    return [OfficialDocumentResponse.model_validate(r) for r in rows]


@router.get("/matching-summary")
def admin_matching_summary_endpoint(
    limit: int = Query(default=30, ge=1, le=100),
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return get_matching_monitoring_summary(db, limit=limit)


@router.get("/audit")
def admin_audit_feed_endpoint(
    limit: int = Query(default=50, ge=1, le=150),
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    return get_operational_audit_feed(db, limit=limit)


@router.get("/whatsapp-deliveries-redacted")
def admin_redacted_deliveries_endpoint(
    limit: int = Query(default=30, ge=1, le=100),
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    from app.models import WhatsAppDelivery

    rows = list(
        db.scalars(
            select(WhatsAppDelivery).order_by(WhatsAppDelivery.id.desc()).limit(limit)
        ).all()
    )
    return [
        {
            "id": d.id,
            "notification_event_id": d.notification_event_id,
            "template_name": d.template_name,
            "language_code": d.language_code,
            "delivery_status": d.delivery_status,
            "attempt_count": d.attempt_count,
            "error_code": d.error_code,
            "error_message": redact_sensitive_text(d.error_message),
            "sent_at": d.sent_at,
            "delivered_at": d.delivered_at,
            "read_at": d.read_at,
            "failed_at": d.failed_at,
        }
        for d in rows
    ]


@router.get("/email-deliveries-redacted")
def admin_redacted_email_deliveries_endpoint(
    limit: int = Query(default=30, ge=1, le=100),
    _admin: User = Depends(require_roles("admin")),
    db: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    from app.models import EmailDelivery

    rows = list(
        db.scalars(select(EmailDelivery).order_by(EmailDelivery.id.desc()).limit(limit)).all()
    )
    return [
        {
            "id": d.id,
            "notification_event_id": d.notification_event_id,
            "subject": d.subject,
            "delivery_status": d.delivery_status,
            "attempt_count": d.attempt_count,
            "error_message": redact_sensitive_text(d.error_message),
            "sent_at": d.sent_at,
            "failed_at": d.failed_at,
        }
        for d in rows
    ]
