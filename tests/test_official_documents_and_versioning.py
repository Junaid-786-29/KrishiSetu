from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile
import zlib

from fastapi import HTTPException
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.dependencies.auth import require_roles
from app.main import app
from app.models import (
    OfficialDocument,
    ProposedEligibilityRule,
    Scheme,
    SchemeDiscovery,
    SchemeVersion,
)
from app.routers.documents_admin import (
    ProposedRuleReviewRequest,
    SchemeProposalReviewRequest,
    SchemeProposeRequest,
    get_official_document_endpoint,
    list_candidate_documents_endpoint,
    list_proposed_rules_endpoint,
    list_scheme_versions_endpoint,
    propose_scheme_endpoint,
    retry_official_document_endpoint,
    review_proposed_rule_endpoint,
    review_scheme_proposal_endpoint,
)
from app.services.ai_provider import BaseAIExtractionProvider, ExtractedSchemePayload
from app.services.auth_service import create_staff_or_admin_user, register_farmer_account
from app.services.official_document_service import (
    DocumentValidationError,
    UnsafeDocumentURLError,
    download_and_process_document,
    validate_official_document_url,
)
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


def _build_sample_docx(paragraphs: list[str], table_rows: list[list[str]]) -> bytes:
    ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    p_xml = "".join(f'<w:p xmlns:w="{ns}"><w:r><w:t>{p}</w:t></w:r></w:p>' for p in paragraphs)
    tr_xml = ""
    for row in table_rows:
        cells = "".join(
            f'<w:tc><w:p><w:r><w:t>{cell}</w:t></w:r></w:p></w:tc>' for cell in row
        )
        tr_xml += f"<w:tr>{cells}</w:tr>"
    tbl_xml = f'<w:tbl xmlns:w="{ns}">{tr_xml}</w:tbl>' if table_rows else ""
    doc_xml = (
        f'<?xml version="1.0" encoding="UTF-8"?>'
        f'<w:document xmlns:w="{ns}"><w:body>{p_xml}{tbl_xml}</w:body></w:document>'
    )
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("word/document.xml", doc_xml.encode("utf-8"))
    return buf.getvalue()


def _build_sample_pdf(page_texts: list[str], encrypted: bool = False) -> bytes:
    body_parts = [b"%PDF-1.4\n"]
    for text in page_texts:
        stream_content = f"BT /F1 12 Tf ({text}) Tj ET".encode("latin-1")
        compressed = zlib.compress(stream_content)
        body_parts.append(
            b"1 0 obj << /Length "
            + str(len(compressed)).encode("ascii")
            + b" /Filter /FlateDecode >>\nstream\n"
            + compressed
            + b"\nendstream\nendobj\n"
        )
    if not page_texts and not encrypted:
        body_parts.append(b"1 0 obj << /Type /Page >> endobj\n")
    if encrypted:
        body_parts.append(b"2 0 obj << /Encrypt 3 0 R >> endobj\n")
    body_parts.append(b"%%EOF\n")
    return b"".join(body_parts)


class _StubProvider(BaseAIExtractionProvider):
    def __init__(self, payload: ExtractedSchemePayload) -> None:
        self.provider_name = "stub"
        self.model_name = "stub-v1"
        self._payload = payload

    def extract(self, prompt_context: dict[str, str]) -> ExtractedSchemePayload:
        return self._payload


