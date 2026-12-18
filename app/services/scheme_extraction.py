from datetime import datetime, timezone
import logging
import os
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, selectinload

from app.models import (
    ExtractionAuditLog,
    OfficialDocument,
    SchemeDiscovery,
    SchemeExtraction,
    User,
)
from app.services.ai_provider import (
    AIProviderError,
    BaseAIExtractionProvider,
    ExtractedSchemePayload,
    get_configured_ai_provider,
)

logger = logging.getLogger("krishisetu.extraction")

EXTRACTION_STATUSES = frozenset(
    {"pending", "processing", "extracted", "needs_review", "verified", "rejected", "failed"}
)
ADMIN_REVIEW_DECISIONS = frozenset({"verified", "rejected", "needs_review"})

TRACKED_EXTRACTION_FIELDS: tuple[str, ...] = (
    "scheme_name",
    "description",
    "government_level",
    "department",
    "benefits",
    "financial_assistance",
    "eligibility_criteria",
    "required_documents",
    "application_process",
    "application_deadlines",
    "applicable_state",
    "applicable_districts",
    "applicable_locations",
    "official_application_url",
    "announcement_date",
)


def _is_empty_value(val: Any) -> bool:
    if val is None:
        return True
    if isinstance(val, str) and not val.strip():
        return True
    if isinstance(val, (list, dict)) and len(val) == 0:
        return True
    return False


def _evaluate_extracted_payload(
    payload: ExtractedSchemePayload,
    source_text: str,
) -> tuple[str, list[str], list[str], dict[str, Any]]:
    extracted_dict = payload.model_dump(
        exclude={"field_evidence", "unknown_fields", "conflicting_information", "confidence_score"}
    )

    unknown_fields = list(payload.unknown_fields)
    for field_name in TRACKED_EXTRACTION_FIELDS:
        if _is_empty_value(extracted_dict.get(field_name)) and field_name not in unknown_fields:
            unknown_fields.append(field_name)

    issues: list[str] = []
    if not payload.scheme_name or not payload.scheme_name.strip():
        issues.append("Missing scheme_name in extraction.")
    if payload.conflicting_information:
        issues.append("Conflicting information detected in source text.")
    if payload.confidence_score < 0.7:
        issues.append(f"Low AI extraction confidence ({payload.confidence_score:.2f}).")

    normalized_source = source_text.lower()
    for field_name in TRACKED_EXTRACTION_FIELDS:
        val = extracted_dict.get(field_name)
        if _is_empty_value(val):
            continue
        evidence = payload.field_evidence.get(field_name, "").strip()
        if not evidence:
            issues.append(f"Missing supporting evidence for {field_name}.")
        elif normalized_source and evidence.lower() not in normalized_source:
            issues.append(f"Evidence quote for {field_name} not found verbatim in source text.")

    target_status = "needs_review" if issues else "extracted"
    return target_status, unknown_fields, issues, extracted_dict


