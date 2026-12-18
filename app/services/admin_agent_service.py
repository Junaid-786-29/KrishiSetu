from datetime import datetime, timezone
import re
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    DiscoveryRun,
    EligibilityAssessment,
    EmailDelivery,
    ExtractionAuditLog,
    NotificationDispatchRun,
    NotificationEvent,
    OfficialDocument,
    ProposedEligibilityRule,
    Scheme,
    SchemeDiscovery,
    SchemeExtraction,
    SchemeSource,
    SchemeVersion,
    WhatsAppDelivery,
)

PHONE_REDACT_RE = re.compile(r"\+?\d{8,15}")
EMAIL_REDACT_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def _as_utc(dt: datetime | None) -> datetime:
    if dt is None:
        return datetime.min.replace(tzinfo=timezone.utc)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def redact_sensitive_text(text: str | None) -> str:
    if not text:
        return ""
    masked = PHONE_REDACT_RE.sub("[REDACTED]", text)
    return EMAIL_REDACT_RE.sub("[REDACTED_EMAIL]", masked)


def _count_by(db: Session, column) -> dict[str, int]:
    rows = db.execute(select(column, func.count()).group_by(column)).all()
    return {str(key): int(cnt) for key, cnt in rows if key is not None}


def get_admin_agent_overview(db: Session) -> dict[str, Any]:
    discovery_run_counts = _count_by(db, DiscoveryRun.status)
    total_runs = sum(discovery_run_counts.values())

    total_sources = int(db.scalar(select(func.count(SchemeSource.id))) or 0)
    enabled_sources = int(
        db.scalar(select(func.count(SchemeSource.id)).where(SchemeSource.is_enabled.is_(True))) or 0
    )
    failing_sources = int(
        db.scalar(
            select(func.count(SchemeSource.id)).where(
                SchemeSource.is_enabled.is_(True),
                SchemeSource.last_checked_at.is_not(None),
                (
                    SchemeSource.last_successful_check_at.is_(None)
                    | (SchemeSource.last_checked_at > SchemeSource.last_successful_check_at)
                ),
            )
        )
        or 0
    )

    candidate_counts = _count_by(db, SchemeDiscovery.review_status)
    extraction_counts = _count_by(db, SchemeExtraction.extraction_status)
    document_counts = _count_by(db, OfficialDocument.processing_status)
    ocr_required_docs = int(
        db.scalar(
            select(func.count(OfficialDocument.id)).where(OfficialDocument.ocr_required.is_(True))
        )
        or 0
    )
    scheme_version_counts = _count_by(db, SchemeVersion.approval_status)
    rule_counts = _count_by(db, ProposedEligibilityRule.status)
    notification_status_counts = _count_by(db, NotificationEvent.status)
    notification_type_counts = _count_by(db, NotificationEvent.event_type)
    delivery_status_counts = _count_by(db, WhatsAppDelivery.delivery_status)
    email_status_counts = _count_by(db, EmailDelivery.delivery_status)

    return {
        "discovery_runs": {
            "total": total_runs,
            "by_status": discovery_run_counts,
        },
        "discovery_sources": {
            "total": total_sources,
            "enabled": enabled_sources,
            "disabled": max(0, total_sources - enabled_sources),
            "failing": failing_sources,
        },
        "candidates": {
            "total": sum(candidate_counts.values()),
            "pending": candidate_counts.get("pending", 0),
            "by_status": candidate_counts,
        },
        "extractions": {
            "total": sum(extraction_counts.values()),
            "awaiting_review": extraction_counts.get("extracted", 0)
            + extraction_counts.get("needs_review", 0)
            + extraction_counts.get("pending", 0),
            "by_status": extraction_counts,
        },
        "official_documents": {
            "total": sum(document_counts.values()),
            "awaiting_review": document_counts.get("pending", 0)
            + document_counts.get("failed", 0)
            + ocr_required_docs,
            "ocr_required": ocr_required_docs,
            "by_status": document_counts,
        },
        "scheme_versions": {
            "total": sum(scheme_version_counts.values()),
            "pending_approval": scheme_version_counts.get("pending_approval", 0),
            "by_status": scheme_version_counts,
        },
        "proposed_rules": {
            "total": sum(rule_counts.values()),
            "pending_review": rule_counts.get("pending_review", 0),
            "by_status": rule_counts,
        },
        "matching_events": {
            "total": sum(notification_status_counts.values()),
            "by_status": notification_status_counts,
            "by_type": notification_type_counts,
        },
        "whatsapp_notifications": {
            "pending": notification_status_counts.get("pending", 0),
            "failed": notification_status_counts.get("failed", 0),
            "sent": notification_status_counts.get("sent", 0),
            "skipped": notification_status_counts.get("skipped", 0),
            "deliveries_by_status": delivery_status_counts,
        },
        "email_notifications": {
            "sent": email_status_counts.get("sent", 0),
            "failed": email_status_counts.get("failed", 0),
            "by_status": email_status_counts,
        },
    }