class TestOfficialDocumentsAndVersioning(unittest.TestCase):
    def setUp(self) -> None:
        self.SessionFactory = _create_in_memory_session_factory()
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.storage_dir = Path(self.tmp_dir.name)
        with self.SessionFactory() as db:
            for item in VERIFIED_SCHEMES:
                db.add(Scheme(**item))
            self.admin = create_staff_or_admin_user(
                db, "doc_admin", "StrongPass123", "Doc Admin", "admin"
            )
            self.officer = create_staff_or_admin_user(
                db, "doc_officer", "StrongPass123", "Doc Officer", "department_officer"
            )
            self.farmer_user = register_farmer_account(
                db, "doc_farmer", "StrongPass123", "Doc Farmer", "Mandya"
            )
            self.discovery = SchemeDiscovery(
                title="Karnataka Solar Micro-Irrigation Scheme 2026",
                normalized_title="karnataka solar micro-irrigation scheme 2026",
                summary="Official circular for Karnataka farmers.",
                government_level="karnataka",
                department="Department of Agriculture, Government of Karnataka",
                source_url="https://raitamitra.karnataka.gov.in/storage/pdf-files/solar.pdf",
                source_excerpt="Official circular for Karnataka farmers.",
                content_hash="hash_phase14_1",
                discovery_type="new_scheme",
                review_status="pending",
            )
            db.add(self.discovery)
            db.commit()
            self.discovery_id = self.discovery.id
            self.kcc_id = db.query(Scheme).filter_by(scheme_code="KCC").one().id

    def tearDown(self) -> None:
        self.tmp_dir.cleanup()

    def test_url_ssrf_and_unsafe_redirect_blocked(self) -> None:
        for bad_url in [
            "file:///etc/passwd",
            "http://localhost/admin.pdf",
            "http://127.0.0.1/scheme.pdf",
            "http://169.254.169.254/latest/meta-data",
            "http://10.0.0.5/internal.pdf",
            "https://evil-domain.example.com/scheme.pdf",
            "https://raitamitra.karnataka.gov.in/../../secret.pdf",
        ]:
            with self.assertRaises(UnsafeDocumentURLError):
                validate_official_document_url(bad_url, resolve_dns=False)

        self.assertTrue(
            validate_official_document_url(
                "https://raitamitra.karnataka.gov.in/storage/scheme.pdf",
                resolve_dns=False,
            ).startswith("https://")
        )

    def test_pdf_docx_extraction_tables_refs_and_dedup(self) -> None:
        pdf_bytes = _build_sample_pdf(
            ["Karnataka Solar Irrigation provides 75 percent subsidy up to INR 60000."]
        )
        docx_bytes = _build_sample_docx(
            paragraphs=["Required documents include FRUITS ID and RTC land record."],
            table_rows=[["Category", "Subsidy"], ["Small Farmer", "75%"]],
        )

        with self.SessionFactory() as db:
            doc_pdf = download_and_process_document(
                db,
                self.discovery_id,
                document_url="https://raitamitra.karnataka.gov.in/storage/solar.pdf",
                fetcher=lambda u, _t, _m, _a: (pdf_bytes, "application/pdf", u),
                storage_dir=self.storage_dir,
            )
            self.assertEqual(doc_pdf.detected_format, "pdf")
            self.assertEqual(doc_pdf.processing_status, "processed")
            self.assertIn("[Page 1]", doc_pdf.extracted_text)
            self.assertTrue(doc_pdf.stored_filename.endswith(".pdf"))
            self.assertNotIn("solar.pdf", doc_pdf.stored_filename)

            # Duplicate SHA-256 on same discovery returns existing record
            dup_pdf = download_and_process_document(
                db,
                self.discovery_id,
                document_url="https://raitamitra.karnataka.gov.in/storage/solar_copy.pdf",
                fetcher=lambda u, _t, _m, _a: (pdf_bytes, "application/pdf", u),
                storage_dir=self.storage_dir,
            )
            self.assertEqual(dup_pdf.id, doc_pdf.id)

            doc_docx = download_and_process_document(
                db,
                self.discovery_id,
                document_url="https://raitamitra.karnataka.gov.in/storage/solar.docx",
                fetcher=lambda u, _t, _m, _a: (
                    docx_bytes,
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    u,
                ),
                storage_dir=self.storage_dir,
            )
            self.assertEqual(doc_docx.detected_format, "docx")
            self.assertEqual(doc_docx.processing_status, "processed")
            self.assertIn("[Paragraph 1]", doc_docx.extracted_text)
            self.assertIn("[Table 1, Row 2] Small Farmer | 75%", doc_docx.extracted_text)

            listed = list_candidate_documents_endpoint(
                discovery_id=self.discovery_id, _admin=self.admin, db=db
            )
            self.assertEqual(len(listed), 2)
            fetched = get_official_document_endpoint(
                document_id=doc_docx.id, _admin=self.admin, db=db
            )
            self.assertEqual(fetched.sha256_checksum, doc_docx.sha256_checksum)
            retried = retry_official_document_endpoint(
                document_id=doc_docx.id, _admin=self.admin, db=db
            )
            self.assertEqual(retried.processing_status, "processed")

    def test_invalid_signatures_oversized_encrypted_and_scanned_pdfs(self) -> None:
        with self.SessionFactory() as db:
            # Invalid signature (HTML disguised as .pdf)
            with self.assertRaises(DocumentValidationError):
                download_and_process_document(
                    db,
                    self.discovery_id,
                    document_url="https://raitamitra.karnataka.gov.in/storage/fake.pdf",
                    fetcher=lambda u, _t, _m, _a: (b"<html>Not a PDF</html>", "text/html", u),
                    storage_dir=self.storage_dir,
                )

            # Oversized payload
            with patch.dict("os.environ", {"KRISHISETU_DOC_MAX_BYTES": "100"}):
                with self.assertRaises(DocumentValidationError):
                    download_and_process_document(
                        db,
                        self.discovery_id,
                        document_url="https://raitamitra.karnataka.gov.in/storage/big.pdf",
                        fetcher=lambda u, _t, _m, _a: (b"%PDF-" + b"x" * 200, "application/pdf", u),
                        storage_dir=self.storage_dir,
                    )

            # Encrypted PDF -> marked encrypted, no fabricated text
            enc_pdf = _build_sample_pdf([], encrypted=True)
            doc_enc = download_and_process_document(
                db,
                self.discovery_id,
                document_url="https://raitamitra.karnataka.gov.in/storage/enc.pdf",
                fetcher=lambda u, _t, _m, _a: (enc_pdf, "application/pdf", u),
                storage_dir=self.storage_dir,
            )
            self.assertEqual(doc_enc.processing_status, "encrypted")
            self.assertEqual(doc_enc.extracted_text, "")

            # Scanned PDF -> ocr_required=True, no fabricated text
            scan_pdf = _build_sample_pdf([], encrypted=False)
            doc_scan = download_and_process_document(
                db,
                self.discovery_id,
                document_url="https://raitamitra.karnataka.gov.in/storage/scan.pdf",
                fetcher=lambda u, _t, _m, _a: (scan_pdf, "application/pdf", u),
                storage_dir=self.storage_dir,
            )
            self.assertEqual(doc_scan.processing_status, "ocr_required")
            self.assertTrue(doc_scan.ocr_required)
            self.assertEqual(doc_scan.extracted_text, "")

            # Malformed PDF -> failed status
            malformed_pdf = b"%PDF-1.4\ntruncated_no_eof"
            doc_mal = download_and_process_document(
                db,
                self.discovery_id,
                document_url="https://raitamitra.karnataka.gov.in/storage/bad.pdf",
                fetcher=lambda u, _t, _m, _a: (malformed_pdf, "application/pdf", u),
                storage_dir=self.storage_dir,
            )
            self.assertEqual(doc_mal.processing_status, "failed")

    def test_ai_extraction_with_attachment_and_scheme_versioning_workflow(self) -> None:
        paths = set(app.openapi()["paths"].keys())
        for expected in [
            "/api/admin/scheme-discoveries/{discovery_id}/documents/fetch",
            "/api/admin/scheme-discoveries/{discovery_id}/documents",
            "/api/admin/official-documents/{document_id}",
            "/api/admin/official-documents/{document_id}/retry",
            "/api/admin/scheme-extractions/{extraction_id}/propose-scheme",
            "/api/admin/scheme-versions/{version_id}/review",
            "/api/admin/schemes/{scheme_id}/versions",
            "/api/admin/proposed-eligibility-rules",
            "/api/admin/proposed-eligibility-rules/{rule_id}/review",
        ]:
            self.assertIn(expected, paths)

        with self.assertRaises(HTTPException) as officer_err:
            require_roles("admin")(self.officer)
        self.assertEqual(officer_err.exception.status_code, 403)

        docx_bytes = _build_sample_docx(
            paragraphs=[
                "Karnataka Solar Micro-Irrigation Scheme 2026 offers 75% subsidy up to INR 60,000.",
                "Required documents: FRUITS ID and RTC.",
            ],
            table_rows=[],
        )
        with self.SessionFactory() as db:
            initial_scheme_count = db.scalar(select(func.count(Scheme.id)))
            doc = download_and_process_document(
                db,
                self.discovery_id,
                document_url="https://raitamitra.karnataka.gov.in/storage/solar.docx",
                fetcher=lambda u, _t, _m, _a: (
                    docx_bytes,
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    u,
                ),
                storage_dir=self.storage_dir,
            )
            self.assertEqual(doc.processing_status, "processed")

            payload = ExtractedSchemePayload(
                scheme_name="Karnataka Solar Micro-Irrigation Scheme 2026",
                description="Karnataka Solar Micro-Irrigation Scheme 2026 offers 75% subsidy up to INR 60,000.",
                government_level="karnataka",
                department="Department of Agriculture, Government of Karnataka",
                financial_assistance="75% subsidy up to INR 60,000",
                eligibility_criteria=["Small farmers in Karnataka"],
                required_documents=["FRUITS ID", "RTC"],
                scheme_type="new",
                field_evidence={
                    "scheme_name": "Karnataka Solar Micro-Irrigation Scheme 2026",
                    "description": "Karnataka Solar Micro-Irrigation Scheme 2026 offers 75% subsidy up to INR 60,000.",
                    "government_level": "karnataka",
                    "department": "Department of Agriculture, Government of Karnataka",
                    "financial_assistance": "75% subsidy up to INR 60,000",
                    "eligibility_criteria": "Official circular for Karnataka farmers.",
                    "required_documents": "Required documents: FRUITS ID and RTC.",
                },
                confidence_score=0.91,
            )
            ext = run_candidate_extraction(
                db,
                self.discovery_id,
                actor_user=self.admin,
                provider=_StubProvider(payload),
            )
            self.assertEqual(ext.extraction_status, "extracted")
            self.assertIn("source_documents", ext.extracted_data)
            self.assertEqual(db.scalar(select(func.count(Scheme.id))), initial_scheme_count)

            # Verify extraction first
            review_extraction(db, ext.id, "verified", self.admin, "Verified from DOCX")

            # Propose new scheme -> still NOT published until approved
            proposal = propose_scheme_endpoint(
                extraction_id=ext.id,
                payload=SchemeProposeRequest(
                    proposal_type="create_scheme",
                    proposed_values={
                        "scheme_code": "KA-SOLAR-2026",
                        "name": "Karnataka Solar Micro-Irrigation Scheme 2026",
                        "department": "Department of Agriculture, Government of Karnataka",
                        "category": "Irrigation & Water Conservation",
                        "benefit_type": "Subsidy",
                        "max_benefit_inr": 60000,
                        "description": "75% subsidy up to INR 60,000",
                        "eligibility_summary": "Small farmers in Karnataka",
                        "required_documents": ["FRUITS ID", "RTC"],
                        "official_source_url": doc.source_url,
                        "operational_status": "active",
                        "state": "Karnataka",
                    },
                    change_notes="Initial verified creation from official DOCX.",
                ),
                admin_user=self.admin,
                db=db,
            )
            self.assertEqual(proposal.approval_status, "pending_approval")
            self.assertEqual(db.scalar(select(func.count(Scheme.id))), initial_scheme_count)

            # Approve scheme proposal -> creates Scheme, but ProposedEligibilityRule remains INACTIVE
            approved = review_scheme_proposal_endpoint(
                version_id=proposal.id,
                payload=SchemeProposalReviewRequest(
                    decision="approved", review_notes="Approved for catalogue"
                ),
                admin_user=self.admin,
                db=db,
            )
            self.assertEqual(approved.approval_status, "approved")
            self.assertIsNotNone(approved.scheme_id)
            self.assertEqual(db.scalar(select(func.count(Scheme.id))), initial_scheme_count + 1)

            rules = list_proposed_rules_endpoint(status_filter=None, _admin=self.admin, db=db)
            self.assertEqual(len(rules), 1)
            self.assertFalse(rules[0].is_active)
            self.assertEqual(rules[0].status, "pending_review")

            # Explicit admin rule review required to activate
            activated_rule = review_proposed_rule_endpoint(
                rule_id=rules[0].id,
                payload=ProposedRuleReviewRequest(
                    decision="active",
                    criteria_payload=[
                        {
                            "criterion_id": "ka-state",
                            "field": "state",
                            "operator": "eq",
                            "value": "Karnataka",
                            "label": "Karnataka farmer",
                            "mandatory": True,
                        }
                    ],
                    review_notes="Reviewed and activated by admin",
                ),
                admin_user=self.admin,
                db=db,
            )
            self.assertTrue(activated_rule.is_active)
            self.assertEqual(activated_rule.status, "active")

            # Propose and approve an update to existing scheme -> preserves version history
            update_prop = propose_scheme_endpoint(
                extraction_id=ext.id,
                payload=SchemeProposeRequest(
                    proposal_type="update_scheme",
                    target_scheme_id=approved.scheme_id,
                    proposed_values={"max_benefit_inr": 65000},
                    change_notes="Updated cap per corrigendum",
                ),
                admin_user=self.admin,
                db=db,
            )
            review_scheme_proposal_endpoint(
                version_id=update_prop.id,
                payload=SchemeProposalReviewRequest(decision="approved", review_notes="Confirmed"),
                admin_user=self.admin,
                db=db,
            )
            versions = list_scheme_versions_endpoint(
                scheme_id=approved.scheme_id, _admin=self.admin, db=db
            )
            self.assertEqual(len(versions), 2)
            self.assertEqual(versions[0].previous_values["max_benefit_inr"], 60000)
            self.assertEqual(versions[0].proposed_values["max_benefit_inr"], 65000)


if __name__ == "__main__":
    unittest.main()
