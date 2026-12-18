import unittest

from fastapi import HTTPException, Response
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.requests import Request

from app.database import Base
from app.dependencies.auth import get_current_user, get_optional_current_user, require_roles
from app.main import STATIC_DIR, app
from app.models import Scheme
from app.routers.admin import (
    AdminCreateUserRequest,
    AdminUpdateUserRoleRequest,
    aggregate_summary_endpoint,
    create_user_endpoint,
    list_users_endpoint,
    update_user_role_endpoint,
)
from app.routers.applications import (
    ApplicationCreateRequest,
    create_application_endpoint,
    list_farmer_applications_endpoint,
)
from app.routers.auth import (
    FarmerRegisterRequest,
    LoginRequest,
    get_me_endpoint,
    login_endpoint,
    logout_endpoint,
    register_endpoint,
)
from app.routers.documents import get_action_plan_endpoint, get_document_readiness_endpoint
from app.routers.eligibility import list_farmer_assessments
from app.routers.farmers import FarmerUpdateRequest, get_farmer_endpoint, list_farmers_endpoint, update_farmer_endpoint
from app.routers.pages import login_page, register_page
from app.routers.schemes import discover_schemes_endpoint, list_schemes_endpoint
from app.services.auth_service import create_staff_or_admin_user
from app.services.security import (
    SESSION_COOKIE_NAME,
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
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


def _make_auth_request(token: str | None = None) -> Request:
    headers = []
    if token:
        headers.append((b"authorization", f"Bearer {token}".encode("latin-1")))
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/api/auth/me",
            "headers": headers,
            "query_string": b"",
        }
    )


