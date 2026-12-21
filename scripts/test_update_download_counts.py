import importlib.util
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest import mock

MODULE_PATH = Path(__file__).with_name("update_download_counts.py")
SPEC = importlib.util.spec_from_file_location("update_download_counts", MODULE_PATH)
maintenance = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(maintenance)


class TotalDownloadsTests(unittest.TestCase):
    def test_draft_assets_are_ignored_and_live_ids_use_realtime_count(self):
        releases = [
            {
                "draft": False,
                "assets": [
                    {"id": 1, "download_count": 10},
                    {"id": 2, "download_count": 4},
                ],
            },
            {"draft": True, "assets": [{"id": 9, "download_count": 999}]},
        ]
        history = {
            "1": {"downloadCount": 10},
            "2": {"downloadCount": 999},
            "3": {"downloadCount": 7},
        }
        self.assertEqual(maintenance.total_downloads(releases, history), (21, 14, 7, 1))

    def test_snake_case_snapshot_key_is_accepted(self):
        self.assertEqual(
            maintenance.total_downloads([], {"3": {"download_count": 7}}),
            (7, 0, 7, 1),
        )

    def test_release_listing_is_paginated(self):
        calls = []

        def fake_fetch(url, token):
            calls.append(url)
            return [{"id": 1}] * 100 if len(calls) == 1 else [{"id": 2}]

        with mock.patch.object(maintenance, "fetch_json", fake_fetch):
            releases = maintenance.fetch_releases("owner", "repo", "token")
        self.assertEqual(len(releases), 101)
        self.assertIn("page=1", calls[0])
        self.assertIn("page=2", calls[1])

    def test_failed_fetch_keeps_previous_badge(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            site = root / "site.json"
            site.write_text(
                json.dumps({"repos": [{"id": "chrome", "owner": "o", "name": "r"}]}),
                encoding="utf-8",
            )
            out = root / "downloads"
            out.mkdir()
            previous = out / "chrome.json"
            previous.write_text("old", encoding="utf-8")
            stderr = io.StringIO()
            with mock.patch.object(maintenance, "SITE", site), mock.patch.object(
                maintenance, "OUT_DIR", out
            ), mock.patch.object(
                maintenance, "fetch_releases", side_effect=RuntimeError("boom")
            ), redirect_stderr(stderr):
                self.assertEqual(maintenance.main(), 0)
            self.assertEqual(previous.read_text(encoding="utf-8"), "old")
            self.assertIn("保留旧数据", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()

