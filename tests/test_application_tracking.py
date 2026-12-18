from datetime import date
import unittest

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.requests import Request

from app.database import Base
from app.main import STATIC_DIR, app
from app.models import Farmer, Scheme, User
from app.routers.applications import (
    ApplicationCreateRequest,
    ApplicationStatusUpdateRequest,
    ApplicationUpdateRequest,
    create_application_endpoint,
    get_application_endpoint,
    list_farmer_applications_endpoint,
    update_application_endpoint,
    update_application_status_endpoint,
)
from app.routers.pages import applications_page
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


class TestApplicationTracking(unittest.TestCase):
    def setUp(self) -> None:
        self.SessionFactory = _create_in_memory_session_factory()
        self.admin_user = User(
            id=1, username="admin", full_name="Admin", password_hash="x", role="admin"
        )
        with self.SessionFactory() as db:
            farmer = Farmer(
                farmer_code="KA-APP-001",
                full_name="Application Test Farmer",
                state="Karnataka",
                district="Mandya",
                landholding_acres=3.0,
                irrigation_type="Rainfed",
                primary_crop="Ragi",
                is_synthetic=False,
            )
            db.add(farmer)
            for item in VERIFIED_SCHEMES:
                db.add(Scheme(**item))
            db.commit()
            self.farmer_id = farmer.id
            self.kcc_id = db.query(Scheme).filter_by(scheme_code="KCC").one().id
            self.kb_id = db.query(Scheme).filter_by(scheme_code="KA-KRISHI-BHAGYA").one().id

    def test_openapi_application_routes_registered(self) -> None:
        paths = set(app.openapi()["paths"].keys())
        self.assertIn("/api/applications", paths)
        self.assertIn("/api/farmers/{farmer_id}/applications", paths)
        self.assertIn("/api/applications/{application_id}", paths)
        self.assertIn("/api/applications/{application_id}/status", paths)

    def test_create_list_retrieve_update_and_history_lifecycle(self) -> None:
        with self.SessionFactory() as db:
            created = create_application_endpoint(
                ApplicationCreateRequest(
                    farmer_id=self.farmer_id,
                    scheme_id=self.kcc_id,
                    status="preparing",
                    reference_number="JAN-REF-101",
                    application_date=date(2026, 12, 15),
                    farmer_notes="Gathering land records",
                ),
                current_user=self.admin_user,
                db=db,
            )
            self.assertEqual(created.status, "preparing")
            self.assertEqual(created.status_source, "self_reported")
            self.assertFalse(created.is_government_verified)
            self.assertEqual(created.scheme_code, "KCC")
            self.assertEqual(len(created.history), 1)
            self.assertIsNone(created.history[0].previous_status)
            self.assertEqual(created.history[0].new_status, "preparing")
            self.assertEqual(created.history[0].status_source, "self_reported")

            # Duplicate tracking record for same farmer + scheme is blocked.
            with self.assertRaises(HTTPException) as dup_ctx:
                create_application_endpoint(
                    ApplicationCreateRequest(farmer_id=self.farmer_id, scheme_id=self.kcc_id),
                    current_user=self.admin_user,
                    db=db,
                )
            self.assertEqual(dup_ctx.exception.status_code, 409)

            listed = list_farmer_applications_endpoint(
                farmer_id=self.farmer_id, current_user=self.admin_user, db=db
            )
            self.assertEqual(len(listed), 1)
            self.assertEqual(listed[0].id, created.id)

            updated_info = update_application_endpoint(
                application_id=created.id,
                payload=ApplicationUpdateRequest(
                    reference_number="JAN-REF-101-REV",
                    farmer_notes="Updated branch details",
                ),
                current_user=self.admin_user,
                db=db,
            )
            self.assertEqual(updated_info.reference_number, "JAN-REF-101-REV")
            self.assertEqual(updated_info.farmer_notes, "Updated branch details")
            self.assertEqual(updated_info.status_source, "self_reported")
            self.assertEqual(len(updated_info.history), 1)

            after_submit = update_application_status_endpoint(
                application_id=created.id,
                payload=ApplicationStatusUpdateRequest(
                    status="submitted",
                    note="Submitted online at JanSamarth",
                ),
                current_user=self.admin_user,
                db=db,
            )
            self.assertEqual(after_submit.status, "submitted")
            self.assertEqual(after_submit.status_source, "self_reported")
            self.assertEqual(len(after_submit.history), 2)
            self.assertEqual(after_submit.history[1].previous_status, "preparing")
            self.assertEqual(after_submit.history[1].new_status, "submitted")
            self.assertEqual(after_submit.history[1].status_source, "self_reported")

            after_review = update_application_status_endpoint(
                application_id=created.id,
                payload=ApplicationStatusUpdateRequest(
                    status="under_review",
                    note="Bank branch inspection scheduled",
                ),
                current_user=self.admin_user,
                db=db,
            )
            fetched = get_application_endpoint(
                application_id=created.id, current_user=self.admin_user, db=db
            )
            self.assertEqual(fetched.status, "under_review")
            self.assertEqual(
                [h.new_status for h in fetched.history],
                ["preparing", "submitted", "under_review"],
            )
            self.assertEqual(len(after_review.history), 3)

    def test_invalid_status_and_invalid_ids(self) -> None:
        with self.assertRaises(ValidationError):
            ApplicationCreateRequest(
                farmer_id=1,
                scheme_id=1,
                status="not_a_valid_status",
            )
        with self.assertRaises(ValidationError):
            ApplicationStatusUpdateRequest(status="auto_approved")

        with self.SessionFactory() as db:
            with self.assertRaises(HTTPException) as bad_farmer:
                create_application_endpoint(
                    ApplicationCreateRequest(farmer_id=99999, scheme_id=self.kb_id),
                    current_user=self.admin_user,
                    db=db,
                )
            self.assertEqual(bad_farmer.exception.status_code, 404)

            with self.assertRaises(HTTPException) as bad_scheme:
                create_application_endpoint(
                    ApplicationCreateRequest(farmer_id=self.farmer_id, scheme_id=99999),
                    current_user=self.admin_user,
                    db=db,
                )
            self.assertEqual(bad_scheme.exception.status_code, 404)

            with self.assertRaises(HTTPException) as bad_app:
                get_application_endpoint(
                    application_id=99999, current_user=self.admin_user, db=db
                )
            self.assertEqual(bad_app.exception.status_code, 404)

    def test_frontend_applications_page_renders(self) -> None:
        response = applications_page(
            Request(
                {
                    "type": "http",
                    "method": "GET",
                    "path": "/applications",
                    "headers": [],
                    "query_string": b"",
                }
            )
        )
        self.assertEqual(response.status_code, 200)
        body = response.body.decode("utf-8")
        self.assertIn("My Applications", body)
        self.assertIn("KrishiSetu is not connected to government application systems", body)
        self.assertIn("app-create-form", body)
        self.assertTrue((STATIC_DIR / "js/applications.js").is_file())


if __name__ == "__main__":
    unittest.main()
