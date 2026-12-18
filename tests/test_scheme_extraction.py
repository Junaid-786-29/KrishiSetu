import unittest
from unittest.mock import patch

from fastapi import HTTPException
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.dependencies.auth import require_roles
from app.main import app
from app.models import Scheme, SchemeDiscovery, SchemeExtraction
from app.routers.extraction_admin import (
    ExtractionReviewRequest,
    get_extraction_endpoint,
    list_extractions_endpoint,
    review_extraction_endpoint,
    start_extraction_endpoint,
)
from app.services.ai_provider import (
    AIProviderError,
    BaseAIExtractionProvider,
    ExtractedSchemePayload,
)
from app.services.auth_service import create_staff_or_admin_user, register_farmer_account
from app.services.scheme_extraction import review_extraction, run_candidate_extraction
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


class _StubAIProvider(BaseAIExtractionProvider):
    def __init__(self, outcomes: list[ExtractedSchemePayload | Exception]) -> None:
        self.provider_name = "stub_provider"
        self.model_name = "stub-model-v1"
        self._outcomes = list(outcomes)
        self.calls = 0

    def extract(self, prompt_context: dict[str, str]) -> ExtractedSchemePayload:
        self.calls += 1
        item = self._outcomes.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class TestSchemeExtraction(unittest.TestCase):
    def setUp(self) -> None:
        self.SessionFactory = _create_in_memory_session_factory()
        with self.SessionFactory() as db:
            for item in VERIFIED_SCHEMES:
                db.add(Scheme(**item))
            self.admin = create_staff_or_admin_user(
                db, "ext_admin", "StrongPass123", "Extraction Admin", "admin"
            )
            self.officer = create_staff_or_admin_user(
                db, "ext_officer", "StrongPass123", "Extraction Officer", "department_officer"
            )
            self.farmer_user = register_farmer_account(
                db, "ext_farmer", "StrongPass123", "Extraction Farmer", "Mandya"
            )
            self.discovery = SchemeDiscovery(
                title="Karnataka Drip Irrigation Assistance Scheme 2026",
                normalized_title="karnataka drip irrigation assistance scheme 2026",
                summary="Provides 75% subsidy up to INR 50,000 for small farmers in Karnataka. Apply by 31 March 2027.",
                government_level="karnataka",
                department="Department of Agriculture, Government of Karnataka",
                source_url="https://raitamitra.karnataka.gov.in/schemes/drip-2026",
                source_excerpt=(
                    "Karnataka Drip Irrigation Assistance Scheme 2026 provides 75% subsidy up to "
                    "INR 50,000 for small farmers in Karnataka. Required documents: Aadhaar Card, "
                    "RTC land record, FRUITS ID. Apply via Raitha Samparka Kendra by 31 March 2027."
                ),
                content_hash="abc123hash",
                discovery_type="new_scheme",
                review_status="pending",
            )
            db.add(self.discovery)
            db.commit()
            self.discovery_id = self.discovery.id

    def test_valid_ai_extraction_and_no_auto_publish(self) -> None:
        valid_payload = ExtractedSchemePayload(
            scheme_name="Karnataka Drip Irrigation Assistance Scheme 2026",
            description="Provides 75% subsidy up to INR 50,000 for small farmers in Karnataka.",
            government_level="karnataka",
            department="Department of Agriculture, Government of Karnataka",
            benefits=["75% subsidy up to INR 50,000"],
            financial_assistance="75% subsidy up to INR 50,000",
            eligibility_criteria=["small farmers in Karnataka"],
            required_documents=["Aadhaar Card", "RTC land record", "FRUITS ID"],
            application_process="Apply via Raitha Samparka Kendra",
            application_deadlines=["31 March 2027"],
            applicable_state="Karnataka",
            scheme_type="new",
            field_evidence={
                "scheme_name": "Karnataka Drip Irrigation Assistance Scheme 2026",
                "description": "Provides 75% subsidy up to INR 50,000 for small farmers in Karnataka.",
                "government_level": "karnataka",
                "department": "Department of Agriculture, Government of Karnataka",
                "benefits": "75% subsidy up to INR 50,000",
                "financial_assistance": "75% subsidy up to INR 50,000",
                "eligibility_criteria": "small farmers in Karnataka",
                "required_documents": "Aadhaar Card, RTC land record, FRUITS ID",
                "application_process": "Apply via Raitha Samparka Kendra",
                "application_deadlines": "31 March 2027",
                "applicable_state": "Karnataka",
            },
            confidence_score=0.92,
        )
        provider = _StubAIProvider([valid_payload])
        with self.SessionFactory() as db:
            scheme_count_before = db.scalar(select(func.count(Scheme.id)))
            result = run_candidate_extraction(
                db, self.discovery_id, actor_user=self.admin, provider=provider
            )
            self.assertEqual(result.extraction_status, "extracted")
            self.assertFalse(result.is_officially_verified)
            self.assertEqual(result.confidence_score, 0.92)
            self.assertEqual(result.verification_issues, [])
            self.assertIn("applicable_districts", result.unknown_fields)
            self.assertIn("official_application_url", result.unknown_fields)
            self.assertEqual(result.attempt_count, 1)
            self.assertEqual(len(result.audit_logs), 2)
            self.assertEqual(db.scalar(select(func.count(Scheme.id))), scheme_count_before)

    def test_missing_fields_and_conflicting_evidence_route_to_needs_review(self) -> None:
        conflict_payload = ExtractedSchemePayload(
            scheme_name="Karnataka Drip Irrigation Assistance Scheme 2026",
            financial_assistance="INR 50,000",
            scheme_type="new",
            field_evidence={
                "scheme_name": "Karnataka Drip Irrigation Assistance Scheme 2026",
                # Missing evidence for financial_assistance -> flagged
            },
            conflicting_information=["Source mentions both 75% and 50% subsidy."],
            confidence_score=0.62,
        )
        provider = _StubAIProvider([conflict_payload])
        with self.SessionFactory() as db:
            result = run_candidate_extraction(
                db, self.discovery_id, actor_user=self.admin, provider=provider
            )
            self.assertEqual(result.extraction_status, "needs_review")
            self.assertFalse(result.is_officially_verified)
            self.assertGreaterEqual(len(result.verification_issues), 3)
            self.assertIn("description", result.unknown_fields)

    def test_timeout_retry_failure_and_duplicate_prevention(self) -> None:
        failing_provider = _StubAIProvider(
            [
                AIProviderError("Timeout", retryable=True),
                AIProviderError("Timeout again", retryable=True),
            ]
        )
        with self.SessionFactory() as db:
            failed = run_candidate_extraction(
                db,
                self.discovery_id,
                actor_user=self.admin,
                provider=failing_provider,
                max_retries=1,
            )
            self.assertEqual(failing_provider.calls, 2)
            self.assertEqual(failed.extraction_status, "failed")
            self.assertIn("Timeout", failed.error_message)
            self.assertEqual(failed.attempt_count, 1)

            # Retry on same discovery_id updates existing extraction record instead of duplicating.
            recovery_provider = _StubAIProvider(
                [
                    ExtractedSchemePayload(
                        scheme_name="Karnataka Drip Irrigation Assistance Scheme 2026",
                        field_evidence={
                            "scheme_name": "Karnataka Drip Irrigation Assistance Scheme 2026"
                        },
                        confidence_score=0.85,
                    )
                ]
            )
            retried = run_candidate_extraction(
                db,
                self.discovery_id,
                actor_user=self.admin,
                provider=recovery_provider,
                max_retries=0,
            )
            self.assertEqual(retried.id, failed.id)
            self.assertEqual(retried.attempt_count, 2)
            self.assertEqual(retried.extraction_status, "extracted")
            self.assertEqual(db.scalar(select(func.count(SchemeExtraction.id))), 1)

    def test_invalid_structured_response_handled(self) -> None:
        malformed_provider = _StubAIProvider(
            [AIProviderError("Malformed AI provider response: invalid JSON", retryable=False)]
        )
        with self.SessionFactory() as db:
            res = run_candidate_extraction(
                db,
                self.discovery_id,
                actor_user=self.admin,
                provider=malformed_provider,
                max_retries=2,
            )
            self.assertEqual(malformed_provider.calls, 1)
            self.assertEqual(res.extraction_status, "failed")
            self.assertIn("Malformed AI provider response", res.error_message)

    def test_admin_review_rbac_approval_rejection_and_endpoints(self) -> None:
        paths = set(app.openapi()["paths"].keys())
        for expected in [
            "/api/admin/scheme-extractions/candidates/{discovery_id}/extract",
            "/api/admin/scheme-extractions",
            "/api/admin/scheme-extractions/{extraction_id}",
            "/api/admin/scheme-extractions/{extraction_id}/review",
        ]:
            self.assertIn(expected, paths)

        with self.assertRaises(HTTPException) as farmer_err:
            require_roles("admin")(self.farmer_user)
        self.assertEqual(farmer_err.exception.status_code, 403)

        with self.assertRaises(HTTPException) as officer_err:
            require_roles("admin")(self.officer)
        self.assertEqual(officer_err.exception.status_code, 403)

        provider = _StubAIProvider(
            [
                ExtractedSchemePayload(
                    scheme_name="Karnataka Drip Irrigation Assistance Scheme 2026",
                    field_evidence={
                        "scheme_name": "Karnataka Drip Irrigation Assistance Scheme 2026"
                    },
                    confidence_score=0.88,
                )
            ]
        )
        with self.SessionFactory() as db:
            scheme_count_before = db.scalar(select(func.count(Scheme.id)))
            with patch(
                "app.services.scheme_extraction.get_configured_ai_provider",
                return_value=provider,
            ):
                created = start_extraction_endpoint(
                    discovery_id=self.discovery_id, admin_user=self.admin, db=db
                )
            self.assertEqual(created.extraction_status, "extracted")

            listed = list_extractions_endpoint(
                extraction_status="extracted", limit=50, offset=0, _admin=self.admin, db=db
            )
            self.assertEqual(len(listed), 1)

            fetched = get_extraction_endpoint(
                extraction_id=created.id, _admin=self.admin, db=db
            )
            self.assertEqual(fetched.id, created.id)

            # Non-admin service call blocked
            with self.assertRaises(PermissionError):
                review_extraction(db, created.id, "verified", self.officer, "Not allowed")

            verified = review_extraction_endpoint(
                extraction_id=created.id,
                payload=ExtractionReviewRequest(
                    decision="verified",
                    review_notes="Verified against Raitha Mitra source.",
                ),
                admin_user=self.admin,
                db=db,
            )
            self.assertEqual(verified.extraction_status, "verified")
            self.assertTrue(verified.is_officially_verified)
            self.assertEqual(verified.reviewed_by_user_id, self.admin.id)
            self.assertEqual(verified.review_notes, "Verified against Raitha Mitra source.")
            # Must NOT auto-publish to Scheme table
            self.assertEqual(db.scalar(select(func.count(Scheme.id))), scheme_count_before)

            rejected = review_extraction_endpoint(
                extraction_id=created.id,
                payload=ExtractionReviewRequest(
                    decision="rejected",
                    review_notes="Superseded by newer circular.",
                ),
                admin_user=self.admin,
                db=db,
            )
            self.assertEqual(rejected.extraction_status, "rejected")
            self.assertFalse(rejected.is_officially_verified)


if __name__ == "__main__":
    unittest.main()
