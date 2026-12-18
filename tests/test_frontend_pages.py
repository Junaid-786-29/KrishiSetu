import asyncio
from pathlib import Path
import unittest

from starlette.requests import Request

from app.main import STATIC_DIR, app, health
from app.routers.pages import (
    dashboard_page,
    onboarding_page,
    profile_confirm_page,
    scheme_detail_page,
    schemes_page,
    welcome_page,
)


def _make_request(path: str) -> Request:
    scope = {
        "type": "http",
        "method": "GET",
        "path": path,
        "headers": [],
        "query_string": b"",
    }
    return Request(scope)


class TestFrontendPages(unittest.TestCase):
    def test_all_six_pages_render(self) -> None:
        pages = [
            (welcome_page(_make_request("/")), "Find agricultural schemes suited to your farm"),
            (onboarding_page(_make_request("/onboarding")), "farmer-onboarding-form"),
            (profile_confirm_page(_make_request("/profile/confirm")), "confirm-summary-list"),
            (dashboard_page(_make_request("/dashboard")), "dash-recommendations"),
            (schemes_page(_make_request("/schemes")), "schemes-list"),
            (scheme_detail_page(_make_request("/schemes/1"), scheme_id=1), 'data-scheme-id="1"'),
        ]
        for response, expected_marker in pages:
            self.assertEqual(response.status_code, 200)
            body = response.body.decode("utf-8")
            self.assertIn("KrishiSetu", body)
            self.assertIn("/static/css/style.css", body)
            self.assertIn("/static/js/app.js", body)
            self.assertIn(expected_marker, body)

    def test_health_and_static_assets_exist(self) -> None:
        result = asyncio.run(health())
        self.assertEqual(result, {"status": "ok"})

        expected_assets = [
            Path("css/style.css"),
            Path("js/api.js"),
            Path("js/i18n.js"),
            Path("js/app.js"),
            Path("js/onboarding.js"),
            Path("js/profile_confirm.js"),
            Path("js/dashboard.js"),
            Path("js/schemes.js"),
            Path("js/scheme_detail.js"),
        ]
        for rel in expected_assets:
            asset_path = STATIC_DIR / rel
            self.assertTrue(asset_path.is_file(), f"Missing static asset: {asset_path}")
            self.assertGreater(asset_path.stat().st_size, 0)

        mount_paths = {getattr(route, "path", None) for route in app.routes}
        self.assertIn("/static", mount_paths)


if __name__ == "__main__":
    unittest.main()