class TestAuthAndRBAC(unittest.TestCase):
    def setUp(self) -> None:
        self.SessionFactory = _create_in_memory_session_factory()
        with self.SessionFactory() as db:
            for item in VERIFIED_SCHEMES:
                db.add(Scheme(**item))
            self.admin = create_staff_or_admin_user(
                db, "admin_user", "StrongPass123", "System Admin", "admin"
            )
            self.officer = create_staff_or_admin_user(
                db, "dept_officer", "StrongPass123", "Agri Officer", "department_officer"
            )
            db.commit()
            self.kcc_id = db.query(Scheme).filter_by(scheme_code="KCC").one().id

    def test_password_hashing_and_token_verification(self) -> None:
        hashed = hash_password("SecretPass99!")
        self.assertNotIn("SecretPass99!", hashed)
        self.assertTrue(hashed.startswith("scrypt$"))
        self.assertTrue(verify_password("SecretPass99!", hashed))
        self.assertFalse(verify_password("WrongPass", hashed))

        token = create_access_token(user_id=42, role="farmer", farmer_id=7)
        decoded = decode_access_token(token)
        self.assertIsNotNone(decoded)
        self.assertEqual(decoded["sub"], 42)
        self.assertEqual(decoded["role"], "farmer")
        self.assertEqual(decoded["farmer_id"], 7)

        expired = create_access_token(user_id=42, role="farmer", farmer_id=7, ttl_seconds=-10)
        self.assertIsNone(decode_access_token(expired))

    def test_registration_login_duplicate_and_invalid_credentials(self) -> None:
        with self.SessionFactory() as db:
            reg_resp = Response()
            created = register_endpoint(
                FarmerRegisterRequest(
                    username="farmer_one",
                    password="FarmerPass123",
                    full_name="Farmer One",
                    district="Mandya",
                ),
                response=reg_resp,
                request=_make_auth_request(),
                db=db,
            )
            self.assertEqual(created.user.role, "farmer")
            self.assertIsNotNone(created.user.farmer_id)
            self.assertIn(SESSION_COOKIE_NAME, reg_resp.headers.get("set-cookie", ""))
            self.assertFalse(hasattr(created.user, "password_hash"))

            with self.assertRaises(HTTPException) as dup_ctx:
                register_endpoint(
                    FarmerRegisterRequest(
                        username="farmer_one",
                        password="FarmerPass123",
                        full_name="Duplicate",
                        district="Mandya",
                    ),
                    response=Response(),
                    request=_make_auth_request(),
                    db=db,
                )
            self.assertEqual(dup_ctx.exception.status_code, 409)

            login_resp = Response()
            logged_in = login_endpoint(
                LoginRequest(username="farmer_one", password="FarmerPass123"),
                response=login_resp,
                request=_make_auth_request(),
                db=db,
            )
            self.assertEqual(logged_in.user.username, "farmer_one")

            with self.assertRaises(HTTPException) as bad_pw:
                login_endpoint(
                    LoginRequest(username="farmer_one", password="WrongPassword"),
                    response=Response(),
                    request=_make_auth_request(),
                    db=db,
                )
            self.assertEqual(bad_pw.exception.status_code, 401)

            logout_resp = Response()
            out = logout_endpoint(response=logout_resp, request=_make_auth_request(), db=db)
            self.assertTrue(out["logged_out"])

            opt_user = get_optional_current_user(_make_auth_request(logged_in.access_token), db=db)
            resolved = get_current_user(opt_user)
            me = get_me_endpoint(resolved)
            self.assertEqual(me.username, "farmer_one")

            with self.assertRaises(HTTPException) as unauth:
                get_current_user(get_optional_current_user(_make_auth_request(None), db=db))
            self.assertEqual(unauth.exception.status_code, 401)

    def test_farmer_own_access_and_cross_farmer_isolation(self) -> None:
        with self.SessionFactory() as db:
            f1 = register_endpoint(
                FarmerRegisterRequest(
                    username="f_alpha",
                    password="FarmerPass123",
                    full_name="Alpha Farmer",
                    district="Mandya",
                ),
                response=Response(),
                request=_make_auth_request(),
                db=db,
            )
            f2 = register_endpoint(
                FarmerRegisterRequest(
                    username="f_beta",
                    password="FarmerPass123",
                    full_name="Beta Farmer",
                    district="Hassan",
                ),
                response=Response(),
                request=_make_auth_request(),
                db=db,
            )
            user1 = get_current_user(get_optional_current_user(_make_auth_request(f1.access_token), db=db))
            user2 = get_current_user(get_optional_current_user(_make_auth_request(f2.access_token), db=db))

            # Own profile, readiness, action plan, discovery, assessments, applications work
            own_profile = get_farmer_endpoint(farmer_id=user1.farmer_id, current_user=user1, db=db)
            self.assertEqual(own_profile.id, user1.farmer_id)
            update_farmer_endpoint(
                farmer_id=user1.farmer_id,
                payload=FarmerUpdateRequest(primary_crop="Ragi"),
                current_user=user1,
                db=db,
            )
            get_document_readiness_endpoint(
                farmer_id=user1.farmer_id, scheme_id=self.kcc_id, current_user=user1, db=db
            )
            get_action_plan_endpoint(
                farmer_id=user1.farmer_id, scheme_id=self.kcc_id, current_user=user1, db=db
            )
            discover_schemes_endpoint(
                farmer_id=user1.farmer_id,
                category=None,
                include_unconfirmed=True,
                include_synthetic=False,
                current_user=user1,
                db=db,
            )
            list_farmer_assessments(farmer_id=user1.farmer_id, current_user=user1, db=db)
            create_application_endpoint(
                ApplicationCreateRequest(farmer_id=user1.farmer_id, scheme_id=self.kcc_id),
                current_user=user1,
                db=db,
            )
            self.assertEqual(
                len(list_farmer_applications_endpoint(farmer_id=user1.farmer_id, current_user=user1, db=db)),
                1,
            )

            # Cross-farmer access is blocked with 403
            with self.assertRaises(HTTPException) as ctx1:
                get_farmer_endpoint(farmer_id=user2.farmer_id, current_user=user1, db=db)
            self.assertEqual(ctx1.exception.status_code, 403)

            with self.assertRaises(HTTPException) as ctx2:
                get_document_readiness_endpoint(
                    farmer_id=user2.farmer_id, scheme_id=self.kcc_id, current_user=user1, db=db
                )
            self.assertEqual(ctx2.exception.status_code, 403)

            with self.assertRaises(HTTPException) as ctx3:
                list_farmer_applications_endpoint(
                    farmer_id=user2.farmer_id, current_user=user1, db=db
                )
            self.assertEqual(ctx3.exception.status_code, 403)

            # Farmer cannot list all farmers or access admin routes
            with self.assertRaises(HTTPException) as ctx4:
                require_roles("admin")(user1)
            self.assertEqual(ctx4.exception.status_code, 403)

    def test_department_officer_and_admin_permissions(self) -> None:
        with self.SessionFactory() as db:
            # Officer can access aggregate report
            summary = aggregate_summary_endpoint(
                start_date=None, end_date=None, district=None, _user=self.officer, db=db
            )
            self.assertIn("total_farmers", summary)
            self.assertIn("total_schemes", summary)

            # Officer cannot access admin user list or farmer-only endpoints
            with self.assertRaises(HTTPException) as officer_admin_err:
                require_roles("admin")(self.officer)
            self.assertEqual(officer_admin_err.exception.status_code, 403)

            with self.assertRaises(HTTPException) as officer_farmer_err:
                require_roles("farmer", "admin")(self.officer)
            self.assertEqual(officer_farmer_err.exception.status_code, 403)

            # Admin can list users, create staff user, update role, and list farmers
            users = list_users_endpoint(_admin=self.admin, db=db)
            self.assertGreaterEqual(len(users), 2)

            new_staff = create_user_endpoint(
                AdminCreateUserRequest(
                    username="officer_two",
                    password="OfficerPass123",
                    full_name="Second Officer",
                    role="department_officer",
                ),
                _admin=self.admin,
                db=db,
            )
            self.assertEqual(new_staff.role, "department_officer")

            promoted = update_user_role_endpoint(
                user_id=new_staff.id,
                payload=AdminUpdateUserRoleRequest(role="admin", is_active=True),
                _admin=self.admin,
                db=db,
            )
            self.assertEqual(promoted.role, "admin")

            list_farmers_endpoint(
                state=None,
                district=None,
                include_synthetic=True,
                limit=50,
                offset=0,
                _admin=self.admin,
                db=db,
            )

            # Public scheme listing remains accessible
            public_schemes = list_schemes_endpoint(
                state=None,
                district=None,
                category=None,
                operational_status=None,
                include_expired=False,
                include_unconfirmed=True,
                include_synthetic=False,
                db=db,
            )
            self.assertGreaterEqual(len(public_schemes), 3)

    def test_auth_pages_and_openapi_routes(self) -> None:
        paths = set(app.openapi()["paths"].keys())
        self.assertIn("/api/auth/register", paths)
        self.assertIn("/api/auth/login", paths)
        self.assertIn("/api/auth/logout", paths)
        self.assertIn("/api/auth/me", paths)
        self.assertIn("/api/admin/users", paths)
        self.assertIn("/api/admin/reports/summary", paths)

        r_login = login_page(
            Request({"type": "http", "method": "GET", "path": "/login", "headers": [], "query_string": b""})
        )
        r_reg = register_page(
            Request({"type": "http", "method": "GET", "path": "/register", "headers": [], "query_string": b""})
        )
        self.assertEqual(r_login.status_code, 200)
        self.assertIn("login-form", r_login.body.decode("utf-8"))
        self.assertEqual(r_reg.status_code, 200)
        self.assertIn("register-form", r_reg.body.decode("utf-8"))
        self.assertTrue((STATIC_DIR / "js/login.js").is_file())
        self.assertTrue((STATIC_DIR / "js/register.js").is_file())


if __name__ == "__main__":
    unittest.main()
