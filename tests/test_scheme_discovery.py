from datetime import datetime, timezone
import unittest

from fastapi import HTTPException
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.main import app
from app.models import Farmer, Scheme, User
from app.routers.schemes import (
    discover_schemes_endpoint,
    get_scheme_endpoint,
    list_scheme_categories_endpoint,
    list_schemes_endpoint,
)
from data.synthetic_demo_data import SYNTHETIC_SCHEMES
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


class TestSchemeDiscovery(unittest.TestCase):
    def setUp(self) -> None:
        self.SessionFactory = _create_in_memory_session_factory()
        with self.SessionFactory() as db:
            self.ka_farmer = Farmer(
                farmer_code="KA-DISC-001",
                full_name="Test Karnataka Farmer",
                phone="+91-9000088881",
                state="Karnataka",
                district="Mandya",
                taluk="Maddur",
                village="Keelara",
                landholding_acres=3.5,
                irrigation_type="Rainfed",
                primary_crop="Ragi",
                social_category="General",
                annual_income_inr=150000,
                is_synthetic=True,
            )
            self.mh_farmer = Farmer(
                farmer_code="MH-DISC-002",
                full_name="Test Maharashtra Farmer",
                phone="+91-9000088882",
                state="Maharashtra",
                district="Pune",
                taluk="Baramati",
                village="Malegaon",
                landholding_acres=2.0,
                irrigation_type="Canal",
                primary_crop="Sugarcane",
                social_category="General",
                annual_income_inr=180000,
                is_synthetic=True,
            )
            db.add_all([self.ka_farmer, self.mh_farmer])

            for item in VERIFIED_SCHEMES:
                db.add(Scheme(**item))

            for item in SYNTHETIC_SCHEMES[:2]:
                db.add(
                    Scheme(
                        category="Demo / Illustrative",
                        operational_status="unconfirmed",
                        state="Karnataka",
                        **item,
                    )
                )

            db.add(
                Scheme(
                    scheme_code="EXP-TEST-001",
                    name="Expired Test Scheme",
                    department="Test Dept",
                    category="Test Category",
                    benefit_type="Grant",
                    max_benefit_inr=1000,
                    benefits={},
                    description="Expired test entry",
                    eligibility_summary="Expired",
                    required_documents=[],
                    operational_status="expired",
                    state="Karnataka",
                    applicable_districts=[],
                    last_verified_at=datetime(2025, 1, 1, tzinfo=timezone.utc),
                    is_active=False,
                    is_synthetic=True,
                )
            )
            db.add(
                Scheme(
                    scheme_code="DIST-TEST-001",
                    name="Belagavi Only Test Scheme",
                    department="Test Dept",
                    category="Regional Support",
                    benefit_type="Grant",
                    max_benefit_inr=5000,
                    benefits={},
                    description="District-scoped test entry",
                    eligibility_summary="Belagavi district only",
                    required_documents=[],
                    operational_status="active",
                    state="Karnataka",
                    applicable_districts=["Belagavi"],
                    last_verified_at=datetime(2026, 12, 17, tzinfo=timezone.utc),
                    is_active=True,
                    is_synthetic=False,
                )
            )
            db.commit()
            self.ka_farmer_id = self.ka_farmer.id
            self.mh_farmer_id = self.mh_farmer.id
            self.kcc_id = db.query(Scheme).filter_by(scheme_code="KCC").one().id

    def test_openapi_routes_registered(self) -> None:
        paths = set(app.openapi()["paths"].keys())
        self.assertIn("/api/schemes", paths)
        self.assertIn("/api/schemes/{scheme_id}", paths)
        self.assertIn("/api/schemes/discover/{farmer_id}", paths)
        self.assertIn("/api/schemes/categories", paths)

    def test_scheme_listing_and_operational_status_filtering(self) -> None:
        with self.SessionFactory() as db:
            default_list = list_schemes_endpoint(
                state=None,
                district=None,
                category=None,
                operational_status=None,
                include_expired=False,
                include_unconfirmed=True,
                include_synthetic=True,
                db=db,
            )
            codes = {s.scheme_code for s in default_list}
            self.assertNotIn("EXP-TEST-001", codes)
            self.assertIn("PMFME", codes)
            self.assertIn("KCC", codes)
            self.assertIn("KA-KRISHI-BHAGYA", codes)

            pmfme = next(s for s in default_list if s.scheme_code == "PMFME")
            self.assertEqual(pmfme.operational_status, "unconfirmed")
            self.assertIsNotNone(pmfme.status_warning)

            active_only = list_schemes_endpoint(
                state=None,
                district=None,
                category=None,
                operational_status="active",
                include_expired=False,
                include_unconfirmed=False,
                include_synthetic=False,
                db=db,
            )
            self.assertEqual({s.scheme_code for s in active_only}, {"KCC", "KA-KRISHI-BHAGYA", "DIST-TEST-001"})

    def test_scheme_details_and_official_metadata(self) -> None:
        with self.SessionFactory() as db:
            detail = get_scheme_endpoint(scheme_id=self.kcc_id, db=db)
            self.assertEqual(detail.scheme_code, "KCC")
            self.assertEqual(detail.scheme_name, "Kisan Credit Card (KCC)")
            self.assertEqual(detail.official_source_url, "https://www.myscheme.gov.in/schemes/kcc")
            self.assertEqual(detail.application_url, "https://www.jansamarth.in/")
            self.assertIsNotNone(detail.last_verified_at)
            self.assertGreater(len(detail.required_documents), 0)
            self.assertFalse(detail.is_synthetic)

            with self.assertRaises(HTTPException) as ctx:
                get_scheme_endpoint(scheme_id=99999, db=db)
            self.assertEqual(ctx.exception.status_code, 404)

    def test_category_and_state_filtering(self) -> None:
        with self.SessionFactory() as db:
            categories = list_scheme_categories_endpoint(include_synthetic=False, db=db)
            self.assertIn("Agricultural Credit", categories)
            self.assertIn("Food Processing & Value Addition", categories)
            self.assertIn("Irrigation & Water Conservation", categories)

            mh_schemes = list_schemes_endpoint(
                state="Maharashtra",
                district=None,
                category=None,
                operational_status=None,
                include_expired=False,
                include_unconfirmed=True,
                include_synthetic=False,
                db=db,
            )
            mh_codes = {s.scheme_code for s in mh_schemes}
            self.assertEqual(mh_codes, {"KCC", "PMFME"})

            ka_mandya = list_schemes_endpoint(
                state="Karnataka",
                district="Mandya",
                category=None,
                operational_status=None,
                include_expired=False,
                include_unconfirmed=True,
                include_synthetic=False,
                db=db,
            )
            self.assertNotIn("DIST-TEST-001", {s.scheme_code for s in ka_mandya})

    def test_farmer_discovery_unknown_criteria_and_synthetic_compatibility(self) -> None:
        admin_user = User(id=1, username="admin", full_name="Admin", password_hash="x", role="admin")
        with self.SessionFactory() as db:
            resp = discover_schemes_endpoint(
                farmer_id=self.ka_farmer_id,
                category=None,
                include_unconfirmed=True,
                include_synthetic=False,
                current_user=admin_user,
                db=db,
            )
            self.assertEqual(resp.state, "Karnataka")
            self.assertEqual(resp.district, "Mandya")

            by_code = {item.scheme.scheme_code: item for item in resp.schemes}
            self.assertIn("KCC", by_code)
            self.assertIn("KA-KRISHI-BHAGYA", by_code)
            self.assertIn("PMFME", by_code)
            self.assertNotIn("DEMO-IRR-001", by_code)

            kb = by_code["KA-KRISHI-BHAGYA"]
            self.assertEqual(kb.eligibility_status, "insufficient_information")
            self.assertEqual(kb.match_category, "needs_more_info")
            self.assertGreater(len(kb.unknown_criteria), 0)

            pmfme = by_code["PMFME"]
            self.assertIsNotNone(pmfme.status_warning)

            with_synthetic = discover_schemes_endpoint(
                farmer_id=self.ka_farmer_id,
                category=None,
                include_unconfirmed=True,
                include_synthetic=True,
                current_user=admin_user,
                db=db,
            )
            syn_codes = {item.scheme.scheme_code for item in with_synthetic.schemes}
            self.assertIn("DEMO-IRR-001", syn_codes)
            demo_irr = next(i for i in with_synthetic.schemes if i.scheme.scheme_code == "DEMO-IRR-001")
            self.assertTrue(demo_irr.scheme.is_synthetic)
            self.assertEqual(demo_irr.eligibility_status, "likely_eligible")
            self.assertEqual(demo_irr.match_category, "potential_match")

    def test_missing_farmer_profile_returns_404(self) -> None:
        admin_user = User(id=1, username="admin", full_name="Admin", password_hash="x", role="admin")
        with self.SessionFactory() as db:
            with self.assertRaises(HTTPException) as ctx:
                discover_schemes_endpoint(
                    farmer_id=99999,
                    category=None,
                    include_unconfirmed=True,
                    include_synthetic=False,
                    current_user=admin_user,
                    db=db,
                )
            self.assertEqual(ctx.exception.status_code, 404)


if __name__ == "__main__":
    unittest.main()
