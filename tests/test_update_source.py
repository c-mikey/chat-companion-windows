import json
import unittest
from io import BytesIO
from unittest.mock import patch

from app import update


class UpdateSourceTests(unittest.TestCase):
    def check(self, current, tag):
        payload = json.dumps({"tag_name": tag, "html_url": "https://example.com/release"}).encode()
        with patch("urllib.request.urlopen", return_value=BytesIO(payload)) as open_url:
            result = update.check_latest(current)
        open_url.assert_called_once()
        return result

    def test_source_checks_only_newer_release(self):
        self.assertEqual(self.check("0.2.1-dev", "v0.2.2"), ("0.2.2", "https://example.com/release"))
        for tag in ("v0.2.1", "v0.2.1.0", "v0.2.0"):
            with self.subTest(tag=tag):
                self.assertIsNone(self.check("0.2.1-dev", tag))

    def test_release_versions_still_work(self):
        self.assertEqual(self.check("1.2.3", "v1.3.0"), ("1.3.0", "https://example.com/release"))
        self.assertIsNone(self.check("1.2.3", "1.2.3"))
        self.assertIsNone(self.check("1.2.3", "1.2.3.0"))

    def test_remote_tags_are_strict(self):
        for tag in ("v9.0.0-dev", "v9.0.0-rc1", "v９.０.０", "v9.0.0+build"):
            with self.subTest(tag=tag):
                self.assertIsNone(self.check("0.2.1-dev", tag))

    def test_unknown_or_invalid_current_never_requests(self):
        for current in ("0.0.0-dev", "0.00.000-dev", "dev", "1.2-dev", "1.2.3-rc1", "1.2.3-dev-extra"):
            with self.subTest(current=current), patch("urllib.request.urlopen") as open_url:
                self.assertIsNone(update.parse_current_version(current))
                self.assertIsNone(update.check_latest(current))
                open_url.assert_not_called()

    def test_offline_error_is_silent(self):
        with patch("urllib.request.urlopen", side_effect=OSError("offline")):
            self.assertIsNone(update.check_latest("0.2.1-dev"))


if __name__ == "__main__":
    unittest.main()
