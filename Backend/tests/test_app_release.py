import os
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from app.core.app_release import app_release


class PublishedAppRelease(TestCase):
    def test_defaults_point_to_current_public_apk_without_forcing_an_upgrade(self):
        with patch.dict(os.environ, {}, clear=True):
            release = app_release()
        self.assertEqual(release["latest"], "1.3.38")
        self.assertEqual(release["min_supported"], "0.0.0")
        self.assertIn("103A0tssrH_XHg8CxUWLfOEhPS_py8TIF", release["url"])
        # The real download button and API default must retain the same file ID.
        home = Path(__file__).resolve().parents[2] / "FrontEnd" / "index.html"
        self.assertIn(release["url"].split("/")[5], home.read_text(encoding="utf-8"))

    def test_operator_overrides_are_kept(self):
        configured = {
            "APP_LATEST_VERSION": "2.0.0", "APP_MIN_VERSION": "1.5.0",
            "APP_DOWNLOAD_URL": "https://example.net/app.apk", "APP_UPDATE_NOTES": "تحديث",
        }
        with patch.dict(os.environ, configured, clear=True):
            self.assertEqual(app_release(), {
                "latest": "2.0.0", "min_supported": "1.5.0",
                "url": "https://example.net/app.apk", "notes": "تحديث",
            })


    def test_explicitly_empty_url_disables_prompt(self):
        with patch.dict(os.environ, {"APP_DOWNLOAD_URL": ""}, clear=True):
            self.assertEqual(app_release()["url"], "")
