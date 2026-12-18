import unittest

from fastapi import HTTPException
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.main import app
from app.models import EligibilityAssessment, Farmer, Scheme, User
from app.routers.eligibility import (
    EligibilityAssessRequest,
    assess_eligibility_endpoint,
    list_farmer_assessments,
)
from app.rules.scheme_rules import (
    CriterionRule,
    InvalidSchemeRuleError,
    SchemeRuleSet,
    get_scheme_rule_set,
    validate_rule_set,
)
from app.services.eligibility_engine import AssessmentOutcome, evaluate_eligibility
from app.services.eligibility_persistence import (
    assess_and_persist_eligibility,
    get_farmer_assessments,
)


def _create_in_memory_session_factory():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def _fk_on(dbapi_conn, _record) -> None:
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(bind=engine)
    return sessionmaker(bind=engine, autocommit=False, autoflush=False, expire_on_commit=False)


class TestEligibilityEngine(unittest.TestCase):
    def test_likely_eligible_outcome(self) -> None:
        rules = get_scheme_rule_set("DEMO-IRR-001", "1.0.0")
        profile = {
            "state": "Karnataka",
            "landholding_acres": 3.5,
            "annual_income_inr": 185000,
            "irrigation_type": "Canal",
        }
        result = evaluate_eligibility(profile, rules)
        self.assertEqual(result.outcome, AssessmentOutcome.LIKELY_ELIGIBLE)
        self.assertTrue(result.is_eligible)
        self.assertEqual(len(result.matched_criteria), 4)
        self.assertEqual(result.unmet_criteria, [])
        self.assertEqual(result.unknown_criteria, [])
        self.assertIn("not an official government approval", result.explanation)

    def test_not_eligible_mandatory_failure(self) -> None:
        rules = get_scheme_rule_set("DEMO-IRR-001", "1.0.0")
        profile = {
            "state": "Maharashtra",
            "landholding_acres": 3.5,
            "annual_income_inr": 185000,
            "irrigation_type": "Canal",
        }
        result = evaluate_eligibility(profile, rules)
        self.assertEqual(result.outcome, AssessmentOutcome.NOT_ELIGIBLE)
        self.assertFalse(result.is_eligible)
        self.assertEqual(len(result.unmet_criteria), 1)
        self.assertEqual(result.unmet_criteria[0]["criterion_id"], "irr-state")

    def test_insufficient_information_not_treated_as_failed(self) -> None:
        rules = get_scheme_rule_set("DEMO-IRR-001", "1.0.0")
        profile = {
            "state": "Karnataka",
            "landholding_acres": None,
            "annual_income_inr": 150000,
            "irrigation_type": "Drip",
        }
        result = evaluate_eligibility(profile, rules)
        self.assertEqual(result.outcome, AssessmentOutcome.INSUFFICIENT_INFORMATION)
        self.assertFalse(result.is_eligible)
        self.assertEqual(result.unmet_criteria, [])
        self.assertEqual(len(result.unknown_criteria), 1)
        self.assertEqual(result.unknown_criteria[0]["field"], "landholding_acres")
        self.assertIn("not treated as failed", result.explanation)

    def test_manual_verification_outcome(self) -> None:
        rules = get_scheme_rule_set("DEMO-SOLAR-005", "1.0.0")
        profile = {
            "state": "Karnataka",
            "irrigation_type": "Borewell",
            "landholding_acres": 5.0,
        }
        result = evaluate_eligibility(profile, rules)
        self.assertEqual(result.outcome, AssessmentOutcome.MANUAL_VERIFICATION)
        self.assertFalse(result.is_eligible)
        self.assertEqual(len(result.matched_criteria), 3)
        self.assertIn("Manual verification is required", result.explanation)

    def test_multiple_criteria_with_optional_unmet_remains_likely_eligible(self) -> None:
        rules = get_scheme_rule_set("DEMO-SEED-002", "1.0.0")
        profile = {
            "state": "Karnataka",
            "primary_crop": "Ragi",
            "landholding_acres": 0.25,
        }
        result = evaluate_eligibility(profile, rules)
        self.assertEqual(result.outcome, AssessmentOutcome.LIKELY_ELIGIBLE)
        self.assertEqual(len(result.matched_criteria), 2)
        self.assertEqual(len(result.unmet_criteria), 1)
        self.assertFalse(result.unmet_criteria[0]["mandatory"])

    def test_invalid_scheme_rules_raise_error(self) -> None:
        invalid_sets = [
            SchemeRuleSet(scheme_code="", rule_version="1.0.0", criteria=()),
            SchemeRuleSet(
                scheme_code="DEMO-X",
                rule_version="1.0.0",
                criteria=(
                    CriterionRule("c1", "state", "unsupported_op", "Karnataka", "Bad op"),
                ),
            ),
            SchemeRuleSet(
                scheme_code="DEMO-X",
                rule_version="1.0.0",
                criteria=(
                    CriterionRule("c1", "landholding_acres", "between", (10, 2), "Bad range"),
                ),
            ),
            SchemeRuleSet(
                scheme_code="DEMO-X",
                rule_version="1.0.0",
                criteria=(
                    CriterionRule("dup", "state", "eq", "Karnataka", "One"),
                    CriterionRule("dup", "district", "eq", "Mandya", "Two"),
                ),
            ),
        ]
        for rule_set in invalid_sets:
            with self.assertRaises(InvalidSchemeRuleError):
                validate_rule_set(rule_set)

        with self.assertRaises(InvalidSchemeRuleError):
            get_scheme_rule_set("UNKNOWN-SCHEME")


