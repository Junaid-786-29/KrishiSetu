from datetime import date
from pathlib import Path
import re
import unittest

from fastapi import HTTPException, Response
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.requests import Request

from app.database import Base
from app.dependencies.auth import get_current_user, get_optional_current_user
from app.main import verify_csrf_request
from app.models import Scheme
from app.routers.admin import (
    aggregate_summary_endpoint,
    district_stats_endpoint,
    eligibility_stats_endpoint,
    scheme_monitoring_endpoint,
)
from app.routers.applications import (
    ApplicationCreateRequest,
    ApplicationStatusUpdateRequest,
    create_application_endpoint,
    update_application_status_endpoint,
)
from app.routers.auth import (
    FarmerRegisterRequest,
    LoginRequest,
    login_endpoint,
    logout_endpoint,
    register_endpoint,
)
from app.routers.documents import (
    DocumentBatchUpdateRequest,
    DocumentItemInput,
    get_action_plan_endpoint,
    get_document_readiness_endpoint,
    update_farmer_documents_endpoint,
)
from app.routers.eligibility import EligibilityAssessRequest, assess_eligibility_endpoint
from app.routers.farmers import FarmerUpdateRequest, update_farmer_endpoint
from app.routers.schemes import discover_schemes_endpoint
from app.services.auth_service import create_staff_or_admin_user
from app.services.security import (
    CSRF_COOKIE_NAME,
    CSRF_HEADER_NAME,
    SESSION_COOKIE_NAME,
    create_access_token,
    login_rate_limiter,
    register_rate_limiter,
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


def _make_http_request(
    method: str = "GET",
    path: str = "/api/farmers",
    headers: list[tuple[bytes, bytes]] | None = None,
) -> Request:
    return Request(
        {
            "type": "http",
            "method": method,
            "path": path,
            "headers": headers or [],
            "query_string": b"",
        }
    )


class TestSecurityAndIntegration(unittest.TestCase):
    def setUp(self) -> None:
        login_rate_limiter.clear_all()
        register_rate_limiter.clear_all()
        self.SessionFactory = _create_in_memory_session_factory()
        with self.SessionFactory() as db:
            for item in VERIFIED_SCHEMES:
                db.add(Scheme(**item))
            self.officer = create_staff_or_admin_user(
                db, "sec_officer", "StrongPass123", "Security Officer", "department_officer"
            )
            db.commit()
            self.kcc_id = db.query(Scheme).filter_by(scheme_code="KCC").one().id

    def tearDown(self) -> None:
        login_rate_limiter.clear_all()
        register_rate_limiter.clear_all()

    def test_csrf_protection_rules(self) -> None:
        cookie_only = _make_http_request(
            method="POST",
            path="/api/applications",
            headers=[
                (b"cookie", f"{SESSION_COOKIE_NAME}=tok; {CSRF_COOKIE_NAME}=abc123".encode("latin-1"))
            ],
        )
        self.assertFalse(verify_csrf_request(cookie_only))

        cookie_with_header = _make_http_request(
            method="POST",
            path="/api/applications",
            headers=[
                (b"cookie", f"{SESSION_COOKIE_NAME}=tok; {CSRF_COOKIE_NAME}=abc123".encode("latin-1")),
                (CSRF_HEADER_NAME.lower().encode("latin-1"), b"abc123"),
            ],
        )
        self.assertTrue(verify_csrf_request(cookie_with_header))

        bearer_req = _make_http_request(
            method="POST",
            path="/api/applications",
            headers=[(b"authorization", b"Bearer some_token")],
        )
        self.assertTrue(verify_csrf_request(bearer_req))

    def test_login_and_registration_rate_limiting(self) -> None:
        with self.SessionFactory() as db:
            register_endpoint(
                FarmerRegisterRequest(
                    username="rate_farmer",
                    password="StrongPass123",
                    full_name="Rate Farmer",
                    district="Mandya",
                ),
                response=Response(),
                request=_make_http_request("POST", "/api/auth/register"),
                db=db,
            )

            for _ in range(5):
                with self.assertRaises(HTTPException) as bad_ctx:
                    login_endpoint(
                        LoginRequest(username="rate_farmer", password="WrongPassword"),
                        response=Response(),
                        request=_make_http_request("POST", "/api/auth/login"),
                        db=db,
                    )
                self.assertEqual(bad_ctx.exception.status_code, 401)

            with self.assertRaises(HTTPException) as rate_ctx:
                login_endpoint(
                    LoginRequest(username="rate_farmer", password="StrongPass123"),
                    response=Response(),
                    request=_make_http_request("POST", "/api/auth/login"),
                    db=db,
                )
            self.assertEqual(rate_ctx.exception.status_code, 429)

            for idx in range(4):
                register_endpoint(
                    FarmerRegisterRequest(
                        username=f"reg_burst_{idx}",
                        password="StrongPass123",
                        full_name="Burst Farmer",
                        district="Mandya",
                    ),
                    response=Response(),
                    request=_make_http_request("POST", "/api/auth/register"),
                    db=db,
                )
            with self.assertRaises(HTTPException) as reg_rate_ctx:
                register_endpoint(
                    FarmerRegisterRequest(
                        username="reg_burst_blocked",
                        password="StrongPass123",
                        full_name="Blocked",
                        district="Mandya",
                    ),
                    response=Response(),
                    request=_make_http_request("POST", "/api/auth/register"),
                    db=db,
                )
            self.assertEqual(reg_rate_ctx.exception.status_code, 429)

    def test_logout_revokes_token_and_expired_token_rejected(self) -> None:
        with self.SessionFactory() as db:
            reg = register_endpoint(
                FarmerRegisterRequest(
                    username="revoke_farmer",
                    password="StrongPass123",
                    full_name="Revoke Farmer",
                    district="Hassan",
                ),
                response=Response(),
                request=_make_http_request("POST", "/api/auth/register"),
                db=db,
            )
            token = reg.access_token
            req = _make_http_request(
                "GET",
                "/api/auth/me",
                headers=[(b"authorization", f"Bearer {token}".encode("latin-1"))],
            )
            self.assertIsNotNone(get_optional_current_user(req, db=db))

            logout_endpoint(response=Response(), request=req, db=db)
            self.assertIsNone(get_optional_current_user(req, db=db))

            expired = create_access_token(
                user_id=reg.user.id, role="farmer", farmer_id=reg.user.farmer_id, ttl_seconds=-5
            )
            exp_req = _make_http_request(
                "GET",
                "/api/auth/me",
                headers=[(b"authorization", f"Bearer {expired}".encode("latin-1"))],
            )
            self.assertIsNone(get_optional_current_user(exp_req, db=db))

    def test_complete_farmer_journey_and_dashboard_filters(self) -> None:
        with self.SessionFactory() as db:
            reg = register_endpoint(
                FarmerRegisterRequest(
                    username="journey_farmer",
                    password="StrongPass123",
                    full_name="Journey Farmer",
                    district="Mandya",
                ),
                response=Response(),
                request=_make_http_request("POST", "/api/auth/register"),
                db=db,
            )
            user = get_current_user(
                get_optional_current_user(
                    _make_http_request(
                        headers=[(b"authorization", f"Bearer {reg.access_token}".encode("latin-1"))]
                    ),
                    db=db,
                )
            )

            update_farmer_endpoint(
                farmer_id=user.farmer_id,
                payload=FarmerUpdateRequest(
                    landholding_acres=2.5,
                    irrigation_type="Rainfed",
                    primary_crop="Ragi",
                    cultivation_role="owner_cultivator",
                ),
                current_user=user,
                db=db,
            )
            discovered = discover_schemes_endpoint(
                farmer_id=user.farmer_id,
                category=None,
                include_unconfirmed=True,
                include_synthetic=False,
                current_user=user,
                db=db,
            )
            self.assertGreaterEqual(len(discovered.schemes), 2)

            assessed = assess_eligibility_endpoint(
                EligibilityAssessRequest(farmer_id=user.farmer_id, scheme_id=self.kcc_id),
                current_user=user,
                db=db,
            )
            self.assertEqual(assessed.assessment_status, "manual_verification")

            update_farmer_documents_endpoint(
                farmer_id=user.farmer_id,
                payload=DocumentBatchUpdateRequest(
                    documents=[
                        DocumentItemInput(document_type="aadhaar_card", document_status="available"),
                        DocumentItemInput(document_type="land_records_rtc", document_status="available"),
                    ]
                ),
                current_user=user,
                db=db,
            )
            readiness = get_document_readiness_endpoint(
                farmer_id=user.farmer_id, scheme_id=self.kcc_id, current_user=user, db=db
            )
            self.assertGreater(readiness.readiness_percentage, 0.0)
            self.assertFalse(readiness.is_government_verified)

            plan = get_action_plan_endpoint(
                farmer_id=user.farmer_id, scheme_id=self.kcc_id, current_user=user, db=db
            )
            self.assertFalse(plan.application_submitted)

            app_rec = create_application_endpoint(
                ApplicationCreateRequest(farmer_id=user.farmer_id, scheme_id=self.kcc_id),
                current_user=user,
                db=db,
            )
            updated_app = update_application_status_endpoint(
                application_id=app_rec.id,
                payload=ApplicationStatusUpdateRequest(status="submitted", note="Applied online"),
                current_user=user,
                db=db,
            )
            self.assertEqual(updated_app.status, "submitted")
            self.assertEqual(updated_app.status_source, "self_reported")

            # Department dashboard district & date filters
            mandya_summary = aggregate_summary_endpoint(
                start_date=date(2020, 1, 1),
                end_date=date(2030, 12, 31),
                district="Mandya",
                _user=self.officer,
                db=db,
            )
            self.assertEqual(mandya_summary["total_farmers"], 1)
            self.assertEqual(mandya_summary["total_applications"], 1)

            empty_district = aggregate_summary_endpoint(
                start_date=None,
                end_date=None,
                district="NonExistentDistrict",
                _user=self.officer,
                db=db,
            )
            self.assertEqual(empty_district["total_farmers"], 0)
            self.assertEqual(empty_district["total_applications"], 0)

            self.assertEqual(
                len(district_stats_endpoint(district="Mandya", _user=self.officer, db=db)),
                1,
            )
            self.assertEqual(
                eligibility_stats_endpoint(
                    start_date=None, end_date=None, district="Mandya", _user=self.officer, db=db
                ),
                {"manual_verification": 1},
            )
            self.assertEqual(
                len(
                    scheme_monitoring_endpoint(
                        start_date=None, end_date=None, district="Mandya", _user=self.officer, db=db
                    )
                ),
                3,
            )

            with self.assertRaises(HTTPException) as bad_dates:
                aggregate_summary_endpoint(
                    start_date=date(2026, 12, 31),
                    end_date=date(2026, 1, 1),
                    district=None,
                    _user=self.officer,
                    db=db,
                )
            self.assertEqual(bad_dates.exception.status_code, 400)

    def test_english_and_kannada_translation_coverage(self) -> None:
        app_dir = Path(__file__).resolve().parent.parent / "app"
        templates_dir = app_dir / "templates"
        js_dir = app_dir / "static" / "js"

        used_keys: set[str] = set()
        for html_file in templates_dir.rglob("*.html"):
            content = html_file.read_text(encoding="utf-8")
            used_keys.update(re.findall(r'data-i18n(?:|-placeholder|-aria)="([^"]+)"', content))

        for js_file in js_dir.glob("*.js"):
            if js_file.name == "i18n.js":
                continue
            content = js_file.read_text(encoding="utf-8")
            used_keys.update(re.findall(r'\bt\(\s*"([^"]+)"', content))
            used_keys.update(re.findall(r'setAttribute\(\s*"data-i18n"\s*,\s*"([^"]+)"', content))
            used_keys.update(re.findall(r'data-i18n="([^"]+)"', content))

        i18n_text = (js_dir / "i18n.js").read_text(encoding="utf-8")
        en_block = i18n_text.split("  kn: {")[0]
        kn_block = i18n_text.split("  kn: {")[1].split("export function")[0]

        en_keys = set(re.findall(r'^\s{4}([a-z0-9_]+):', en_block, flags=re.MULTILINE))
        kn_keys = set(re.findall(r'^\s{4}([a-z0-9_]+):', kn_block, flags=re.MULTILINE))

        self.assertEqual(en_keys, kn_keys, "EN and KN translation key sets must match exactly")
        for key in used_keys:
            self.assertIn(key, en_keys, f"Missing English translation for {key}")
            self.assertIn(key, kn_keys, f"Missing Kannada translation for {key}")


if __name__ == "__main__":
    unittest.main()
