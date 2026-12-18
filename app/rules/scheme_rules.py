from dataclasses import dataclass, field
from typing import Any

SUPPORTED_OPERATORS = frozenset(
    {"eq", "neq", "in", "not_in", "gte", "lte", "gt", "lt", "between", "is_true"}
)


class InvalidSchemeRuleError(ValueError):
    pass


@dataclass(frozen=True)
class CriterionRule:
    criterion_id: str
    field: str
    operator: str
    value: Any
    label: str
    mandatory: bool = True
    requires_manual_verification: bool = False


@dataclass(frozen=True)
class SchemeRuleSet:
    scheme_code: str
    rule_version: str
    criteria: tuple[CriterionRule, ...]
    requires_manual_verification: bool = False
    is_illustrative: bool = True
    notes: str = "Illustrative rule set for engine evaluation only; not official government criteria."
    metadata: dict[str, Any] = field(default_factory=dict)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def validate_rule_set(rule_set: SchemeRuleSet) -> None:
    if not isinstance(rule_set, SchemeRuleSet):
        raise InvalidSchemeRuleError("rule_set must be a SchemeRuleSet instance.")
    if not rule_set.scheme_code or not rule_set.scheme_code.strip():
        raise InvalidSchemeRuleError("scheme_code must be a non-empty string.")
    if not rule_set.rule_version or not rule_set.rule_version.strip():
        raise InvalidSchemeRuleError("rule_version must be a non-empty string.")
    if not rule_set.criteria:
        raise InvalidSchemeRuleError("Rule set must contain at least one criterion.")

    seen_ids: set[str] = set()
    for criterion in rule_set.criteria:
        if not criterion.criterion_id or not criterion.criterion_id.strip():
            raise InvalidSchemeRuleError("criterion_id must be non-empty.")
        if criterion.criterion_id in seen_ids:
            raise InvalidSchemeRuleError(f"Duplicate criterion_id: {criterion.criterion_id}")
        seen_ids.add(criterion.criterion_id)

        if not criterion.field or not criterion.field.strip():
            raise InvalidSchemeRuleError(f"Criterion {criterion.criterion_id} has empty field.")
        if not criterion.label or not criterion.label.strip():
            raise InvalidSchemeRuleError(f"Criterion {criterion.criterion_id} has empty label.")
        if criterion.operator not in SUPPORTED_OPERATORS:
            raise InvalidSchemeRuleError(
                f"Unsupported operator {criterion.operator!r} in {criterion.criterion_id}."
            )

        op = criterion.operator
        val = criterion.value
        if op in {"gte", "lte", "gt", "lt"} and not _is_number(val):
            raise InvalidSchemeRuleError(
                f"Operator {op!r} in {criterion.criterion_id} requires a numeric value."
            )
        if op == "between":
            if (
                not isinstance(val, (tuple, list))
                or len(val) != 2
                or not _is_number(val[0])
                or not _is_number(val[1])
                or val[0] > val[1]
            ):
                raise InvalidSchemeRuleError(
                    f"Operator 'between' in {criterion.criterion_id} requires (low, high) numbers with low <= high."
                )
        if op in {"in", "not_in"}:
            if not isinstance(val, (list, tuple, set, frozenset)) or len(val) == 0:
                raise InvalidSchemeRuleError(
                    f"Operator {op!r} in {criterion.criterion_id} requires a non-empty collection."
                )
        if op == "is_true" and not isinstance(val, bool):
            raise InvalidSchemeRuleError(
                f"Operator 'is_true' in {criterion.criterion_id} requires a boolean value."
            )


