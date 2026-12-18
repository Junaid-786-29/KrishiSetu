from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from app.rules.scheme_rules import CriterionRule, SchemeRuleSet, validate_rule_set


class AssessmentOutcome(str, Enum):
    LIKELY_ELIGIBLE = "likely_eligible"
    NOT_ELIGIBLE = "not_eligible"
    INSUFFICIENT_INFORMATION = "insufficient_information"
    MANUAL_VERIFICATION = "manual_verification"


@dataclass(frozen=True)
class EligibilityEvaluationResult:
    scheme_code: str
    rule_version: str
    outcome: AssessmentOutcome
    is_eligible: bool
    match_score: float
    matched_criteria: list[dict[str, Any]]
    unmet_criteria: list[dict[str, Any]]
    unknown_criteria: list[dict[str, Any]]
    explanation: str
    assessed_at: datetime


def _extract_field(profile: Any, field_name: str) -> Any:
    if isinstance(profile, Mapping):
        return profile.get(field_name)
    return getattr(profile, field_name, None)


def _is_missing(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str) and not value.strip():
        return True
    return False


def _evaluate_operator(actual: Any, operator: str, expected: Any) -> bool:
    if operator == "eq":
        return actual == expected
    if operator == "neq":
        return actual != expected
    if operator == "in":
        return actual in expected
    if operator == "not_in":
        return actual not in expected
    if operator == "is_true":
        return bool(actual) is expected
    if not isinstance(actual, (int, float)) or isinstance(actual, bool):
        return False
    if operator == "gte":
        return actual >= expected
    if operator == "lte":
        return actual <= expected
    if operator == "gt":
        return actual > expected
    if operator == "lt":
        return actual < expected
    if operator == "between":
        return expected[0] <= actual <= expected[1]
    return False


def _serialize_criterion(criterion: CriterionRule, actual: Any, reason: str) -> dict[str, Any]:
    expected = list(criterion.value) if isinstance(criterion.value, (tuple, set, frozenset)) else criterion.value
    return {
        "criterion_id": criterion.criterion_id,
        "field": criterion.field,
        "label": criterion.label,
        "mandatory": criterion.mandatory,
        "operator": criterion.operator,
        "expected": expected,
        "actual": actual,
        "reason": reason,
    }


def _build_explanation(
    rule_set: SchemeRuleSet,
    outcome: AssessmentOutcome,
    matched: list[dict[str, Any]],
    unmet: list[dict[str, Any]],
    unknown: list[dict[str, Any]],
) -> str:
    parts = [
        f"Illustrative assessment (not an official government approval) for {rule_set.scheme_code} "
        f"(rule v{rule_set.rule_version}): outcome is '{outcome.value}'."
    ]
    if matched:
        parts.append("Matched: " + "; ".join(item["label"] for item in matched) + ".")
    if unmet:
        parts.append("Unmet: " + "; ".join(item["label"] for item in unmet) + ".")
    if unknown:
        parts.append(
            "Missing/unknown information (not treated as failed): "
            + "; ".join(f"{item['label']} ({item['field']})" for item in unknown)
            + "."
        )
    if outcome == AssessmentOutcome.MANUAL_VERIFICATION:
        parts.append("Manual verification is required before any final determination.")
    return " ".join(parts)


def evaluate_eligibility(profile: Any, rule_set: SchemeRuleSet) -> EligibilityEvaluationResult:
    validate_rule_set(rule_set)

    matched: list[dict[str, Any]] = []
    unmet: list[dict[str, Any]] = []
    unknown: list[dict[str, Any]] = []
    manual_trigger = rule_set.requires_manual_verification

    for criterion in rule_set.criteria:
        actual = _extract_field(profile, criterion.field)
        if _is_missing(actual):
            unknown.append(_serialize_criterion(criterion, None, "missing_information"))
            if criterion.requires_manual_verification:
                manual_trigger = True
            continue

        if _evaluate_operator(actual, criterion.operator, criterion.value):
            matched.append(_serialize_criterion(criterion, actual, "matched"))
            if criterion.requires_manual_verification:
                manual_trigger = True
        else:
            unmet.append(_serialize_criterion(criterion, actual, "unmet"))

    mandatory_unmet = any(item["mandatory"] for item in unmet)
    mandatory_unknown = any(item["mandatory"] for item in unknown)

    if mandatory_unmet:
        outcome = AssessmentOutcome.NOT_ELIGIBLE
    elif mandatory_unknown:
        outcome = AssessmentOutcome.INSUFFICIENT_INFORMATION
    elif manual_trigger:
        outcome = AssessmentOutcome.MANUAL_VERIFICATION
    else:
        outcome = AssessmentOutcome.LIKELY_ELIGIBLE

    total = len(rule_set.criteria)
    match_score = round(len(matched) / total, 4) if total else 0.0
    explanation = _build_explanation(rule_set, outcome, matched, unmet, unknown)

    return EligibilityEvaluationResult(
        scheme_code=rule_set.scheme_code,
        rule_version=rule_set.rule_version,
        outcome=outcome,
        is_eligible=outcome == AssessmentOutcome.LIKELY_ELIGIBLE,
        match_score=match_score,
        matched_criteria=matched,
        unmet_criteria=unmet,
        unknown_criteria=unknown,
        explanation=explanation,
        assessed_at=datetime.now(timezone.utc),
    )
