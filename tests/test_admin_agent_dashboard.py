from datetime import datetime, timezone
import json
import unittest

from fastapi import HTTPException
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from starlette.requests import Request

from app.database import Base
from app.models import (
    DiscoveryRun,
    EligibilityAssessment,
    ExtractionAuditLog,
    Farmer,
    NotificationDispatchRun,
    NotificationEvent,
    OfficialDocument,
    ProposedEligibilityRule,
    Scheme,
    SchemeDiscovery,
    SchemeExtraction,
    SchemeSource,
    SchemeVersion,
    WhatsAppDelivery,
)
from app.routers.admin_agent import (
    admin_agent_overview_endpoint,
    admin_audit_feed_endpoint,
    admin_matching_summary_endpoint,
    admin_redacted_deliveries_endpoint,
    list_all_official_documents_endpoint,
    list_all_scheme_versions_endpoint,
    router as admin_agent_router,
)
from app.routers.discovery_admin import router as discovery_admin_router
from app.routers.documents_admin import router as documents_admin_router
from app.routers.pages import admin_agent_dashboard_page, router as pages_router
from app.routers.whatsapp import router as whatsapp_router
from app.services.auth_service import create_staff_or_admin_user, register_farmer_account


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


def _dummy_request(path: str) -> Request:
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": path,
            "headers": [],
            "query_string": b"",
        }
    )