ILLUSTRATIVE_SCHEME_RULES: dict[tuple[str, str], SchemeRuleSet] = {
    ("DEMO-IRR-001", "1.0.0"): SchemeRuleSet(
        scheme_code="DEMO-IRR-001",
        rule_version="1.0.0",
        criteria=(
            CriterionRule(
                criterion_id="irr-state",
                field="state",
                operator="eq",
                value="Karnataka",
                label="Farmer must be located in Karnataka (illustrative)",
                mandatory=True,
            ),
            CriterionRule(
                criterion_id="irr-land",
                field="landholding_acres",
                operator="between",
                value=(0.5, 10.0),
                label="Landholding between 0.5 and 10.0 acres (illustrative)",
                mandatory=True,
            ),
            CriterionRule(
                criterion_id="irr-income",
                field="annual_income_inr",
                operator="lte",
                value=300000,
                label="Annual income at or below 300,000 INR (illustrative)",
                mandatory=True,
            ),
            CriterionRule(
                criterion_id="irr-type",
                field="irrigation_type",
                operator="in",
                value=("Rainfed", "Borewell", "Canal", "Drip", "Sprinkler", "Tank"),
                label="Recognized irrigation source (illustrative)",
                mandatory=False,
            ),
        ),
    ),
    ("DEMO-IRR-001", "2.0.0"): SchemeRuleSet(
        scheme_code="DEMO-IRR-001",
        rule_version="2.0.0",
        criteria=(
            CriterionRule(
                criterion_id="irr-state",
                field="state",
                operator="eq",
                value="Karnataka",
                label="Farmer must be located in Karnataka (illustrative)",
                mandatory=True,
            ),
            CriterionRule(
                criterion_id="irr-land",
                field="landholding_acres",
                operator="between",
                value=(0.5, 5.0),
                label="Smallholder landholding between 0.5 and 5.0 acres (illustrative)",
                mandatory=True,
            ),
            CriterionRule(
                criterion_id="irr-income",
                field="annual_income_inr",
                operator="lte",
                value=250000,
                label="Annual income at or below 250,000 INR (illustrative)",
                mandatory=True,
            ),
        ),
    ),
    ("DEMO-SEED-002", "1.0.0"): SchemeRuleSet(
        scheme_code="DEMO-SEED-002",
        rule_version="1.0.0",
        criteria=(
            CriterionRule(
                criterion_id="seed-state",
                field="state",
                operator="eq",
                value="Karnataka",
                label="Farmer must be located in Karnataka (illustrative)",
                mandatory=True,
            ),
            CriterionRule(
                criterion_id="seed-crop",
                field="primary_crop",
                operator="in",
                value=("Ragi", "Tur Dal", "Paddy", "Maize", "Jowar"),
                label="Primary crop in illustrative seed-support list",
                mandatory=True,
            ),
            CriterionRule(
                criterion_id="seed-land",
                field="landholding_acres",
                operator="gte",
                value=0.5,
                label="Minimum 0.5 acre cultivated land (illustrative)",
                mandatory=False,
            ),
        ),
    ),
    ("DEMO-SOLAR-005", "1.0.0"): SchemeRuleSet(
        scheme_code="DEMO-SOLAR-005",
        rule_version="1.0.0",
        requires_manual_verification=True,
        criteria=(
            CriterionRule(
                criterion_id="solar-state",
                field="state",
                operator="eq",
                value="Karnataka",
                label="Farmer must be located in Karnataka (illustrative)",
                mandatory=True,
            ),
            CriterionRule(
                criterion_id="solar-irrigation",
                field="irrigation_type",
                operator="in",
                value=("Borewell", "Drip", "Sprinkler"),
                label="Compatible irrigation infrastructure (illustrative)",
                mandatory=True,
            ),
            CriterionRule(
                criterion_id="solar-land",
                field="landholding_acres",
                operator="gte",
                value=1.0,
                label="Minimum 1.0 acre holding for pump installation (illustrative)",
                mandatory=True,
            ),
        ),
    ),
}

DEFAULT_RULE_VERSIONS: dict[str, str] = {
    "DEMO-IRR-001": "1.0.0",
    "DEMO-SEED-002": "1.0.0",
    "DEMO-SOLAR-005": "1.0.0",
    "PMFME": "1.0.0",
    "KCC": "1.0.0",
    "KA-KRISHI-BHAGYA": "1.0.0",
}