class TestEligibilityPersistenceAndAPI(unittest.TestCase):
    def setUp(self) -> None:
        self.SessionFactory = _create_in_memory_session_factory()
        with self.SessionFactory() as db:
            farmer = Farmer(
                farmer_code="KA-TEST-001",
                full_name="Test Farmer",
                phone="+91-9000099999",
                state="Karnataka",
                district="Mandya",
                taluk="Maddur",
                village="Keelara",
                landholding_acres=6.0,
                irrigation_type="Canal",
                primary_crop="Sugarcane",
                social_category="General",
                annual_income_inr=200000,
                is_synthetic=True,
            )
            scheme = Scheme(
                scheme_code="DEMO-IRR-001",
                name="Demo Micro-Irrigation Support Scheme",
                department="Department of Agriculture (Demo)",
                benefit_type="Equipment Subsidy",
                max_benefit_inr=75000,
                description="Illustrative demo scheme.",
                eligibility_summary="Illustrative placeholder.",
                is_active=True,
                is_synthetic=True,
            )
            db.add_all([farmer, scheme])
            db.commit()
            self.farmer_id = farmer.id
            self.scheme_id = scheme.id

    def test_rule_version_tracking_and_repeat_assessment(self) -> None:
        with self.SessionFactory() as db:
            v1_first = assess_and_persist_eligibility(
                db, self.farmer_id, self.scheme_id, rule_version="1.0.0"
            )
            self.assertEqual(v1_first.rule_version, "1.0.0")
            self.assertEqual(v1_first.assessment_status, AssessmentOutcome.LIKELY_ELIGIBLE.value)

            v1_repeat = assess_and_persist_eligibility(
                db, self.farmer_id, self.scheme_id, rule_version="1.0.0"
            )
            self.assertEqual(v1_first.id, v1_repeat.id)

            v2 = assess_and_persist_eligibility(
                db, self.farmer_id, self.scheme_id, rule_version="2.0.0"
            )
            self.assertNotEqual(v1_first.id, v2.id)
            self.assertEqual(v2.rule_version, "2.0.0")
            self.assertEqual(v2.assessment_status, AssessmentOutcome.NOT_ELIGIBLE.value)

            all_rows = db.scalars(
                select(EligibilityAssessment).where(
                    EligibilityAssessment.farmer_id == self.farmer_id
                )
            ).all()
            self.assertEqual(len(all_rows), 2)

            history = get_farmer_assessments(db, self.farmer_id)
            self.assertEqual({item.rule_version for item in history}, {"1.0.0", "2.0.0"})

    def test_api_endpoints(self) -> None:
        route_paths = set(app.openapi()["paths"].keys())
        self.assertIn("/api/eligibility/assess", route_paths)
        self.assertIn("/api/eligibility/farmers/{farmer_id}", route_paths)

        admin_user = User(id=1, username="admin", full_name="Admin", password_hash="x", role="admin")
        with self.SessionFactory() as db:
            resp = assess_eligibility_endpoint(
                EligibilityAssessRequest(
                    farmer_id=self.farmer_id,
                    scheme_id=self.scheme_id,
                    rule_version="1.0.0",
                ),
                current_user=admin_user,
                db=db,
            )
            self.assertEqual(resp.assessment_status, "likely_eligible")
            self.assertEqual(resp.rule_version, "1.0.0")

            items = list_farmer_assessments(farmer_id=self.farmer_id, current_user=admin_user, db=db)
            self.assertEqual(len(items), 1)

            with self.assertRaises(HTTPException) as ctx:
                assess_eligibility_endpoint(
                    EligibilityAssessRequest(farmer_id=99999, scheme_id=self.scheme_id),
                    current_user=admin_user,
                    db=db,
                )
            self.assertEqual(ctx.exception.status_code, 404)


if __name__ == "__main__":
    unittest.main()
