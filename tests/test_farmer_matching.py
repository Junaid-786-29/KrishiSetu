from datetime import datetime, timedelta, timezone
import unittest

from fastapi import HTTPException
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.models import (
    EligibilityAssessment,
    Farmer,
    FarmerDocument,
    NotificationEvent,
    ProposedEligibilityRule,
    Scheme,
    SchemeVersion,
)
from app.routers.matching import (
    get_matching_detail_endpoint,
    list_farmer_notifications_endpoint,
    list_matching_results_endpoint,
    refresh_matching_endpoint,
    run_matching_endpoint,
)
from app.rules.scheme_rules import InvalidSchemeRuleError
from app.services.auth_service import create_staff_or_admin_user, register_farmer_account
from app.services.farmer_matching import run_farmer_matching
from app.services.scheme_versioning import review_proposed_eligibility_rule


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


class TestFarmerMatching(unittest.TestCase):
    def setUp(self) -> None:
        self.session_factory = _create_in_memory_session_factory()

    def _seed_farmer_and_user(
        self,
        db,
        username: str = "farmer_a",
        state: str = "Karnataka",
        district: str = "Mandya",
        landholding_acres: float | None = 2.5,
        irrigation_type: str | None = "Rainfed",
        cultivation_role: str | None = "owner_cultivator",
        fruits_id_registered: bool | None = True,
        land_ownership_verified: bool | None = True,
    ):
        user = register_farmer_account(
            db,
            username=username,
            password="StrongPassword123!",
            full_name=f"Farmer {username}",
            state=state,
            district=district,
        )
        farmer = db.get(Farmer, user.farmer_id)
        farmer.landholding_acres = landholding_acres
        farmer.irrigation_type = irrigation_type
        farmer.cultivation_role = cultivation_role
        farmer.fruits_id_registered = fruits_id_registered
        farmer.land_ownership_verified = land_ownership_verified
        db.commit()
        db.refresh(farmer)
        return user, farmer

    def _seed_scheme(
        self,
        db,
        code: str,
        name: str,
        operational_status: str = "active",
        state: str = "Karnataka",
        applicable_districts: list[str] | None = None,
        is_synthetic: bool = False,
        is_active: bool = True,
        last_verified_at: datetime | None = None,
        effective_from: datetime | None = None,
        effective_until: datetime | None = None,
    ) -> Scheme:
        scheme = Scheme(
            scheme_code=code,
            name=name,
            department="Agriculture Department",
            category="Subsidy",
            benefit_type="Subsidy",
            max_benefit_inr=50000,
            benefits={"grant": "INR 50,000"},
            description=name,
            eligibility_summary="Farmer eligibility",
            required_documents=["Aadhaar Card"],
            application_url="https://raitamitra.karnataka.gov.in/",
            official_source_url="https://raitamitra.karnataka.gov.in/",
            operational_status=operational_status,
            state=state,
            applicable_districts=applicable_districts or [],
            last_verified_at=last_verified_at,
            effective_from=effective_from,
            effective_until=effective_until,
            is_active=is_active,
            is_synthetic=is_synthetic,
        )
        db.add(scheme)
        db.commit()
        db.refresh(scheme)
        return scheme

    def test_verified_operational_district_and_effective_date_filtering(self) -> None:
        now = datetime.now(timezone.utc)
        with self.session_factory() as db:
            _, farmer = self._seed_farmer_and_user(db, district="Mandya")

            # Valid verified active scheme for Mandya
            self._seed_scheme(
                db,
                code="KCC",
                name="Kisan Credit Card",
                state="All India",
                operational_status="active",
                last_verified_at=now,
            )
            # Excluded: synthetic
            self._seed_scheme(
                db,
                code="DEMO-IRR-001",
                name="Synthetic Demo",
                is_synthetic=True,
                last_verified_at=now,
            )
            # Excluded: unconfirmed
            self._seed_scheme(
                db,
                code="PMFME",
                name="PMFME Unconfirmed",
                state="All India",
                operational_status="unconfirmed",
                is_active=False,
                last_verified_at=now,
            )
            # Excluded: expired
            self._seed_scheme(
                db,
                code="KA-EXP",
                name="Expired Scheme",
                operational_status="expired",
                last_verified_at=now,
            )
            # Excluded: wrong district
            self._seed_scheme(
                db,
                code="KA-DIST",
                name="Mysuru Only Scheme",
                applicable_districts=["Mysuru"],
                last_verified_at=now,
            )
            # Excluded: effective_until in past
            self._seed_scheme(
                db,
                code="KA-PAST",
                name="Past Effective Window",
                last_verified_at=now,
                effective_until=now - timedelta(days=1),
            )
            # Excluded: not verified
            self._seed_scheme(
                db,
                code="KA-UNVER",
                name="Unverified Scheme",
                last_verified_at=None,
            )

            res = run_farmer_matching(db, farmer.id, persist=True, now=now)
            codes = [item["scheme_code"] for item in res["results"]]
            self.assertEqual(codes, ["KCC"])
            self.assertEqual(res["results"][0]["government_level"], "central")
            self.assertTrue(res["results"][0]["is_preliminary_only"])

    def test_approved_vs_inactive_rules_and_validation(self) -> None:
        now = datetime.now(timezone.utc)
        with self.session_factory() as db:
            admin = create_staff_or_admin_user(
                db, "admin_m", "AdminPass123!", role="admin", full_name="Admin M"
            )
            _, farmer = self._seed_farmer_and_user(db, district="Mandya", landholding_acres=2.0)

            scheme = self._seed_scheme(
                db,
                code="KA-NEW-SUBSIDY",
                name="Karnataka Verified Subsidy",
                state="Karnataka",
                last_verified_at=now,
            )
            sv = SchemeVersion(
                scheme_id=scheme.id,
                proposal_type="create_scheme",
                approval_status="approved",
                version_number=2,
                proposed_values={"scheme_code": "KA-NEW-SUBSIDY"},
            )
            db.add(sv)
            db.flush()

            # Invalid arbitrary expression rule must be rejected before activation
            bad_rule = ProposedEligibilityRule(
                scheme_version_id=sv.id,
                scheme_id=scheme.id,
                rule_version="1.0.0",
                criteria_payload=[{"expression": "farmer.landholding_acres > 1"}],
                status="pending_review",
                is_active=False,
            )
            db.add(bad_rule)
            db.commit()

            with self.assertRaises(InvalidSchemeRuleError):
                review_proposed_eligibility_rule(db, bad_rule.id, "active", admin)

            # While inactive, scheme must remain unassessed (not assumed eligible)
            res_before = run_farmer_matching(db, farmer.id, persist=True)
            self.assertEqual(res_before["results"][0]["eligibility_outcome"], "unassessed")
            self.assertEqual(res_before["results"][0]["match_category"], "rules_pending_approval")

            # Admin configures valid structured criteria and activates rule v2.0.0
            good_rule = ProposedEligibilityRule(
                scheme_version_id=sv.id,
                scheme_id=scheme.id,
                rule_version="2.0.0",
                criteria_payload=[
                    {
                        "criterion_id": "new-state",
                        "field": "state",
                        "operator": "eq",
                        "value": "Karnataka",
                        "label": "Must be in Karnataka",
                        "mandatory": True,
                    },
                    {
                        "criterion_id": "new-land",
                        "field": "landholding_acres",
                        "operator": "gte",
                        "value": 1.0,
                        "label": "At least 1 acre",
                        "mandatory": True,
                    },
                ],
                status="pending_review",
                is_active=False,
            )
            db.add(good_rule)
            db.commit()
            review_proposed_eligibility_rule(db, good_rule.id, "active", admin)

            res_after = run_farmer_matching(db, farmer.id, persist=True)
            item = res_after["results"][0]
            self.assertEqual(item["eligibility_outcome"], "likely_eligible")
            self.assertEqual(item["scheme_version"], 2)
            self.assertEqual(item["rule_version"], "2.0.0")

            # Activate v2.1.0 and verify old assessment history is preserved with is_current=False
            newer_rule = ProposedEligibilityRule(
                scheme_version_id=sv.id,
                scheme_id=scheme.id,
                rule_version="2.1.0",
                criteria_payload=[
                    {
                        "criterion_id": "new-state-2",
                        "field": "state",
                        "operator": "eq",
                        "value": "Karnataka",
                        "label": "Must be in Karnataka",
                        "mandatory": True,
                    },
                    {
                        "criterion_id": "new-land-min",
                        "field": "landholding_acres",
                        "operator": "gte",
                        "value": 5.0,
                        "label": "At least 5 acres",
                        "mandatory": True,
                    },
                ],
                status="pending_review",
                is_active=False,
            )
            db.add(newer_rule)
            db.commit()
            review_proposed_eligibility_rule(db, newer_rule.id, "active", admin)

            res_v21 = run_farmer_matching(db, farmer.id, persist=True)
            self.assertEqual(res_v21["results"][0]["eligibility_outcome"], "not_eligible")

            history = list(
                db.scalars(
                    select(EligibilityAssessment)
                    .where(
                        EligibilityAssessment.farmer_id == farmer.id,
                        EligibilityAssessment.scheme_id == scheme.id,
                    )
                    .order_by(EligibilityAssessment.id.asc())
                ).all()
            )
            self.assertEqual(len(history), 2)
            self.assertFalse(history[0].is_current)
            self.assertTrue(history[1].is_current)

    def test_all_four_outcomes_missing_data_documents_and_notification_idempotency(self) -> None:
        now = datetime.now(timezone.utc)
        with self.session_factory() as db:
            admin = create_staff_or_admin_user(
                db, "admin_m2", "AdminPass123!", role="admin", full_name="Admin M2"
            )
            _, farmer = self._seed_farmer_and_user(
                db,
                username="farmer_outcomes",
                district="Mandya",
                landholding_acres=2.0,
                irrigation_type=None,
                cultivation_role="owner_cultivator",
                fruits_id_registered=True,
                land_ownership_verified=True,
            )
            # KCC -> manual_verification (requires_manual_verification=True)
            kcc = self._seed_scheme(
                db, code="KCC", name="KCC", state="All India", last_verified_at=now
            )
            # KA-KRISHI-BHAGYA -> insufficient_information because irrigation_type is None
            kb = self._seed_scheme(
                db,
                code="KA-KRISHI-BHAGYA",
                name="Krishi Bhagya",
                state="Karnataka",
                last_verified_at=now,
            )
            # Custom scheme with active rule -> likely_eligible
            custom_ok = self._seed_scheme(
                db, code="KA-CUSTOM-OK", name="Custom OK", state="Karnataka", last_verified_at=now
            )
            # Custom scheme with active rule -> not_eligible
            custom_no = self._seed_scheme(
                db, code="KA-CUSTOM-NO", name="Custom NO", state="Karnataka", last_verified_at=now
            )

            for scheme, rv, min_acres in (
                (custom_ok, "1.0.0", 1.0),
                (custom_no, "1.0.0", 10.0),
            ):
                sv = SchemeVersion(
                    scheme_id=scheme.id,
                    proposal_type="create_scheme",
                    approval_status="approved",
                    version_number=1,
                    proposed_values={"scheme_code": scheme.scheme_code},
                )
                db.add(sv)
                db.flush()
                pr = ProposedEligibilityRule(
                    scheme_version_id=sv.id,
                    scheme_id=scheme.id,
                    rule_version=rv,
                    criteria_payload=[
                        {
                            "criterion_id": f"{scheme.scheme_code}-land",
                            "field": "landholding_acres",
                            "operator": "gte",
                            "value": min_acres,
                            "label": "Landholding",
                            "mandatory": True,
                        }
                    ],
                    status="pending_review",
                    is_active=False,
                )
                db.add(pr)
                db.commit()
                review_proposed_eligibility_rule(db, pr.id, "active", admin)

            db.add(
                FarmerDocument(
                    farmer_id=farmer.id,
                    document_type="aadhaar_card",
                    document_status="available",
                    scheme_id=kcc.id,
                )
            )
            db.commit()

            first_run = run_farmer_matching(db, farmer.id, persist=True)
            by_code = {item["scheme_code"]: item for item in first_run["results"]}

            self.assertEqual(by_code["KCC"]["eligibility_outcome"], "manual_verification")
            self.assertEqual(
                by_code["KA-KRISHI-BHAGYA"]["eligibility_outcome"], "insufficient_information"
            )
            self.assertEqual(by_code["KA-CUSTOM-OK"]["eligibility_outcome"], "likely_eligible")
            self.assertEqual(by_code["KA-CUSTOM-NO"]["eligibility_outcome"], "not_eligible")
            self.assertGreater(len(by_code["KA-KRISHI-BHAGYA"]["missing_farmer_information"]), 0)
            self.assertIn("readiness_percentage", by_code["KCC"]["document_readiness"])

            # Idempotency: running matching again without changes creates 0 new notification events
            second_run = run_farmer_matching(db, farmer.id, persist=True)
            self.assertEqual(second_run["notifications_created_count"], 0)

            # Updating irrigation_type to Rainfed triggers outcome change + newly_matched for Krishi Bhagya
            farmer.irrigation_type = "Rainfed"
            db.commit()
            third_run = run_farmer_matching(db, farmer.id, persist=True)
            by_code_3 = {item["scheme_code"]: item for item in third_run["results"]}
            self.assertEqual(
                by_code_3["KA-KRISHI-BHAGYA"]["eligibility_outcome"], "manual_verification"
            )
            events = list(
                db.scalars(
                    select(NotificationEvent).where(
                        NotificationEvent.farmer_id == farmer.id,
                        NotificationEvent.scheme_id == kb.id,
                        NotificationEvent.event_type == "eligibility_outcome_changed",
                    )
                ).all()
            )
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0].previous_outcome, "insufficient_information")
            self.assertEqual(events[0].new_outcome, "manual_verification")

    def test_api_endpoints_and_farmer_isolation(self) -> None:
        now = datetime.now(timezone.utc)
        with self.session_factory() as db:
            user_a, farmer_a = self._seed_farmer_and_user(db, username="iso_a")
            user_b, farmer_b = self._seed_farmer_and_user(db, username="iso_b")
            kcc = self._seed_scheme(
                db, code="KCC", name="KCC", state="All India", last_verified_at=now
            )

            res = run_matching_endpoint(farmer_id=farmer_a.id, current_user=user_a, db=db)
            self.assertEqual(res.total_matched_schemes, 1)

            listed = list_matching_results_endpoint(farmer_id=farmer_a.id, current_user=user_a, db=db)
            self.assertEqual(listed.total_matched_schemes, 1)

            refreshed = refresh_matching_endpoint(farmer_id=farmer_a.id, current_user=user_a, db=db)
            self.assertEqual(refreshed.notifications_created_count, 0)

            detail = get_matching_detail_endpoint(
                farmer_id=farmer_a.id, scheme_id=kcc.id, current_user=user_a, db=db
            )
            self.assertEqual(detail.scheme_code, "KCC")

            notifs = list_farmer_notifications_endpoint(
                farmer_id=farmer_a.id, current_user=user_a, db=db
            )
            self.assertGreaterEqual(len(notifs), 1)

            with self.assertRaises(HTTPException) as ctx:
                run_matching_endpoint(farmer_id=farmer_a.id, current_user=user_b, db=db)
            self.assertEqual(ctx.exception.status_code, 403)

            with self.assertRaises(HTTPException) as ctx2:
                list_farmer_notifications_endpoint(
                    farmer_id=farmer_b.id, current_user=user_a, db=db
                )
            self.assertEqual(ctx2.exception.status_code, 403)


if __name__ == "__main__":
    unittest.main()