OFFICIAL_SCHEME_RULES: dict[tuple[str, str], SchemeRuleSet] = {
    ("PMFME", "1.0.0"): SchemeRuleSet(
        scheme_code="PMFME",
        rule_version="1.0.0",
        is_illustrative=False,
        requires_manual_verification=True,
        notes="Based on MoFPI / myScheme PMFME eligibility guidelines; operational extension post-FY2025-26 unconfirmed.",
        criteria=(
            CriterionRule(
                criterion_id="pmfme-age",
                field="age_years",
                operator="gte",
                value=18,
                label="Individual applicant must be at least 18 years old",
                mandatory=True,
            ),
            CriterionRule(
                criterion_id="pmfme-investment",
                field="plant_machinery_investment_inr",
                operator="lte",
                value=10000000,
                label="Plant and machinery investment must not exceed INR 1 crore",
                mandatory=True,
            ),
            CriterionRule(
                criterion_id="pmfme-turnover",
                field="annual_turnover_inr",
                operator="lte",
                value=50000000,
                label="Annual enterprise turnover must not exceed INR 5 crore",
                mandatory=True,
            ),
            CriterionRule(
                criterion_id="pmfme-odop",
                field="odop_aligned",
                operator="is_true",
                value=True,
                label="Alignment with One District One Product (ODOP) preference",
                mandatory=False,
            ),
        ),
    ),
    ("KCC", "1.0.0"): SchemeRuleSet(
        scheme_code="KCC",
        rule_version="1.0.0",
        is_illustrative=False,
        requires_manual_verification=True,
        notes="Based on myScheme KCC / RBI guidelines; bank appraisal and land/tenancy verification required.",
        criteria=(
            CriterionRule(
                criterion_id="kcc-land",
                field="landholding_acres",
                operator="gt",
                value=0,
                label="Cultivable landholding greater than 0 acres",
                mandatory=True,
            ),
            CriterionRule(
                criterion_id="kcc-role",
                field="cultivation_role",
                operator="in",
                value=("owner_cultivator", "tenant_farmer", "sharecropper", "allied_sector"),
                label="Eligible borrower category (owner cultivator, tenant, sharecropper, or allied sector)",
                mandatory=True,
            ),
        ),
    ),
    ("KA-KRISHI-BHAGYA", "1.0.0"): SchemeRuleSet(
        scheme_code="KA-KRISHI-BHAGYA",
        rule_version="1.0.0",
        is_illustrative=False,
        requires_manual_verification=True,
        notes="Based on Karnataka Department of Agriculture Krishi Bhagya guidelines.",
        criteria=(
            CriterionRule(
                criterion_id="kb-state",
                field="state",
                operator="eq",
                value="Karnataka",
                label="Permanent resident farmer in Karnataka",
                mandatory=True,
            ),
            CriterionRule(
                criterion_id="kb-rainfed",
                field="irrigation_type",
                operator="eq",
                value="Rainfed",
                label="Cultivating rain-fed agricultural land",
                mandatory=True,
            ),
            CriterionRule(
                criterion_id="kb-fruits",
                field="fruits_id_registered",
                operator="is_true",
                value=True,
                label="Valid FRUITS ID registration",
                mandatory=True,
            ),
            CriterionRule(
                criterion_id="kb-ownership",
                field="land_ownership_verified",
                operator="is_true",
                value=True,
                label="Legal ownership of proposed agricultural land (RTC/Pahani)",
                mandatory=True,
                requires_manual_verification=True,
            ),
        ),
    ),
}


def get_scheme_rule_set(scheme_code: str, rule_version: str | None = None) -> SchemeRuleSet:
    version = rule_version or DEFAULT_RULE_VERSIONS.get(scheme_code)
    if not version:
        raise InvalidSchemeRuleError(f"No rules registered for scheme {scheme_code!r}.")
    rule_set = OFFICIAL_SCHEME_RULES.get((scheme_code, version)) or ILLUSTRATIVE_SCHEME_RULES.get(
        (scheme_code, version)
    )
    if rule_set is None:
        raise InvalidSchemeRuleError(
            f"No rules found for scheme {scheme_code!r} version {version!r}."
        )
    validate_rule_set(rule_set)
    return rule_set


def build_rule_set_from_payload(
    scheme_code: str,
    rule_version: str,
    criteria_payload: list[dict[str, Any]],
    requires_manual_verification: bool = False,
    notes: str = "Admin-approved structured eligibility rule set.",
) -> SchemeRuleSet:
    if not isinstance(criteria_payload, list) or not criteria_payload:
        raise InvalidSchemeRuleError("criteria_payload must be a non-empty list of criterion objects.")

    parsed: list[CriterionRule] = []
    for idx, item in enumerate(criteria_payload):
        if not isinstance(item, dict):
            raise InvalidSchemeRuleError(f"Criterion at index {idx} must be a JSON object.")
        if "expression" in item or "code" in item or "eval" in item:
            raise InvalidSchemeRuleError("Arbitrary expressions or code are not permitted in eligibility rules.")
        criterion_id = str(item.get("criterion_id") or "").strip()
        field_name = str(item.get("field") or "").strip()
        operator = str(item.get("operator") or "").strip()
        label = str(item.get("label") or "").strip()
        if "value" not in item:
            raise InvalidSchemeRuleError(f"Criterion {criterion_id or idx} is missing 'value'.")
        parsed.append(
            CriterionRule(
                criterion_id=criterion_id,
                field=field_name,
                operator=operator,
                value=item["value"],
                label=label,
                mandatory=bool(item.get("mandatory", True)),
                requires_manual_verification=bool(item.get("requires_manual_verification", False)),
            )
        )

    rule_set = SchemeRuleSet(
        scheme_code=scheme_code,
        rule_version=rule_version,
        criteria=tuple(parsed),
        requires_manual_verification=requires_manual_verification,
        is_illustrative=False,
        notes=notes,
    )
    validate_rule_set(rule_set)
    return rule_set
