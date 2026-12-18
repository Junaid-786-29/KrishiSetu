from datetime import datetime, timezone
import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.models import FarmerDocument, Scheme
from app.services.farmer_service import get_farmer_by_id
from app.services.scheme_discovery import get_scheme_by_id

DOCUMENT_STATUSES = frozenset({"available", "missing", "unknown", "not_applicable"})
AADHAAR_PATTERN = re.compile(r"\b\d{4}[\s-]?\d{4}[\s-]?\d{4}\b")

DOCUMENT_CATEGORIES: dict[str, str] = {
    "aadhaar_card": "Aadhaar Card / Identity Proof",
    "address_proof": "Address Proof (Aadhaar / Voter ID / Utility Bill)",
    "land_records_rtc": "Land Ownership Records (RTC / Pahani / Khasra-Khatauni)",
    "fruits_id": "FRUITS ID / Farmer Identification Number (FID)",
    "bank_passbook": "Bank Passbook / Cancelled Cheque (Aadhaar-linked)",
    "passport_photo": "Passport-size Photograph",
    "caste_certificate": "Caste Certificate (where applicable)",
    "income_certificate": "Income Certificate (where applicable)",
    "business_registration": "Business Registration (FSSAI / Udyam / GSTIN / Trade License)",
    "project_report_dpr": "Detailed Project Report (DPR)",
    "application_form": "Completed Scheme Application Form",
    "hypothecation_agreement": "Hypothecation / Security Documents (lender-specific)",
    "group_documents": "Group Registration, Bye-laws & Resolution (FPO / SHG / Cooperative)",
    "other_scheme_document": "Other Scheme-Specific Document",
}

SCHEME_DOCUMENT_REQUIREMENTS: dict[str, list[dict[str, Any]]] = {
    "PMFME": [
        {
            "document_type": "aadhaar_card",
            "label": "Identity and address proof (Aadhaar, Voter ID, PAN, or Passport)",
            "conditional": False,
            "verified": True,
        },
        {
            "document_type": "business_registration",
            "label": "Business registration proof (FSSAI, Udyam Registration, GSTIN if applicable, or local trade license)",
            "conditional": False,
            "verified": True,
        },
        {
            "document_type": "project_report_dpr",
            "label": "Detailed Project Report (DPR)",
            "conditional": False,
            "verified": True,
        },
        {
            "document_type": "bank_passbook",
            "label": "Bank passbook copy, cancelled cheque, and bank statements (if operational)",
            "conditional": False,
            "verified": True,
        },
        {
            "document_type": "land_records_rtc",
            "label": "Land or premises ownership / lease proof",
            "conditional": False,
            "verified": True,
        },
        {
            "document_type": "caste_certificate",
            "label": "Category certificate (SC/ST, where applicable)",
            "conditional": True,
            "verified": True,
        },
        {
            "document_type": "group_documents",
            "label": "Group registration, bye-laws, and resolution (for FPO/SHG/Cooperative)",
            "conditional": True,
            "verified": True,
        },
    ],
    "KCC": [
        {
            "document_type": "application_form",
            "label": "Duly filled and signed KCC application form",
            "conditional": False,
            "verified": True,
        },
        {
            "document_type": "aadhaar_card",
            "label": "Identity proof (Aadhaar, Voter ID, PAN, Driving Licence, or Passport)",
            "conditional": False,
            "verified": True,
        },
        {
            "document_type": "address_proof",
            "label": "Address proof (Aadhaar, utility bill, or Voter ID)",
            "conditional": False,
            "verified": True,
        },
        {
            "document_type": "land_records_rtc",
            "label": "Land holding / revenue records (RTC / Pahani / Khasra-Khatauni) certified by revenue authorities",
            "conditional": False,
            "verified": True,
        },
        {
            "document_type": "passport_photo",
            "label": "Recent passport-size photographs",
            "conditional": False,
            "verified": True,
        },
        {
            "document_type": "hypothecation_agreement",
            "label": "Hypothecation / security documents as per lender guidelines",
            "conditional": True,
            "verified": True,
        },
    ],
    "KA-KRISHI-BHAGYA": [
        {
            "document_type": "application_form",
            "label": "Application form submitted via local Raitha Samparka Kendra (RSK)",
            "conditional": False,
            "verified": True,
        },
        {
            "document_type": "fruits_id",
            "label": "FRUITS ID / Farmer Identification Number (FID)",
            "conditional": False,
            "verified": True,
        },
        {
            "document_type": "land_records_rtc",
            "label": "Land ownership records (RTC / Pahani)",
            "conditional": False,
            "verified": True,
        },
        {
            "document_type": "aadhaar_card",
            "label": "Aadhaar card",
            "conditional": False,
            "verified": True,
        },
        {
            "document_type": "caste_certificate",
            "label": "Caste certificate (for SC/ST higher subsidy tier, where applicable)",
            "conditional": True,
            "verified": True,
        },
        {
            "document_type": "income_certificate",
            "label": "Income certificate",
            "conditional": False,
            "verified": True,
        },
        {
            "document_type": "bank_passbook",
            "label": "Aadhaar-linked bank account passbook",
            "conditional": False,
            "verified": True,
        },
        {
            "document_type": "passport_photo",
            "label": "Passport-size photographs",
            "conditional": False,
            "verified": True,
        },
    ],
}


def get_scheme_document_requirements(scheme: Scheme) -> tuple[list[dict[str, Any]], bool]:
    if scheme.scheme_code in SCHEME_DOCUMENT_REQUIREMENTS and not scheme.is_synthetic:
        return SCHEME_DOCUMENT_REQUIREMENTS[scheme.scheme_code], True

    unverified_items = [
        {
            "document_type": "other_scheme_document",
            "label": doc_label,
            "conditional": False,
            "verified": False,
        }
        for doc_label in (scheme.required_documents or [])
    ]
    return unverified_items, False