def run_candidate_extraction(
    db: Session,
    discovery_id: int,
    actor_user: User | None = None,
    provider: BaseAIExtractionProvider | None = None,
    max_retries: int | None = None,
) -> SchemeExtraction:
    discovery = db.get(SchemeDiscovery, discovery_id)
    if discovery is None:
        raise LookupError(f"SchemeDiscovery with id={discovery_id} not found.")

    ai_provider = provider if provider is not None else get_configured_ai_provider()
    retries = (
        max_retries
        if max_retries is not None
        else int(os.getenv("KRISHISETU_AI_MAX_RETRIES", "2"))
    )

    extraction = db.scalar(
        select(SchemeExtraction).where(SchemeExtraction.discovery_id == discovery.id)
    )
    previous_status = extraction.extraction_status if extraction is not None else None

    attached_docs = list(
        db.scalars(
            select(OfficialDocument)
            .where(OfficialDocument.discovery_id == discovery.id)
            .order_by(OfficialDocument.id.asc())
        ).all()
    )
    doc_sections: list[str] = []
    doc_issues: list[str] = []
    doc_refs: list[dict[str, Any]] = []
    for doc in attached_docs:
        doc_refs.append(
            {
                "document_id": doc.id,
                "format": doc.detected_format,
                "status": doc.processing_status,
                "source_url": doc.source_url,
            }
        )
        if doc.processing_status == "processed" and doc.extracted_text:
            doc_sections.append(f"[Document #{doc.id} ({doc.detected_format.upper()})]\n{doc.extracted_text}")
        elif doc.processing_status in {"ocr_required", "encrypted", "failed"}:
            doc_issues.append(
                f"Attached Document #{doc.id} has status '{doc.processing_status}' and requires manual review."
            )

    announcement_text = "\n".join(
        part
        for part in (
            discovery.title,
            discovery.government_level,
            discovery.department,
            discovery.summary,
            discovery.source_excerpt,
        )
        if part
    )
    combined_doc_text = "\n\n".join(doc_sections)
    source_snapshot = (
        f"[Announcement]\n{announcement_text}\n\n{combined_doc_text}".strip()
        if combined_doc_text
        else announcement_text
    )

    if extraction is None:
        extraction = SchemeExtraction(
            discovery_id=discovery.id,
            provider_name=ai_provider.provider_name,
            model_name=ai_provider.model_name,
            extraction_status="processing",
            source_url=discovery.source_url,
            source_text_snapshot=source_snapshot,
            is_officially_verified=False,
        )
        db.add(extraction)
        db.flush()
    else:
        extraction.provider_name = ai_provider.provider_name
        extraction.model_name = ai_provider.model_name
        extraction.extraction_status = "processing"
        extraction.source_url = discovery.source_url
        extraction.source_text_snapshot = source_snapshot
        extraction.error_message = ""
        extraction.is_officially_verified = False

    extraction.attempt_count += 1
    db.add(
        ExtractionAuditLog(
            extraction_id=extraction.id,
            action="extraction_started",
            previous_status=previous_status,
            new_status="processing",
            actor_user_id=actor_user.id if actor_user else None,
            notes=f"Attempt #{extraction.attempt_count}",
            details={"provider": ai_provider.provider_name, "model": ai_provider.model_name},
        )
    )
    db.commit()
    db.refresh(extraction)

    prompt_context = {
        "title": discovery.title,
        "government_level": discovery.government_level,
        "department": discovery.department,
        "source_url": discovery.source_url,
        "published_at": discovery.published_at.isoformat() if discovery.published_at else "",
        "summary": discovery.summary,
        "source_excerpt": (
            f"{discovery.source_excerpt}\n\n{combined_doc_text}".strip()
            if combined_doc_text
            else discovery.source_excerpt
        ),
    }

    last_error: Exception | None = None
    payload: ExtractedSchemePayload | None = None
    for attempt in range(retries + 1):
        try:
            payload = ai_provider.extract(prompt_context)
            break
        except AIProviderError as exc:
            last_error = exc
            if not exc.retryable or attempt >= retries:
                break

    now = datetime.now(timezone.utc)
    if payload is None:
        err_msg = str(last_error or "Unknown AI extraction failure.")
        extraction.extraction_status = "failed"
        extraction.error_message = err_msg
        extraction.is_officially_verified = False
        extraction.updated_at = now
        db.add(
            ExtractionAuditLog(
                extraction_id=extraction.id,
                action="extraction_failed",
                previous_status="processing",
                new_status="failed",
                actor_user_id=actor_user.id if actor_user else None,
                notes=err_msg,
                details={},
            )
        )
        db.commit()
        logger.warning("extraction.failed discovery_id=%s error=%s", discovery.id, err_msg)
        return get_extraction_by_id(db, extraction.id)

    target_status, unknown_fields, issues, extracted_dict = _evaluate_extracted_payload(
        payload, source_snapshot
    )
    if doc_issues:
        issues.extend(doc_issues)
        target_status = "needs_review"
    if doc_refs:
        extracted_dict["source_documents"] = doc_refs

    extraction.extraction_status = target_status
    extraction.extracted_data = extracted_dict
    extraction.evidence_map = payload.field_evidence
    extraction.unknown_fields = unknown_fields
    extraction.conflicting_information = payload.conflicting_information
    extraction.confidence_score = payload.confidence_score
    extraction.verification_issues = issues
    extraction.is_officially_verified = False
    extraction.error_message = ""
    extraction.extracted_at = now
    extraction.updated_at = now

    db.add(
        ExtractionAuditLog(
            extraction_id=extraction.id,
            action="extraction_completed",
            previous_status="processing",
            new_status=target_status,
            actor_user_id=actor_user.id if actor_user else None,
            notes=f"Confidence={payload.confidence_score:.2f}, issues={len(issues)}",
            details={"issues": issues, "unknown_fields_count": len(unknown_fields)},
        )
    )
    db.commit()
    logger.info(
        "extraction.completed discovery_id=%s status=%s confidence=%.2f",
        discovery.id,
        target_status,
        payload.confidence_score,
    )
    return get_extraction_by_id(db, extraction.id)


def list_extractions(
    db: Session,
    extraction_status: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[SchemeExtraction]:
    stmt = (
        select(SchemeExtraction)
        .options(selectinload(SchemeExtraction.discovery), selectinload(SchemeExtraction.audit_logs))
        .order_by(SchemeExtraction.updated_at.desc(), SchemeExtraction.id.desc())
    )
    if extraction_status:
        stmt = stmt.where(SchemeExtraction.extraction_status == extraction_status)
    return list(db.scalars(stmt.limit(limit).offset(offset)).all())


def get_extraction_by_id(db: Session, extraction_id: int) -> SchemeExtraction:
    stmt = (
        select(SchemeExtraction)
        .options(selectinload(SchemeExtraction.discovery), selectinload(SchemeExtraction.audit_logs))
        .where(SchemeExtraction.id == extraction_id)
    )
    extraction = db.scalar(stmt)
    if extraction is None:
        raise LookupError(f"SchemeExtraction with id={extraction_id} not found.")
    return extraction


def review_extraction(
    db: Session,
    extraction_id: int,
    decision: str,
    admin_user: User,
    review_notes: str = "",
) -> SchemeExtraction:
    if admin_user.role != "admin":
        raise PermissionError("Only an administrator can review or verify scheme extractions.")
    if decision not in ADMIN_REVIEW_DECISIONS:
        raise ValueError(f"Unsupported review decision: {decision!r}")

    extraction = get_extraction_by_id(db, extraction_id)
    previous_status = extraction.extraction_status
    now = datetime.now(timezone.utc)

    try:
        extraction.extraction_status = decision
        extraction.is_officially_verified = decision == "verified"
        extraction.reviewed_by_user_id = admin_user.id
        extraction.reviewed_at = now
        extraction.review_notes = review_notes
        extraction.updated_at = now

        if extraction.discovery is not None:
            if decision == "verified":
                extraction.discovery.review_status = "reviewed"
            elif decision == "rejected":
                extraction.discovery.review_status = "rejected"
            extraction.discovery.updated_at = now

        db.add(
            ExtractionAuditLog(
                extraction_id=extraction.id,
                action=f"admin_{decision}",
                previous_status=previous_status,
                new_status=decision,
                actor_user_id=admin_user.id,
                notes=review_notes,
                details={"is_officially_verified": extraction.is_officially_verified},
            )
        )
        db.commit()
        return get_extraction_by_id(db, extraction.id)
    except SQLAlchemyError:
        db.rollback()
        raise
