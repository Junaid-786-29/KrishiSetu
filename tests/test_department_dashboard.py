import json
import unittest

from fastapi import HTTPException
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.requests import Request

from app.database import Base
from app.dependencies.auth import require_roles
from app.main import STATIC_DIR, app
from app.models import Application, EligibilityAssessment, Farmer, FarmerDocument, Scheme
from app.routers.admin import (
    aggregate_summary_endpoint,
    application_status_stats_endpoint,
    district_stats_endpoint,
    document_stats_endpoint,
    eligibility_stats_endpoint,
    scheme_category_stats_endpoint,
    scheme_monitoring_endpoint,
)
from app.routers.pages import department_dashboard_page
from app.services.auth_service import create_staff_or_admin_user, register_farmer_account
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


class TestDepartmentDashboard(unittest.TestCase):
    def setUp(self) -> None:
        self.SessionFactory = _create_in_memory_session_factory()
        with self.SessionFactory() as db:
            self.admin = create_staff_or_admin_user(
                db, "dept_admin", "StrongPass123", "Dept Admin", "admin"
            )
            self.officer = create_staff_or_admin_user(
                db, "dept_officer1", "StrongPass123", "Dept Officer", "department_officer"
            )
            self.farmer_user = register_farmer_account(
                db,
                username="dept_test_farmer",
                password="StrongPass123",
                full_name="Private Farmer Name",
                district="Mandya",
            )
            farmer_rec = db.get(Farmer, self.farmer_user.farmer_id)
            farmer_rec.phone = "+91-9999988888"
            farmer_rec.fruits_id_number = "FRUITS-SECRET-999"

            demo_farmer = Farmer(
                farmer_code="KA-DEMO-999",
                full_name="Demo Farmer",
                phone="+91-9000000999",
                state="Karnataka",
                district="Belagavi",
                is_synthetic=True,
            )
            db.add(demo_farmer)
            db.flush()

            for item in VERIFIED_SCHEMES:
                db.add(Scheme(**item))
            db.add(
                Scheme(
                    category="Demo / Illustrative",
                    operational_status="unconfirmed",
                    state="Karnataka",
                    **SYNTHETIC_SCHEMES[0],
                )
            )
            db.flush()

            kcc = db.query(Scheme).filter_by(scheme_code="KCC").one()
            kb = db.query(Scheme).filter_by(scheme_code="KA-KRISHI-BHAGYA").one()

            db.add_all(
                [
                    EligibilityAssessment(
                        farmer_id=farmer_rec.id,
                        scheme_id=kcc.id,
                        rule_version="1.0.0",
                        is_eligible=True,
                        match_score=1.0,
                        assessment_status="likely_eligible",
                        explanation="Likely eligible",
                    ),
                    EligibilityAssessment(
                        farmer_id=demo_farmer.id,
                        scheme_id=kb.id,
                        rule_version="1.0.0",
                        is_eligible=False,
                        match_score=0.75,
                        assessment_status="manual_verification",
                        explanation="Manual verification",
                    ),
                    Application(
                        application_number="KS-TRK-DEPT-1",
                        farmer_id=farmer_rec.id,
                        scheme_id=kcc.id,
                        status="submitted",
                        farmer_notes="Private farmer note should not leak",
                        status_source="self_reported",
                    ),
                    FarmerDocument(
                        farmer_id=farmer_rec.id,
                        document_type="aadhaar_card",
                        document_status="available",
                        notes="Private doc note",
                    ),
                    FarmerDocument(
                        farmer_id=farmer_rec.id,
                        document_type="fruits_id",
                        document_status="missing",
                    ),
                ]
            )
            db.commit()

    def test_department_page_rendering_and_rbac(self) -> None:
        req = Request(
            {
                "type": "http",
                "method": "GET",
                "path": "/department/dashboard",
                "headers": [],
                "query_string": b"",
            }
        )
        officer_resp = department_dashboard_page(req, _user=self.officer)
        self.assertEqual(officer_resp.status_code, 200)
        body = officer_resp.body.decode("utf-8")
        self.assertIn("Department Oversight Dashboard", body)
        self.assertIn("dept-scheme-table", body)

        admin_resp = department_dashboard_page(req, _user=self.admin)
        self.assertEqual(admin_resp.status_code, 200)

        with self.assertRaises(HTTPException) as farmer_denied:
            require_roles("department_officer", "admin")(self.farmer_user)
        self.assertEqual(farmer_denied.exception.status_code, 403)

        self.assertTrue((STATIC_DIR / "js/department_dashboard.js").is_file())

    def test_aggregate_endpoints_and_no_pii_exposure(self) -> None:
        paths = set(app.openapi()["paths"].keys())
        for expected in [
            "/api/admin/reports/summary",
            "/api/admin/reports/schemes",
            "/api/admin/reports/districts",
            "/api/admin/reports/eligibility",
            "/api/admin/reports/documents",
            "/api/admin/reports/categories",
            "/api/admin/reports/applications",
        ]:
            self.assertIn(expected, paths)

        with self.SessionFactory() as db:
            summary = aggregate_summary_endpoint(
                start_date=None, end_date=None, district=None, _user=self.officer, db=db
            )
            self.assertEqual(summary["total_farmers"], 2)
            self.assertEqual(summary["synthetic_farmers"], 1)
            self.assertEqual(summary["registered_farmers"], 1)
            self.assertEqual(summary["total_schemes"], 4)
            self.assertEqual(summary["synthetic_schemes"], 1)
            self.assertEqual(summary["official_schemes"], 3)
            self.assertEqual(summary["total_eligibility_assessments"], 2)
            self.assertEqual(summary["likely_eligible_farmers"], 1)
            self.assertEqual(summary["manual_verification_farmers"], 1)
            self.assertEqual(summary["total_applications"], 1)
            self.assertEqual(summary["applications_by_status"], {"submitted": 1})
            self.assertEqual(summary["document_readiness_overview"], {"available": 1, "missing": 1})

            schemes = scheme_monitoring_endpoint(
                start_date=None, end_date=None, district=None, _user=self.admin, db=db
            )
            self.assertEqual(len(schemes), 4)
            demo_scheme = next(s for s in schemes if s["is_synthetic"])
            self.assertEqual(demo_scheme["data_label"], "Demonstration Data")
            kcc_scheme = next(s for s in schemes if s["scheme_code"] == "KCC")
            self.assertEqual(kcc_scheme["eligibility_assessments_count"], 1)
            self.assertEqual(kcc_scheme["applications_count"], 1)

            districts = district_stats_endpoint(district=None, _user=self.officer, db=db)
            self.assertEqual({d["district"] for d in districts}, {"Mandya", "Belagavi"})

            elig = eligibility_stats_endpoint(
                start_date=None, end_date=None, district=None, _user=self.officer, db=db
            )
            self.assertEqual(elig, {"likely_eligible": 1, "manual_verification": 1})

            docs = document_stats_endpoint(
                start_date=None, end_date=None, district=None, _user=self.officer, db=db
            )
            self.assertEqual(docs, {"available": 1, "missing": 1})

            cats = scheme_category_stats_endpoint(_user=self.officer, db=db)
            self.assertEqual(sum(c["scheme_count"] for c in cats), 4)

            apps = application_status_stats_endpoint(
                start_date=None, end_date=None, district=None, _user=self.officer, db=db
            )
            self.assertEqual(apps["status_source"], "self_reported")
            self.assertFalse(apps["is_government_verified"])
            self.assertEqual(apps["counts_by_status"], {"submitted": 1})

            serialized_all = json.dumps(
                {
                    "summary": summary,
                    "schemes": schemes,
                    "districts": districts,
                    "elig": elig,
                    "docs": docs,
                    "cats": cats,
                    "apps": apps,
                },
                default=str,
            )
            for secret in [
                "Private Farmer Name",
                "+91-9999988888",
                "FRUITS-SECRET-999",
                "Private farmer note should not leak",
                "Private doc note",
            ]:
                self.assertNotIn(secret, serialized_all)


if __name__ == "__main__":
    unittest.main()
