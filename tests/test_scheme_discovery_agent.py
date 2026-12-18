from datetime import datetime
from unittest.mock import patch
import unittest

from fastapi import HTTPException
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.dependencies.auth import require_roles
from app.main import app
from app.models import DiscoveryRun, Scheme, SchemeDiscovery, SchemeSource
from app.routers.discovery_admin import (
    CandidateReviewUpdateRequest,
    SourceUpdateRequest,
    get_discovery_candidate_endpoint,
    list_discovery_candidates_endpoint,
    list_discovery_runs_endpoint,
    list_discovery_sources_endpoint,
    trigger_discovery_run_endpoint,
    update_candidate_review_endpoint,
    update_discovery_source_endpoint,
)
from app.services.auth_service import create_staff_or_admin_user, register_farmer_account
from app.services.discovery_scheduler import (
    DailyDiscoveryScheduler,
    compute_next_run_at,
    resolve_timezone,
)
from app.services.scheme_discovery_agent import (
    ParsedAnnouncement,
    _is_relevant_announcement,
    _upsert_candidate,
    parse_html_content,
    run_discovery_cycle,
)
from app.services.source_registry import DEFAULT_OFFICIAL_SOURCES, ensure_default_sources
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


class TestSchemeDiscoveryAgent(unittest.TestCase):
    def setUp(self) -> None:
        self.SessionFactory = _create_in_memory_session_factory()
        with self.SessionFactory() as db:
            for item in VERIFIED_SCHEMES:
                db.add(Scheme(**item))
            self.admin = create_staff_or_admin_user(
                db, "disc_admin", "StrongPass123", "Discovery Admin", "admin"
            )
            self.officer = create_staff_or_admin_user(
                db, "disc_officer", "StrongPass123", "Discovery Officer", "department_officer"
            )
            self.farmer_user = register_farmer_account(
                db, "disc_farmer", "StrongPass123", "Discovery Farmer", "Mandya"
            )
            db.commit()

    def test_source_registry_creation_retrieval_and_toggle(self) -> None:
        with self.SessionFactory() as db:
            sources = list_discovery_sources_endpoint(_admin=self.admin, db=db)
            self.assertEqual(len(sources), len(DEFAULT_OFFICIAL_SOURCES))
            keys = {s.source_key for s in sources}
            self.assertIn("pib-agriculture", keys)
            self.assertIn("karnataka-raitamitra", keys)

            target = next(s for s in sources if s.source_key == "pib-agriculture")
            toggled = update_discovery_source_endpoint(
                source_id=target.id,
                payload=SourceUpdateRequest(is_enabled=False),
                _admin=self.admin,
                db=db,
            )
            self.assertFalse(toggled.is_enabled)

    def test_discovery_candidates_duplicates_updates_and_scheme_safety(self) -> None:
        rss_v1 = """<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel>
          <item>
            <title>PMFME Scheme Extension Circular for Micro Food Processing</title>
            <link>https://pib.gov.in/PressReleasePage.aspx?PRID=1001</link>
            <description>Ministry announces extension review for farmer food processing units.</description>
            <pubDate>Thu, 17 Dec 2026 09:00:00 +0530</pubDate>
          </item>
          <item>
            <title>Unrelated Sports Ministry Event</title>
            <link>https://pib.gov.in/PressReleasePage.aspx?PRID=1002</link>
            <description>National athletics meet update.</description>
          </item>
        </channel></rss>"""

        html_page = """<html><body>
          <a href="/schemes/new-karnataka-irrigation-subsidy">New Karnataka Drip Irrigation Subsidy Scheme for Farmers</a>
          <a href="/about">About</a>
        </body></html>"""

        with self.SessionFactory() as db:
            ensure_default_sources(db)
            # Disable all default sources except two controlled test sources.
            for src in db.scalars(select(SchemeSource)).all():
                src.is_enabled = False
            db.add_all(
                [
                    SchemeSource(
                        source_key="mock-pib-rss",
                        name="Mock PIB RSS",
                        government_level="central",
                        department="MoAFW",
                        source_url="https://pib.gov.in/rss",
                        source_type="rss",
                        is_enabled=True,
                    ),
                    SchemeSource(
                        source_key="mock-ka-html",
                        name="Mock Karnataka HTML",
                        government_level="karnataka",
                        department="Karnataka Agriculture",
                        source_url="https://raitamitra.karnataka.gov.in/announcements",
                        source_type="html_announcement",
                        is_enabled=True,
                    ),
                ]
            )
            db.commit()

            def _fetcher_v1(url: str, _timeout: float) -> str:
                return rss_v1 if "rss" in url else html_page

            run1 = run_discovery_cycle(db, trigger_type="manual", fetcher=_fetcher_v1)
            self.assertEqual(run1.status, "completed")
            self.assertEqual(run1.sources_checked, 2)
            self.assertEqual(run1.sources_failed, 0)
            self.assertEqual(run1.candidates_created, 2)

            # Verify existing PMFME Scheme record was NOT auto-modified.
            pmfme = db.scalar(select(Scheme).where(Scheme.scheme_code == "PMFME"))
            self.assertEqual(pmfme.operational_status, "unconfirmed")

            # Re-run identical content -> duplicates skipped, no new candidates created.
            run2 = run_discovery_cycle(db, trigger_type="manual", fetcher=_fetcher_v1)
            self.assertEqual(run2.candidates_created, 0)
            self.assertEqual(run2.duplicates_skipped, 2)

            # Changed summary for same title & URL -> updates existing candidate instead of duplicating.
            rss_v2 = rss_v1.replace(
                "Ministry announces extension review for farmer food processing units.",
                "Ministry issues updated deadline details for farmer food processing units.",
            )

            def _fetcher_v2(url: str, _timeout: float) -> str:
                return rss_v2 if "rss" in url else html_page

            run3 = run_discovery_cycle(db, trigger_type="manual", fetcher=_fetcher_v2)
            self.assertEqual(run3.candidates_created, 0)
            self.assertEqual(run3.candidates_updated, 1)
            self.assertEqual(run3.duplicates_skipped, 1)

            candidates = list_discovery_candidates_endpoint(
                review_status=None,
                discovery_type=None,
                government_level=None,
                limit=50,
                offset=0,
                _admin=self.admin,
                db=db,
            )
            self.assertEqual(len(candidates), 2)
            pmfme_cand = next(c for c in candidates if "PMFME" in c.title)
            self.assertEqual(pmfme_cand.linked_scheme_id, pmfme.id)
            self.assertEqual(pmfme_cand.discovery_type, "extension")
            self.assertEqual(pmfme_cand.review_status, "pending")

            detail = get_discovery_candidate_endpoint(
                candidate_id=pmfme_cand.id, _admin=self.admin, db=db
            )
            self.assertIn("updated deadline details", detail.summary)

            reviewed = update_candidate_review_endpoint(
                candidate_id=pmfme_cand.id,
                payload=CandidateReviewUpdateRequest(review_status="reviewed"),
                _admin=self.admin,
                db=db,
            )
            self.assertEqual(reviewed.review_status, "reviewed")

    def test_source_failure_isolation_and_malformed_response(self) -> None:
        sitemap_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
          <url>
            <loc>https://www.myscheme.gov.in/schemes/krishi-irrigation-grant</loc>
            <lastmod>2026-12-17</lastmod>
          </url>
        </urlset>"""

        with self.SessionFactory() as db:
            ensure_default_sources(db)
            for src in db.scalars(select(SchemeSource)).all():
                src.is_enabled = False
            db.add_all(
                [
                    SchemeSource(
                        source_key="broken-rss",
                        name="Broken RSS",
                        government_level="central",
                        department="Test",
                        source_url="https://pib.gov.in/broken.xml",
                        source_type="rss",
                        is_enabled=True,
                    ),
                    SchemeSource(
                        source_key="timeout-source",
                        name="Timeout Source",
                        government_level="central",
                        department="Test",
                        source_url="https://agriwelfare.gov.in/timeout",
                        source_type="html_announcement",
                        is_enabled=True,
                    ),
                    SchemeSource(
                        source_key="working-sitemap",
                        name="Working Sitemap",
                        government_level="central",
                        department="MyScheme",
                        source_url="https://www.myscheme.gov.in/sitemap.xml",
                        source_type="sitemap",
                        is_enabled=True,
                    ),
                ]
            )
            db.commit()

            def _mixed_fetcher(url: str, _timeout: float) -> str:
                if "broken.xml" in url:
                    return "<rss><channel><item><title>Unclosed"
                if "timeout" in url:
                    raise TimeoutError("Timed out")
                return sitemap_xml

            run = run_discovery_cycle(db, trigger_type="manual", fetcher=_mixed_fetcher)
            self.assertEqual(run.status, "completed_with_errors")
            self.assertEqual(run.sources_checked, 3)
            self.assertEqual(run.sources_failed, 2)
            self.assertEqual(run.candidates_created, 1)

            runs_resp = list_discovery_runs_endpoint(limit=10, offset=0, _admin=self.admin, db=db)
            self.assertEqual(len(runs_resp.runs), 1)
            self.assertEqual(runs_resp.scheduler["timezone"], "Asia/Kolkata")

    def test_authorization_overlap_and_scheduler(self) -> None:
        paths = set(app.openapi()["paths"].keys())
        for expected in [
            "/api/admin/scheme-discovery/run",
            "/api/admin/scheme-discovery/candidates",
            "/api/admin/scheme-discovery/candidates/{candidate_id}",
            "/api/admin/scheme-discovery/sources",
            "/api/admin/scheme-discovery/sources/{source_id}",
            "/api/admin/scheme-discovery/runs",
        ]:
            self.assertIn(expected, paths)

        with self.assertRaises(HTTPException) as farmer_ctx:
            require_roles("admin")(self.farmer_user)
        self.assertEqual(farmer_ctx.exception.status_code, 403)

        with self.assertRaises(HTTPException) as officer_ctx:
            require_roles("admin")(self.officer)
        self.assertEqual(officer_ctx.exception.status_code, 403)

        with self.SessionFactory() as db:
            db.add(DiscoveryRun(trigger_type="manual", status="running"))
            db.commit()
            with self.assertRaises(HTTPException) as overlap_ctx:
                trigger_discovery_run_endpoint(_admin=self.admin, db=db)
            self.assertEqual(overlap_ctx.exception.status_code, 409)

        # Scheduler next run calculation in Asia/Kolkata
        ist = resolve_timezone("Asia/Kolkata")
        before_target = datetime(2026, 12, 17, 5, 30, tzinfo=ist)
        next_same_day = compute_next_run_at(before_target, daily_time="06:00", timezone_name="Asia/Kolkata")
        self.assertEqual(next_same_day.day, 17)
        self.assertEqual(next_same_day.hour, 6)

        after_target = datetime(2026, 12, 17, 7, 0, tzinfo=ist)
        next_day = compute_next_run_at(after_target, daily_time="06:00", timezone_name="Asia/Kolkata")
        self.assertEqual(next_day.day, 18)

        # Prevent duplicate scheduler start
        sched = DailyDiscoveryScheduler()
        try:
            self.assertTrue(sched.start())
            self.assertFalse(sched.start())
            self.assertTrue(sched.is_running())
        finally:
            sched.stop()
            self.assertFalse(sched.is_running())

        # Verify manual trigger endpoint works when mocked
        with self.SessionFactory() as db:
            with patch(
                "app.routers.discovery_admin.run_discovery_cycle",
                return_value=DiscoveryRun(
                    id=99,
                    trigger_type="manual",
                    status="completed",
                    started_at=before_target,
                    completed_at=before_target,
                    sources_checked=1,
                    sources_failed=0,
                    candidates_created=0,
                    candidates_updated=0,
                    duplicates_skipped=0,
                    error_summary="",
                    created_at=before_target,
                ),
            ):
                resp = trigger_discovery_run_endpoint(_admin=self.admin, db=db)
                self.assertEqual(resp.id, 99)
                self.assertEqual(resp.status, "completed")

    def test_relevance_filtering_and_html_nav_footer_exclusion(self) -> None:
        # 1. Exact failing RTI login case rejected
        self.assertFalse(
            _is_relevant_announcement(
                "ಮಾಹಿತಿ ಹಕ್ಕು",
                "",
                "https://kkisan.karnataka.gov.in/Rti/Login_Pg.aspx",
            )
        )
        # 2. Login and registration links rejected
        self.assertFalse(
            _is_relevant_announcement(
                "Farmer Portal Login",
                "Sign in to farmer account",
                "https://raitamitra.karnataka.gov.in/login",
            )
        )
        self.assertFalse(
            _is_relevant_announcement(
                "Farmer Registration",
                "New farmer registration",
                "https://fruits.karnataka.gov.in/register.aspx",
            )
        )
        # 3. Generic navigation links rejected
        self.assertFalse(
            _is_relevant_announcement(
                "Contact Us",
                "Department contact details",
                "https://agriwelfare.gov.in/contact-us",
            )
        )
        self.assertFalse(
            _is_relevant_announcement(
                "Home",
                "Main portal",
                "https://pib.gov.in/",
            )
        )
        # 4. Valid English agricultural scheme announcement accepted
        self.assertTrue(
            _is_relevant_announcement(
                "New Crop Insurance Subsidy Scheme for Karnataka Farmers",
                "Financial assistance under crop insurance scheme.",
                "https://raitamitra.karnataka.gov.in/schemes/crop-insurance-2026",
            )
        )
        # 5. Valid Kannada agricultural scheme announcement accepted
        self.assertTrue(
            _is_relevant_announcement(
                "ರೈತರಿಗೆ ಕೃಷಿ ನೀರಾವರಿ ಸಹಾಯಧನ ಯೋಜನೆ",
                "ಕರ್ನಾಟಕ ರೈತರಿಗೆ ಹನಿ ನೀರಾವರಿ ಸಬ್ಸಿಡಿ ಯೋಜನೆ ಪ್ರಕಟಣೆ",
                "https://raitamitra.karnataka.gov.in/schemes/irrigation-ka-2026",
            )
        )

        # Nav and footer links inside HTML are ignored even if they mention scheme keywords
        html_doc = """
        <html><body>
          <nav><a href="/schemes/nav-farmer-scheme">Nav Farmer Scheme Link</a></nav>
          <main>
            <a href="/Rti/Login_Pg.aspx">ಮಾಹಿತಿ ಹಕ್ಕು</a>
            <a href="/login">Farmer Login</a>
            <a href="/schemes/drip-subsidy-2026">Karnataka Farmer Drip Irrigation Subsidy Scheme 2026</a>
          </main>
          <footer><a href="/privacy-policy">Privacy Policy for Farmer Scheme</a></footer>
        </body></html>
        """
        items, _next = parse_html_content(html_doc, "https://raitamitra.karnataka.gov.in")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].title, "Karnataka Farmer Drip Irrigation Subsidy Scheme 2026")

    def test_duplicate_handling_same_page_cross_page_and_integrity_recovery(self) -> None:
        page1 = """<html><body>
          <a href="/schemes/raitha-subsidy-2026">Karnataka Farmer Irrigation Subsidy Scheme 2026</a>
          <a href="/schemes/raitha-subsidy-2026">Karnataka Farmer Irrigation Subsidy Scheme 2026</a>
          <a href="/schemes/page2" rel="next">Next</a>
        </body></html>"""
        page2 = """<html><body>
          <a href="/schemes/raitha-subsidy-2026">Karnataka Farmer Irrigation Subsidy Scheme 2026</a>
          <a href="/schemes/seed-grant-2026">Certified Seed Grant Programme for Farmers 2026</a>
        </body></html>"""

        with self.SessionFactory() as db:
            ensure_default_sources(db)
            for src in db.scalars(select(SchemeSource)).all():
                src.is_enabled = False
            src = SchemeSource(
                source_key="multi-page-html",
                name="Multi Page HTML",
                government_level="karnataka",
                department="Karnataka Agriculture",
                source_url="https://raitamitra.karnataka.gov.in/schemes",
                source_type="html_announcement",
                is_enabled=True,
            )
            db.add(src)
            db.commit()

            def _multi_fetcher(url: str, _timeout: float) -> str:
                return page2 if "page2" in url else page1

            # 6 & 7. Same-page and cross-page duplicates do not fail or duplicate rows
            run1 = run_discovery_cycle(db, trigger_type="manual", fetcher=_multi_fetcher)
            self.assertEqual(run1.status, "completed")
            self.assertEqual(run1.candidates_created, 2)
            self.assertEqual(run1.duplicates_skipped, 1)

            # 8. Repeated run detects duplicates cleanly
            run2 = run_discovery_cycle(db, trigger_type="manual", fetcher=_multi_fetcher)
            self.assertEqual(run2.candidates_created, 0)
            self.assertEqual(run2.duplicates_skipped, 3)

            # 9. Direct IntegrityError during insert is recovered via savepoint without crashing
            now = datetime(2026, 12, 17, tzinfo=resolve_timezone("Asia/Kolkata"))
            bad_dup = ParsedAnnouncement(
                title="Certified Seed Grant Programme for Farmers 2026",
                summary="Different summary forcing insert path if caches empty",
                source_url="https://raitamitra.karnataka.gov.in/schemes/seed-grant-2026",
                published_at=None,
                source_excerpt="Seed grant",
            )
            # Empty in-memory caches and patch scalar to simulate race/collation IntegrityError
            with patch.object(db, "scalar", return_value=None):
                outcome = _upsert_candidate(db, src, bad_dup, [], now, {}, {})
                self.assertEqual(outcome, "duplicate")

    def test_malformed_candidate_isolation_in_cycle(self) -> None:
        with self.SessionFactory() as db:
            ensure_default_sources(db)
            for src in db.scalars(select(SchemeSource)).all():
                src.is_enabled = False
            db.add(
                SchemeSource(
                    source_key="isolation-source",
                    name="Isolation Source",
                    government_level="central",
                    department="MoAFW",
                    source_url="https://agriwelfare.gov.in/list",
                    source_type="html_announcement",
                    is_enabled=True,
                )
            )
            db.commit()

            mixed_items = [
                ParsedAnnouncement(
                    title="",
                    summary="Invalid empty title",
                    source_url="https://agriwelfare.gov.in/bad",
                    published_at=None,
                    source_excerpt="",
                ),
                ParsedAnnouncement(
                    title="Valid National Farmer Micro-Irrigation Subsidy Scheme",
                    summary="Subsidy for farmers",
                    source_url="https://agriwelfare.gov.in/schemes/micro-irrigation",
                    published_at=None,
                    source_excerpt="Micro-irrigation subsidy",
                ),
            ]
            with patch(
                "app.services.scheme_discovery_agent._fetch_and_parse_source",
                return_value=mixed_items,
            ):
                run = run_discovery_cycle(db, trigger_type="manual")
                self.assertEqual(run.status, "completed")
                self.assertEqual(run.candidates_created, 1)
                self.assertEqual(
                    db.scalar(select(SchemeDiscovery).where(SchemeDiscovery.title == mixed_items[1].title)).title,
                    mixed_items[1].title,
                )

    def test_table_row_download_link_and_sitemapindex_extraction(self) -> None:
        table_html = """<html><body>
          <table>
            <tr>
              <td>Pradhan Mantri Kisan Samman Nidhi Farmer Subsidy Scheme</td>
              <td><a href="/storage/pdf-files/pmkisan.docx">Download (DOCX, 42.9 KB)</a></td>
            </tr>
            <tr>
              <td>ಕೃಷಿ ವಿಸ್ತರಣಾ ಉಪ ಅಭಿಯಾನ ರೈತ ಯೋಜನೆ</td>
              <td><a href="/storage/pdf-files/extension.docx">Download (DOCX, 63.15 KB)</a></td>
            </tr>
          </table>
        </body></html>"""
        items, _ = parse_html_content(table_html, "https://raitamitra.karnataka.gov.in/128/scheme--details/en")
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0].title, "Pradhan Mantri Kisan Samman Nidhi Farmer Subsidy Scheme")
        self.assertEqual(items[1].title, "ಕೃಷಿ ವಿಸ್ತರಣಾ ಉಪ ಅಭಿಯಾನ ರೈತ ಯೋಜನೆ")

        sitemap_index = """<?xml version="1.0" encoding="UTF-8"?>
        <sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
          <sitemap><loc>https://www.myscheme.gov.in/sitemap-schemes.xml</loc></sitemap>
        </sitemapindex>"""
        child_urlset = """<?xml version="1.0" encoding="UTF-8"?>
        <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
          <url><loc>https://www.myscheme.gov.in/schemes/krishi-irrigation-subsidy-scheme</loc></url>
        </urlset>"""

        with self.SessionFactory() as db:
            ensure_default_sources(db)
            for src in db.scalars(select(SchemeSource)).all():
                src.is_enabled = False
            db.add(
                SchemeSource(
                    source_key="sitemap-index-test",
                    name="Sitemap Index Test",
                    government_level="central",
                    department="Test",
                    source_url="https://www.myscheme.gov.in/sitemap.xml",
                    source_type="sitemap",
                    is_enabled=True,
                )
            )
            db.commit()

            def _sm_fetcher(url: str, _timeout: float) -> str:
                return child_urlset if "sitemap-schemes" in url else sitemap_index

            run = run_discovery_cycle(db, trigger_type="manual", fetcher=_sm_fetcher)
            self.assertEqual(run.status, "completed")
            self.assertEqual(run.candidates_created, 1)


if __name__ == "__main__":
    unittest.main()
