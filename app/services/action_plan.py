from typing import Any

from sqlalchemy.orm import Session

from app.rules.scheme_rules import InvalidSchemeRuleError, get_scheme_rule_set
from app.services.document_readiness import calculate_scheme_document_readiness
from app.services.eligibility_engine import AssessmentOutcome, evaluate_eligibility
from app.services.farmer_service import get_farmer_by_id
from app.services.profile_completeness import calculate_profile_completeness
from app.services.scheme_discovery import get_scheme_by_id, get_status_warning


def generate_application_action_plan(
    db: Session,
    farmer_id: int,
    scheme_id: int,
) -> dict[str, Any]:
    farmer = get_farmer_by_id(db, farmer_id)
    scheme = get_scheme_by_id(db, scheme_id)

    completeness = calculate_profile_completeness(farmer, scheme_codes=[scheme.scheme_code])
    readiness = calculate_scheme_document_readiness(db, farmer.id, scheme.id)
    status_warning = get_status_warning(scheme)

    missing_profile_fields = list(completeness["missing_required_fields"])
    for item in completeness["scheme_missing_fields"].get(scheme.scheme_code, []):
        if item["field"] not in missing_profile_fields:
            missing_profile_fields.append(item["field"])

    try:
        rule_set = get_scheme_rule_set(scheme.scheme_code)
        eval_result = evaluate_eligibility(farmer, rule_set)
        eligibility_status = eval_result.outcome.value
        eligibility_explanation = eval_result.explanation
    except InvalidSchemeRuleError:
        eligibility_status = "unassessed"
        eligibility_explanation = "Structured eligibility rules are not registered for this scheme."

    missing_docs = readiness["missing_documents"]
    unknown_docs = readiness["unknown_documents"]
    official_apply_url = scheme.application_url or scheme.official_source_url
    official_source_url = scheme.official_source_url

    steps: list[dict[str, Any]] = [
        {
            "step_number": 1,
            "title": "Complete missing farmer profile information",
            "description": (
                "All required and scheme-specific profile fields are filled."
                if not missing_profile_fields
                else f"Fill missing profile fields: {', '.join(missing_profile_fields)}."
            ),
            "completion_status": "completed" if not missing_profile_fields else "pending",
            "related_document": None,
            "official_reference_url": None,
        },
        {
            "step_number": 2,
            "title": "Prepare required documents",
            "description": (
                "All applicable required documents are marked available."
                if not missing_docs
                else "Obtain or gather missing documents: "
                + ", ".join(doc["category_name"] for doc in missing_docs)
                + "."
            ),
            "completion_status": "completed"
            if (not missing_docs and readiness["required_documents"])
            else "pending",
            "related_document": missing_docs[0]["document_type"] if missing_docs else None,
            "official_reference_url": official_source_url,
        },
        {
            "step_number": 3,
            "title": "Resolve unknown document statuses",
            "description": (
                "All required document statuses have been confirmed."
                if not unknown_docs
                else "Check and update status for: "
                + ", ".join(doc["category_name"] for doc in unknown_docs)
                + "."
            ),
            "completion_status": "completed" if not unknown_docs else "pending",
            "related_document": unknown_docs[0]["document_type"] if unknown_docs else None,
            "official_reference_url": None,
        },
        {
            "step_number": 4,
            "title": "Review eligibility assessment",
            "description": eligibility_explanation,
            "completion_status": "completed"
            if eligibility_status in {
                AssessmentOutcome.LIKELY_ELIGIBLE.value,
                AssessmentOutcome.MANUAL_VERIFICATION.value,
            }
            else "attention_needed",
            "related_document": None,
            "official_reference_url": official_source_url,
        },
        {
            "step_number": 5,
            "title": "Visit the official scheme application portal or designated centre",
            "description": (
                "Visit your local Raitha Samparka Kendra (RSK) or check the Karnataka Agriculture portal."
                if scheme.scheme_code == "KA-KRISHI-BHAGYA"
                else "Open the official scheme application portal to begin your submission."
            ),
            "completion_status": "pending",
            "related_document": "application_form",
            "official_reference_url": official_apply_url,
        },
        {
            "step_number": 6,
            "title": "Follow the official application instructions",
            "description": (
                "Verify current intake status, submit required documents through the official channel, "
                "and retain your official acknowledgement ID."
            ),
            "completion_status": "pending",
            "related_document": None,
            "official_reference_url": official_source_url,
        },
    ]

    return {
        "farmer_id": farmer.id,
        "scheme_id": scheme.id,
        "scheme_code": scheme.scheme_code,
        "scheme_name": scheme.name,
        "operational_status": scheme.operational_status,
        "status_warning": status_warning,
        "readiness_percentage": readiness["readiness_percentage"],
        "eligibility_status": eligibility_status,
        "application_submitted": False,
        "submission_notice": (
            "KrishiSetu prepares your readiness checklist only. Applications are not submitted here; "
            "apply through official government portals or designated centres."
        ),
        "steps": steps,
    }