class TestAdminAgentDashboard(unittest.TestCase):
    def setUp(self) -> None:
        self.session_factory = _create_in_memory_session_factory()

    def test_page_route_renders_and_rbac_is_admin_only(self) -> None:
        with self.session_factory() as db:
            admin = create_staff_or_admin_user(
                db, "ag_admin", "AdminPass123!", role="admin", full_name="Agent Admin"
            )
            resp = admin_agent_dashboard_page(_dummy_request("/admin/agent-dashboard"), _user=admin)
            self.assertEqual(resp.status_code, 200)
            html = resp.body.decode("utf-8")
            self.assertIn("agent-overview-cards", html)
            self.assertIn("admin_agent_dashboard.js", html)

        # Verify route dependencies enforce admin-only on page and all agent-dashboard APIs
        protected_paths = {
            "/admin/agent-dashboard",
            "/api/admin/agent-dashboard/overview",
            "/api/admin/agent-dashboard/scheme-versions",
            "/api/admin/agent-dashboard/documents",
            "/api/admin/agent-dashboard/matching-summary",
            "/api/admin/agent-dashboard/audit",
            "/api/admin/agent-dashboard/whatsapp-deliveries-redacted",
            "/api/admin/scheme-discovery/run",
            "/api/admin/scheme-discovery/candidates/{candidate_id}",
            "/api/admin/scheme-versions/{version_id}/review",
            "/api/admin/proposed-eligibility-rules/{rule_id}/review",
            "/api/admin/official-documents/{document_id}/retry",
            "/api/admin/notifications/dispatch",
            "/api/admin/notifications/{event_id}/retry",
        }
        all_routes = (
            list(pages_router.routes)
            + list(admin_agent_router.routes)
            + list(discovery_admin_router.routes)
            + list(documents_admin_router.routes)
            + list(whatsapp_router.routes)
        )
        route_map = {
            route.path: route
            for route in all_routes
            if hasattr(route, "dependant") and route.path in protected_paths
        }
        self.assertEqual(set(route_map.keys()), protected_paths)

        with self.session_factory() as db:
            officer = create_staff_or_admin_user(
                db, "ag_officer", "OfficerPass123!", role="department_officer", full_name="Dept Officer"
            )
            farmer_user = register_farmer_account(
                db, "ag_farmer", "FarmerPass123!", "Farmer User", "Karnataka", "Mandya"
            )

            for path, route in route_map.items():
                dep = route.dependant.dependencies[0].call
                # Confirm non-admin roles are rejected with 403
                for denied_user in (officer, farmer_user):
                    with self.assertRaises(HTTPException, msg=f"{path} should deny {denied_user.role}") as ctx:
                        dep(current_user=denied_user)
                    self.assertEqual(ctx.exception.status_code, 403)

    def test_overview_matching_audit_redaction_and_empty_states(self) -> None:
        now = datetime.now(timezone.utc)
        with self.session_factory() as db:
            admin = create_staff_or_admin_user(
                db, "ag_admin_data", "AdminPass123!", role="admin", full_name="Agent Admin Data"
            )

            # Empty state first
            empty_ov = admin_agent_overview_endpoint(_admin=admin, db=db)
            self.assertEqual(empty_ov["discovery_runs"]["total"], 0)
            self.assertEqual(empty_ov["candidates"]["pending"], 0)

            # Seed full pipeline records
            src = SchemeSource(
                source_key="ka-agri",
                name="Karnataka Agri",
                government_level="state",
                department="Agriculture",
                source_url="https://raitamitra.karnataka.gov.in/",
                source_type="html",
                is_enabled=True,
                last_checked_at=now,
                last_successful_check_at=now,
            )
            drun = DiscoveryRun(
                trigger_type="manual",
                status="completed",
                sources_checked=1,
                candidates_created=1,
            )
            cand = SchemeDiscovery(
                title="Krishi Bhagya Extension",
                normalized_title="krishi bhagya extension",
                summary="Extension notice",
                government_level="state",
                department="Agriculture",
                source_url="https://raitamitra.karnataka.gov.in/kb",
                content_hash="abc123",
                review_status="pending",
            )
            db.add_all([src, drun, cand])
            db.flush()

            ext = SchemeExtraction(
                discovery_id=cand.id,
                provider_name="openai_compatible",
                model_name="gpt-4o-mini",
                extraction_status="needs_review",
                extracted_data={"scheme_name": "Krishi Bhagya"},
                evidence_map={},
                unknown_fields=[],
                conflicting_information=[],
                verification_issues=[],
                is_officially_verified=False,
                source_url=cand.source_url,
                source_text_snapshot="Snapshot",
            )
            doc = OfficialDocument(
                discovery_id=cand.id,
                source_url="https://raitamitra.karnataka.gov.in/kb.pdf",
                stored_filename="doc.pdf",
                storage_path="data/official_documents/doc.pdf",
                detected_format="pdf",
                sha256_checksum="deadbeef",
                processing_status="processed",
                ocr_required=True,
                processed_at=now,
            )
            db.add_all([ext, doc])
            db.flush()

            db.add(
                ExtractionAuditLog(
                    extraction_id=ext.id,
                    action="extracted",
                    previous_status="pending",
                    new_status="needs_review",
                    actor_user_id=admin.id,
                )
            )
            sv = SchemeVersion(
                extraction_id=ext.id,
                proposal_type="create_scheme",
                approval_status="pending_approval",
                version_number=1,
                proposed_values={"scheme_code": "KA-KB", "name": "Krishi Bhagya"},
                reviewed_by_user_id=admin.id,
                reviewed_at=now,
            )
            db.add(sv)
            db.flush()

            rule = ProposedEligibilityRule(
                scheme_version_id=sv.id,
                rule_version="1.0.0",
                criteria_payload=[{"field": "state", "operator": "eq", "value": "Karnataka"}],
                status="pending_review",
                is_active=False,
                reviewed_by_user_id=admin.id,
                reviewed_at=now,
            )
            farmer_user = register_farmer_account(
                db, "ag_f1", "StrongPassword123!", "Farmer One", "Karnataka", "Mandya"
            )
            farmer = db.get(Farmer, farmer_user.farmer_id)
            farmer.phone = "9876543210"
            scheme = Scheme(
                scheme_code="KA-KB",
                name="Krishi Bhagya",
                department="Agriculture",
                category="Irrigation",
                benefit_type="Subsidy",
                max_benefit_inr=50000,
                benefits={},
                description="Desc",
                eligibility_summary="Summary",
                required_documents=[],
                operational_status="active",
                state="Karnataka",
                applicable_districts=[],
                last_verified_at=now,
                is_active=True,
                is_synthetic=False,
            )
            db.add_all([rule, scheme])
            db.flush()

            db.add(
                EligibilityAssessment(
                    farmer_id=farmer.id,
                    scheme_id=scheme.id,
                    rule_version="1.0.0",
                    is_eligible=True,
                    match_score=1.0,
                    assessment_status="likely_eligible",
                    is_current=True,
                )
            )
            notif = NotificationEvent(
                farmer_id=farmer.id,
                scheme_id=scheme.id,
                event_type="newly_matched_likely_eligible",
                idempotency_key="ag-notif-1",
                new_outcome="likely_eligible",
                status="failed",
                last_error="Failed sending to +919876543210",
            )
            db.add(notif)
            db.flush()

            db.add(
                WhatsAppDelivery(
                    notification_event_id=notif.id,
                    farmer_id=farmer.id,
                    idempotency_key="ag-del-1",
                    recipient_number="+919876543210",
                    template_name="ks_newly_matched_en",
                    language_code="en",
                    delivery_status="failed",
                    error_message="Provider rejected +919876543210",
                )
            )
            db.add(
                NotificationDispatchRun(
                    trigger_type="manual",
                    status="completed_with_errors",
                    events_scanned=1,
                    events_failed=1,
                )
            )
            db.commit()

            ov = admin_agent_overview_endpoint(_admin=admin, db=db)
            self.assertEqual(ov["discovery_runs"]["total"], 1)
            self.assertEqual(ov["discovery_sources"]["enabled"], 1)
            self.assertEqual(ov["candidates"]["pending"], 1)
            self.assertEqual(ov["extractions"]["awaiting_review"], 1)
            self.assertEqual(ov["official_documents"]["ocr_required"], 1)
            self.assertEqual(ov["scheme_versions"]["pending_approval"], 1)
            self.assertEqual(ov["proposed_rules"]["pending_review"], 1)
            self.assertEqual(ov["whatsapp_notifications"]["failed"], 1)

            versions = list_all_scheme_versions_endpoint(approval_status=None, limit=20, _admin=admin, db=db)
            self.assertEqual(len(versions), 1)
            docs = list_all_official_documents_endpoint(processing_status=None, limit=20, _admin=admin, db=db)
            self.assertEqual(len(docs), 1)

            matching = admin_matching_summary_endpoint(limit=20, _admin=admin, db=db)
            self.assertEqual(matching["outcome_counts"]["likely_eligible"], 1)
            self.assertEqual(len(matching["scheme_summaries"]), 1)
            self.assertNotIn("9876543210", json.dumps(matching, default=str))

            deliveries = admin_redacted_deliveries_endpoint(limit=20, _admin=admin, db=db)
            self.assertEqual(len(deliveries), 1)
            self.assertNotIn("9876543210", json.dumps(deliveries, default=str))
            self.assertIn("[REDACTED]", deliveries[0]["error_message"])

            audit = admin_audit_feed_endpoint(limit=30, _admin=admin, db=db)
            categories = {item["category"] for item in audit}
            self.assertTrue(
                {
                    "discovery_run",
                    "extraction_review",
                    "document_processing",
                    "scheme_version",
                    "eligibility_rule",
                    "notification_dispatch",
                }.issubset(categories)
            )


if __name__ == "__main__":
    unittest.main()
