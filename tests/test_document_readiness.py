import unittest

from fastapi import HTTPException
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.requests import Request

from app.database import Base
from app.main import STATIC_DIR, app
from app.models import Farmer, Scheme, User
from app.routers.documents import (
    DocumentBatchUpdateRequest,
    DocumentItemInput,
    get_action_plan_endpoint,
    get_document_readiness_endpoint,
    get_farmer_documents_endpoint,
    update_farmer_documents_endpoint,
)
from app.routers.pages import action_plan_page, document_readiness_page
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


class TestDocumentReadinessAndActionPlan(unittest.TestCase):
    def setUp(self) -> None:
        self.SessionFactory = _create_in_memory_session_factory()
        self.admin_user = User(
            id=1, username="admin", full_name="Admin", password_hash="x", role="admin"
        )
        with self.SessionFactory() as db:
            self.farmer = Farmer(
                farmer_code="KA-DOC-001",
                full_name="Document Test Farmer",
                state="Karnataka",
                district="Mandya",
                landholding_acres=2.5,
                irrigation_type="Rainfed",
                primary_crop="Ragi",
                is_synthetic=False,
            )
            db.add(self.farmer)
            for item in VERIFIED_SCHEMES:
                db.add(Scheme(**item))
            db.add(
                Scheme(
                    category="Demo / Illustrative",
                    operational_status="unconfirmed",
                    state="Karnataka",
                    required_documents=["Sample Demo Form"],
                    **SYNTHETIC_SCHEMES[0],
                )
            )
            db.commit()
            self.farmer_id = self.farmer.id
            self.kcc_id = db.query(Scheme).filter_by(scheme_code="KCC").one().id
            self.kb_id = db.query(Scheme).filter_by(scheme_code="KA-KRISHI-BHAGYA").one().id
            self.demo_id = db.query(Scheme).filter_by(scheme_code="DEMO-IRR-001").one().id

    def test_openapi_document_and_action_plan_routes(self) -> None:
        paths = set(app.openapi()["paths"].keys())
        self.assertIn("/api/farmers/{farmer_id}/documents", paths)
        self.assertIn("/api/farmers/{farmer_id}/documents/readiness/{scheme_id}", paths)
        self.assertIn("/api/farmers/{farmer_id}/action-plan/{scheme_id}", paths)

    def test_document_upsert_readiness_and_scheme_specificity(self) -> None:
        with self.SessionFactory() as db:
            initial = get_document_readiness_endpoint(
                farmer_id=self.farmer_id, scheme_id=self.kcc_id, current_user=self.admin_user, db=db
            )
            self.assertEqual(initial.readiness_percentage, 0.0)
            self.assertEqual(len(initial.unknown_documents), 6)
            self.assertFalse(initial.is_government_verified)

            update_farmer_documents_endpoint(
                farmer_id=self.farmer_id,
                payload=DocumentBatchUpdateRequest(
                    documents=[
                        DocumentItemInput(
                            document_type="aadhaar_card",
                            document_status="available",
                        ),
                        DocumentItemInput(
                            document_type="land_records_rtc",
                            document_status="available",
                        ),
                        DocumentItemInput(
                            document_type="passport_photo",
                            document_status="missing",
                        ),
                        DocumentItemInput(
                            document_type="hypothecation_agreement",
                            document_status="not_applicable",
                            scheme_id=self.kcc_id,
                        ),
                        # Not required for KCC; must NOT affect KCC readiness denominator.
                        DocumentItemInput(
                            document_type="business_registration",
                            document_status="available",
                        ),
                    ]
                ),
                current_user=self.admin_user,
                db=db,
            )

            listed = get_farmer_documents_endpoint(
                farmer_id=self.farmer_id, current_user=self.admin_user, db=db
            )
            self.assertEqual(len(listed.documents), 5)

            kcc_readiness = get_document_readiness_endpoint(
                farmer_id=self.farmer_id, scheme_id=self.kcc_id, current_user=self.admin_user, db=db
            )
            # 6 KCC requirements - 1 not_applicable = 5 applicable; 2 available => 40.0%
            self.assertEqual(kcc_readiness.readiness_percentage, 40.0)
            self.assertEqual(len(kcc_readiness.available_documents), 2)
            self.assertEqual(len(kcc_readiness.missing_documents), 1)
            self.assertEqual(len(kcc_readiness.unknown_documents), 2)
            self.assertEqual(len(kcc_readiness.not_applicable_documents), 1)

            demo_readiness = get_document_readiness_endpoint(
                farmer_id=self.farmer_id, scheme_id=self.demo_id, current_user=self.admin_user, db=db
            )
            self.assertFalse(demo_readiness.has_verified_requirements)
            self.assertIsNotNone(demo_readiness.unverified_warning)

    def test_aadhaar_number_in_notes_rejected(self) -> None:
        with self.SessionFactory() as db:
            with self.assertRaises(HTTPException) as ctx:
                update_farmer_documents_endpoint(
                    farmer_id=self.farmer_id,
                    payload=DocumentBatchUpdateRequest(
                        documents=[
                            DocumentItemInput(
                                document_type="aadhaar_card",
                                document_status="available",
                                notes="My number is 1234 5678 9012",
                            )
                        ]
                    ),
                    db=db,
                    current_user=self.admin_user,
                )
            self.assertEqual(ctx.exception.status_code, 400)

    def test_action_plan_generation_and_invalid_ids(self) -> None:
        with self.SessionFactory() as db:
            plan = get_action_plan_endpoint(
                farmer_id=self.farmer_id, scheme_id=self.kb_id, current_user=self.admin_user, db=db
            )
            self.assertFalse(plan.application_submitted)
            self.assertEqual(len(plan.steps), 6)
            self.assertEqual(plan.steps[0].completion_status, "pending")
            self.assertIsNotNone(plan.steps[4].official_reference_url)

            with self.assertRaises(HTTPException) as bad_farmer:
                get_document_readiness_endpoint(
                    farmer_id=99999, scheme_id=self.kcc_id, current_user=self.admin_user, db=db
                )
            self.assertEqual(bad_farmer.exception.status_code, 404)

            with self.assertRaises(HTTPException) as bad_scheme:
                get_action_plan_endpoint(
                    farmer_id=self.farmer_id, scheme_id=99999, current_user=self.admin_user, db=db
                )
            self.assertEqual(bad_scheme.exception.status_code, 404)

    def test_frontend_readiness_and_action_plan_pages(self) -> None:
        r1 = document_readiness_page(
            Request({"type": "http", "method": "GET", "path": "/schemes/1/readiness", "headers": [], "query_string": b""}),
            scheme_id=1,
        )
        r2 = action_plan_page(
            Request({"type": "http", "method": "GET", "path": "/schemes/1/action-plan", "headers": [], "query_string": b""}),
            scheme_id=1,
        )
        self.assertEqual(r1.status_code, 200)
        self.assertIn("readiness-form", r1.body.decode("utf-8"))
        self.assertEqual(r2.status_code, 200)
        self.assertIn("plan-steps", r2.body.decode("utf-8"))
        self.assertTrue((STATIC_DIR / "js/document_readiness.js").is_file())
        self.assertTrue((STATIC_DIR / "js/action_plan.js").is_file())


if __name__ == "__main__":
    unittest.main()
