from datetime import datetime, timezone
import unittest

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.main import app
from app.models import Application, Scheme, User
from app.routers.farmers import (
    FarmerCreateRequest,
    FarmerUpdateRequest,
    create_farmer_endpoint,
    delete_farmer_endpoint,
    get_farmer_endpoint,
    list_farmers_endpoint,
    update_farmer_endpoint,
)
from app.routers.schemes import discover_schemes_endpoint
from app.services.eligibility_persistence import (
    assess_and_persist_eligibility,
    get_farmer_assessments,
)
from data.verified_schemes import VERIFIED_SCHEMES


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


class TestFarmerOnboarding(unittest.TestCase):
    def setUp(self) -> None:
        self.SessionFactory = _create_in_memory_session_factory()
        self.admin_user = User(
            id=1, username="admin", full_name="Admin", password_hash="x", role="admin"
        )
        with self.SessionFactory() as db:
            for item in VERIFIED_SCHEMES:
                db.add(Scheme(**item))
            db.commit()
            self.kb_scheme_id = db.query(Scheme).filter_by(scheme_code="KA-KRISHI-BHAGYA").one().id
            self.kcc_scheme_id = db.query(Scheme).filter_by(scheme_code="KCC").one().id

    def test_openapi_farmer_routes_registered(self) -> None:
        paths = set(app.openapi()["paths"].keys())
        self.assertIn("/api/farmers", paths)
        self.assertIn("/api/farmers/{farmer_id}", paths)

    def test_create_retrieve_list_and_privacy(self) -> None:
        with self.SessionFactory() as db:
            created = create_farmer_endpoint(
                FarmerCreateRequest(
                    full_name="Siddappa Gowda",
                    age_years=42,
                    gender="male",
                    phone="+91-9000012345",
                    state="Karnataka",
                    district="Mandya",
                    pin_code="571401",
                    landholding_acres=2.5,
                    cultivation_role="owner_cultivator",
                    irrigation_type="Rainfed",
                    primary_crop="Ragi",
                    secondary_crops=["Tur Dal"],
                    farming_activity="crop_cultivation",
                ),
                current_user=self.admin_user,
                db=db,
            )
            self.assertEqual(created.full_name, "Siddappa Gowda")
            self.assertEqual(created.verification_source, "self_reported")
            self.assertFalse(created.is_synthetic)
            self.assertFalse(created.completeness.is_government_verified)
            self.assertEqual(created.completeness.required_completeness_percentage, 100.0)
            self.assertFalse(hasattr(created, "phone"))
            self.assertFalse(hasattr(created, "fruits_id_number"))

            fetched = get_farmer_endpoint(farmer_id=created.id, current_user=self.admin_user, db=db)
            self.assertEqual(fetched.farmer_code, created.farmer_code)

            listed = list_farmers_endpoint(
                state="Karnataka",
                district="Mandya",
                include_synthetic=False,
                limit=50,
                offset=0,
                _admin=self.admin_user,
                db=db,
            )
            self.assertEqual(len(listed), 1)
            self.assertEqual(listed[0].id, created.id)

    def test_invalid_inputs_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            FarmerCreateRequest(
                full_name="Underage Farmer",
                age_years=15,
                district="Mandya",
            )
        with self.assertRaises(ValidationError):
            FarmerCreateRequest(
                full_name="Bad Land",
                landholding_acres=-1.0,
                district="Mandya",
            )
        with self.assertRaises(ValidationError):
            FarmerCreateRequest(
                full_name="Bad Pin",
                pin_code="01234",
                district="Mandya",
            )
        with self.assertRaises(ValidationError):
            FarmerCreateRequest(
                full_name="Bad Irrigation",
                irrigation_type="InvalidSource",
                district="Mandya",
            )

    def test_partial_profile_completeness_and_scheme_missing_fields(self) -> None:
        with self.SessionFactory() as db:
            partial = create_farmer_endpoint(
                FarmerCreateRequest(
                    full_name="Minimal Farmer",
                    state="Karnataka",
                    district="Hassan",
                ),
                current_user=self.admin_user,
                db=db,
            )
            comp = partial.completeness
            self.assertLess(comp.required_completeness_percentage, 100.0)
            self.assertIn("landholding_acres", comp.missing_required_fields)
            self.assertIn("primary_crop", comp.missing_required_fields)
            self.assertIn("irrigation_type", comp.missing_required_fields)
            self.assertIn("KCC", comp.scheme_missing_fields)
            self.assertIn("KA-KRISHI-BHAGYA", comp.scheme_missing_fields)
            self.assertIn("PMFME", comp.scheme_missing_fields)

    def test_profile_update_invalidates_assessments_and_updates_discovery(self) -> None:
        with self.SessionFactory() as db:
            farmer = create_farmer_endpoint(
                FarmerCreateRequest(
                    full_name="Kempanna",
                    state="Karnataka",
                    district="Tumakuru",
                    landholding_acres=3.0,
                    irrigation_type="Rainfed",
                    primary_crop="Ragi",
                ),
                current_user=self.admin_user,
                db=db,
            )

            before_disc = discover_schemes_endpoint(
                farmer_id=farmer.id,
                category=None,
                include_unconfirmed=True,
                include_synthetic=False,
                current_user=self.admin_user,
                db=db,
            )
            kb_before = next(
                s for s in before_disc.schemes if s.scheme.scheme_code == "KA-KRISHI-BHAGYA"
            )
            self.assertEqual(kb_before.eligibility_status, "insufficient_information")

            first_assess = assess_and_persist_eligibility(
                db=db, farmer_id=farmer.id, scheme_id=self.kb_scheme_id, rule_version="1.0.0"
            )
            self.assertTrue(first_assess.is_current)

            update_farmer_endpoint(
                farmer_id=farmer.id,
                payload=FarmerUpdateRequest(
                    fruits_id_registered=True,
                    land_ownership_verified=True,
                    cultivation_role="owner_cultivator",
                ),
                current_user=self.admin_user,
                db=db,
            )

            history_after_update = get_farmer_assessments(db=db, farmer_id=farmer.id)
            self.assertEqual(len(history_after_update), 1)
            self.assertFalse(history_after_update[0].is_current)

            after_disc = discover_schemes_endpoint(
                farmer_id=farmer.id,
                category=None,
                include_unconfirmed=True,
                include_synthetic=False,
                current_user=self.admin_user,
                db=db,
            )
            kb_after = next(
                s for s in after_disc.schemes if s.scheme.scheme_code == "KA-KRISHI-BHAGYA"
            )
            self.assertEqual(kb_after.eligibility_status, "manual_verification")
            self.assertEqual(kb_after.unknown_criteria, [])

            reassessed = assess_and_persist_eligibility(
                db=db, farmer_id=farmer.id, scheme_id=self.kb_scheme_id
            )
            self.assertTrue(reassessed.is_current)
            self.assertEqual(reassessed.rule_version, "1.0.0")
            self.assertEqual(reassessed.assessment_status, "manual_verification")

    def test_delete_farmer_when_permitted_and_blocked_for_active_application(self) -> None:
        with self.SessionFactory() as db:
            farmer = create_farmer_endpoint(
                FarmerCreateRequest(
                    full_name="Deletable Farmer",
                    state="Karnataka",
                    district="Mysuru",
                ),
                current_user=self.admin_user,
                db=db,
            )
            res = delete_farmer_endpoint(farmer_id=farmer.id, current_user=self.admin_user, db=db)
            self.assertTrue(res["deleted"])

            with self.assertRaises(HTTPException) as ctx:
                get_farmer_endpoint(farmer_id=farmer.id, current_user=self.admin_user, db=db)
            self.assertEqual(ctx.exception.status_code, 404)

            protected = create_farmer_endpoint(
                FarmerCreateRequest(
                    full_name="Protected Farmer",
                    state="Karnataka",
                    district="Mysuru",
                ),
                current_user=self.admin_user,
                db=db,
            )
            db.add(
                Application(
                    application_number="KS-TEST-APP-001",
                    farmer_id=protected.id,
                    scheme_id=self.kcc_scheme_id,
                    status="submitted",
                    requested_amount_inr=50000,
                    remarks="Submitted test app",
                    submitted_at=datetime.now(timezone.utc),
                )
            )
            db.commit()

            with self.assertRaises(HTTPException) as conflict_ctx:
                delete_farmer_endpoint(farmer_id=protected.id, current_user=self.admin_user, db=db)
            self.assertEqual(conflict_ctx.exception.status_code, 409)


if __name__ == "__main__":
    unittest.main()
