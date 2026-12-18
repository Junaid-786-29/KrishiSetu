from typing import Any

from app.models import Farmer
from app.rules.scheme_rules import DEFAULT_RULE_VERSIONS, OFFICIAL_SCHEME_RULES, get_scheme_rule_set
from app.services.eligibility_engine import _extract_field, _is_missing

REQUIRED_PROFILE_FIELDS: tuple[str, ...] = (
    "full_name",
    "state",
    "district",
    "landholding_acres",
    "primary_crop",
    "irrigation_type",
)

OPTIONAL_PROFILE_FIELDS: tuple[str, ...] = (
    "age_years",
    "gender",
    "social_category",
    "taluk",
    "village",
    "pin_code",
    "cultivation_role",
    "secondary_crops",
    "farming_activity",
    "annual_income_range",
    "food_processing_activity",
    "business_intent",
    "annual_turnover_inr",
    "fruits_id_registered",
    "land_ownership_verified",
)


def _is_field_completed(farmer: Farmer, field_name: str) -> bool:
    value = _extract_field(farmer, field_name)
    if isinstance(value, list):
        return len(value) > 0
    return not _is_missing(value)


def calculate_profile_completeness(
    farmer: Farmer,
    scheme_codes: list[str] | None = None,
) -> dict[str, Any]:
    completed_fields: list[str] = []
    missing_required_fields: list[str] = []
    missing_optional_fields: list[str] = []

    for field in REQUIRED_PROFILE_FIELDS:
        if _is_field_completed(farmer, field):
            completed_fields.append(field)
        else:
            missing_required_fields.append(field)

    for field in OPTIONAL_PROFILE_FIELDS:
        if _is_field_completed(farmer, field):
            completed_fields.append(field)
        else:
            missing_optional_fields.append(field)

    total_fields = len(REQUIRED_PROFILE_FIELDS) + len(OPTIONAL_PROFILE_FIELDS)
    completeness_percentage = round((len(completed_fields) / total_fields) * 100, 1)
    required_completeness_percentage = round(
        ((len(REQUIRED_PROFILE_FIELDS) - len(missing_required_fields)) / len(REQUIRED_PROFILE_FIELDS))
        * 100,
        1,
    )

    target_codes = (
        scheme_codes
        if scheme_codes is not None
        else sorted({code for (code, _ver) in OFFICIAL_SCHEME_RULES.keys()})
    )
    scheme_missing_fields: dict[str, list[dict[str, Any]]] = {}
    for code in target_codes:
        if code not in DEFAULT_RULE_VERSIONS:
            continue
        rule_set = get_scheme_rule_set(code)
        missing_for_scheme: list[dict[str, Any]] = []
        for criterion in rule_set.criteria:
            if _is_missing(_extract_field(farmer, criterion.field)):
                missing_for_scheme.append(
                    {
                        "field": criterion.field,
                        "label": criterion.label,
                        "mandatory": criterion.mandatory,
                    }
                )
        if missing_for_scheme:
            scheme_missing_fields[code] = missing_for_scheme

    return {
        "farmer_id": farmer.id,
        "completed_fields": completed_fields,
        "missing_required_fields": missing_required_fields,
        "missing_optional_fields": missing_optional_fields,
        "completeness_percentage": completeness_percentage,
        "required_completeness_percentage": required_completeness_percentage,
        "scheme_missing_fields": scheme_missing_fields,
        "verification_status": "self_reported",
        "is_government_verified": False,
    }