def list_farmer_documents(db: Session, farmer_id: int) -> list[FarmerDocument]:
    get_farmer_by_id(db, farmer_id)
    stmt = (
        select(FarmerDocument)
        .where(FarmerDocument.farmer_id == farmer_id)
        .order_by(FarmerDocument.document_type.asc(), FarmerDocument.scheme_id.asc())
    )
    return list(db.scalars(stmt).all())


def upsert_farmer_documents(
    db: Session,
    farmer_id: int,
    items: list[dict[str, Any]],
) -> list[FarmerDocument]:
    get_farmer_by_id(db, farmer_id)

    for item in items:
        doc_type = item["document_type"]
        doc_status = item["document_status"]
        scheme_id = item.get("scheme_id")
        notes = item.get("notes") or ""

        if doc_type not in DOCUMENT_CATEGORIES:
            raise ValueError(f"Unsupported document_type: {doc_type!r}")
        if doc_status not in DOCUMENT_STATUSES:
            raise ValueError(f"Unsupported document_status: {doc_status!r}")
        if AADHAAR_PATTERN.search(notes):
            raise ValueError("Do not store Aadhaar numbers or sensitive ID numbers in document notes.")
        if scheme_id is not None:
            get_scheme_by_id(db, scheme_id)

    try:
        updated_records: list[FarmerDocument] = []
        now = datetime.now(timezone.utc)
        for item in items:
            doc_type = item["document_type"]
            scheme_id = item.get("scheme_id")
            stmt = select(FarmerDocument).where(
                FarmerDocument.farmer_id == farmer_id,
                FarmerDocument.document_type == doc_type,
            )
            if scheme_id is None:
                stmt = stmt.where(FarmerDocument.scheme_id.is_(None))
            else:
                stmt = stmt.where(FarmerDocument.scheme_id == scheme_id)

            existing = db.scalar(stmt)
            if existing is None:
                record = FarmerDocument(
                    farmer_id=farmer_id,
                    document_type=doc_type,
                    document_status=item["document_status"],
                    scheme_id=scheme_id,
                    notes=item.get("notes") or "",
                    updated_at=now,
                )
                db.add(record)
            else:
                existing.document_status = item["document_status"]
                if "notes" in item and item["notes"] is not None:
                    existing.notes = item["notes"]
                existing.updated_at = now
                record = existing
            updated_records.append(record)

        db.commit()
        for rec in updated_records:
            db.refresh(rec)
        return updated_records
    except SQLAlchemyError:
        db.rollback()
        raise


def calculate_scheme_document_readiness(
    db: Session,
    farmer_id: int,
    scheme_id: int,
) -> dict[str, Any]:
    farmer = get_farmer_by_id(db, farmer_id)
    scheme = get_scheme_by_id(db, scheme_id)
    requirements, has_verified_requirements = get_scheme_document_requirements(scheme)

    farmer_docs = list_farmer_documents(db, farmer.id)
    general_map: dict[str, FarmerDocument] = {}
    scheme_map: dict[str, FarmerDocument] = {}
    for doc in farmer_docs:
        if doc.scheme_id is None:
            general_map[doc.document_type] = doc
        elif doc.scheme_id == scheme.id:
            scheme_map[doc.document_type] = doc

    available_documents: list[dict[str, Any]] = []
    missing_documents: list[dict[str, Any]] = []
    unknown_documents: list[dict[str, Any]] = []
    not_applicable_documents: list[dict[str, Any]] = []
    required_documents: list[dict[str, Any]] = []

    for req in requirements:
        doc_type = req["document_type"]
        record = scheme_map.get(doc_type) or general_map.get(doc_type)
        doc_status = record.document_status if record is not None else "unknown"
        entry = {
            "document_type": doc_type,
            "category_name": DOCUMENT_CATEGORIES.get(doc_type, doc_type),
            "label": req["label"],
            "conditional": req["conditional"],
            "verified_requirement": req["verified"],
            "status": doc_status,
            "notes": record.notes if record is not None else "",
        }
        required_documents.append(entry)

        if doc_status == "available":
            available_documents.append(entry)
        elif doc_status == "missing":
            missing_documents.append(entry)
        elif doc_status == "not_applicable":
            not_applicable_documents.append(entry)
        else:
            unknown_documents.append(entry)

    applicable_total = len(required_documents) - len(not_applicable_documents)
    if applicable_total > 0:
        readiness_percentage = round((len(available_documents) / applicable_total) * 100, 1)
    elif len(required_documents) > 0:
        readiness_percentage = 100.0
    else:
        readiness_percentage = 0.0

    unverified_warning = (
        None
        if has_verified_requirements
        else "Document requirements for this scheme are unverified or illustrative; confirm with official guidelines."
    )

    if not required_documents:
        explanation = "No structured document requirements are registered for this scheme."
    else:
        explanation = (
            f"Self-reported document readiness for {scheme.name}: "
            f"{len(available_documents)} available, {len(missing_documents)} missing, "
            f"{len(unknown_documents)} unknown out of {applicable_total} applicable required documents."
        )

    return {
        "farmer_id": farmer.id,
        "scheme_id": scheme.id,
        "scheme_code": scheme.scheme_code,
        "scheme_name": scheme.name,
        "has_verified_requirements": has_verified_requirements,
        "unverified_warning": unverified_warning,
        "readiness_percentage": readiness_percentage,
        "required_documents": required_documents,
        "available_documents": available_documents,
        "missing_documents": missing_documents,
        "unknown_documents": unknown_documents,
        "not_applicable_documents": not_applicable_documents,
        "explanation": explanation,
        "verification_status": "self_reported",
        "is_government_verified": False,
    }