def get_matching_monitoring_summary(db: Session, limit: int = 30) -> dict[str, Any]:
    outcome_counts = _count_by(
        db,
        EligibilityAssessment.assessment_status,
    )
    event_type_counts = _count_by(db, NotificationEvent.event_type)
    event_status_counts = _count_by(db, NotificationEvent.status)

    scheme_rows = db.execute(
        select(
            Scheme.id,
            Scheme.scheme_code,
            Scheme.name,
            EligibilityAssessment.assessment_status,
            func.count(EligibilityAssessment.id),
        )
        .join(EligibilityAssessment, EligibilityAssessment.scheme_id == Scheme.id)
        .where(EligibilityAssessment.is_current.is_(True))
        .group_by(Scheme.id, Scheme.scheme_code, Scheme.name, EligibilityAssessment.assessment_status)
        .order_by(Scheme.name.asc())
    ).all()

    scheme_map: dict[int, dict[str, Any]] = {}
    for sid, scode, sname, status_val, cnt in scheme_rows:
        entry = scheme_map.setdefault(
            sid,
            {
                "scheme_id": sid,
                "scheme_code": scode,
                "scheme_name": sname,
                "likely_eligible": 0,
                "insufficient_information": 0,
                "manual_verification": 0,
                "not_eligible": 0,
                "total_assessments": 0,
            },
        )
        if status_val in entry:
            entry[status_val] = int(cnt)
        entry["total_assessments"] += int(cnt)

    recent_events = db.execute(
        select(NotificationEvent, Scheme.name)
        .join(Scheme, Scheme.id == NotificationEvent.scheme_id)
        .order_by(NotificationEvent.created_at.desc(), NotificationEvent.id.desc())
        .limit(limit)
    ).all()

    recent_list = [
        {
            "id": ev.id,
            "scheme_id": ev.scheme_id,
            "scheme_name": scheme_name,
            "event_type": ev.event_type,
            "status": ev.status,
            "previous_outcome": ev.previous_outcome,
            "new_outcome": ev.new_outcome,
            "scheme_version": ev.scheme_version,
            "rule_version": ev.rule_version,
            "retry_count": ev.retry_count,
            "last_error": redact_sensitive_text(ev.last_error),
            "created_at": ev.created_at,
        }
        for ev, scheme_name in recent_events
    ]

    return {
        "outcome_counts": {
            "likely_eligible": outcome_counts.get("likely_eligible", 0),
            "insufficient_information": outcome_counts.get("insufficient_information", 0),
            "manual_verification": outcome_counts.get("manual_verification", 0),
            "not_eligible": outcome_counts.get("not_eligible", 0),
        },
        "event_type_counts": event_type_counts,
        "event_status_counts": event_status_counts,
        "scheme_summaries": list(scheme_map.values()),
        "recent_events": recent_list,
    }


def get_operational_audit_feed(db: Session, limit: int = 50) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []

    for run in db.scalars(
        select(DiscoveryRun).order_by(DiscoveryRun.started_at.desc()).limit(15)
    ).all():
        records.append(
            {
                "category": "discovery_run",
                "action": f"discovery_{run.trigger_type}",
                "status": run.status,
                "actor_user_id": None,
                "summary": (
                    f"Sources checked: {run.sources_checked}, created: {run.candidates_created}, "
                    f"updated: {run.candidates_updated}, failed: {run.sources_failed}"
                ),
                "timestamp": run.started_at,
            }
        )

    for log in db.scalars(
        select(ExtractionAuditLog).order_by(ExtractionAuditLog.created_at.desc()).limit(20)
    ).all():
        records.append(
            {
                "category": "extraction_review",
                "action": log.action,
                "status": log.new_status,
                "actor_user_id": log.actor_user_id,
                "summary": f"Extraction #{log.extraction_id}: {log.previous_status or 'none'} -> {log.new_status}",
                "timestamp": log.created_at,
            }
        )

    for doc in db.scalars(
        select(OfficialDocument)
        .where(OfficialDocument.processed_at.is_not(None))
        .order_by(OfficialDocument.processed_at.desc())
        .limit(15)
    ).all():
        records.append(
            {
                "category": "document_processing",
                "action": f"document_{doc.detected_format}",
                "status": "ocr_required" if doc.ocr_required else doc.processing_status,
                "actor_user_id": None,
                "summary": f"Document #{doc.id} ({doc.detected_format}): {redact_sensitive_text(doc.error_message) or doc.processing_status}",
                "timestamp": doc.processed_at or doc.created_at,
            }
        )

    for sv in db.scalars(
        select(SchemeVersion)
        .where(SchemeVersion.reviewed_at.is_not(None))
        .order_by(SchemeVersion.reviewed_at.desc())
        .limit(15)
    ).all():
        records.append(
            {
                "category": "scheme_version",
                "action": sv.proposal_type,
                "status": sv.approval_status,
                "actor_user_id": sv.reviewed_by_user_id,
                "summary": f"SchemeVersion #{sv.id} (v{sv.version_number}): {sv.approval_status}",
                "timestamp": sv.reviewed_at or sv.updated_at,
            }
        )

    for rule in db.scalars(
        select(ProposedEligibilityRule)
        .where(ProposedEligibilityRule.reviewed_at.is_not(None))
        .order_by(ProposedEligibilityRule.reviewed_at.desc())
        .limit(15)
    ).all():
        records.append(
            {
                "category": "eligibility_rule",
                "action": "rule_review",
                "status": rule.status,
                "actor_user_id": rule.reviewed_by_user_id,
                "summary": f"Rule #{rule.id} (v{rule.rule_version}): {rule.status}",
                "timestamp": rule.reviewed_at or rule.updated_at,
            }
        )

    for drun in db.scalars(
        select(NotificationDispatchRun).order_by(NotificationDispatchRun.started_at.desc()).limit(15)
    ).all():
        records.append(
            {
                "category": "notification_dispatch",
                "action": f"dispatch_{drun.trigger_type}",
                "status": drun.status,
                "actor_user_id": None,
                "summary": (
                    f"Scanned: {drun.events_scanned}, sent: {drun.events_sent}, "
                    f"skipped: {drun.events_skipped}, failed: {drun.events_failed}"
                ),
                "timestamp": drun.started_at,
            }
        )

    records.sort(key=lambda item: _as_utc(item["timestamp"]), reverse=True)
    return records[:limit]
