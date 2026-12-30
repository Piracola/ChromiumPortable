import importlib.util
import io
import tempfile
import urllib.error
import unittest
from pathlib import Path
from unittest import mock

MODULE_PATH = Path(__file__).with_name("update_chrome_plus.py")
SPEC = importlib.util.spec_from_file_location("update_chrome_plus", MODULE_PATH)
updater = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(updater)


def http_error(code):
    return urllib.error.HTTPError("https://example.invalid", code, "err", {}, io.BytesIO(b""))


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class UpdaterRetryTests(unittest.TestCase):
    def test_rebuild_trigger_files_cover_runtime_assets(self):
        self.assertTrue(updater.is_rebuild_needed(["lz32-x64.dll"]))
        self.assertTrue(updater.is_rebuild_needed(["setdll.exe"]))
        self.assertTrue(updater.is_rebuild_needed(["chrome++.ini"]))
        self.assertFalse(updater.is_rebuild_needed(["README.md"]))
        self.assertFalse(updater.is_rebuild_needed(["LICENSE.txt"]))

    def test_retries_503_then_succeeds(self):
        responses = [http_error(503), http_error(502), FakeResponse(b'{"tag_name": "1.0"}')]
        with mock.patch.object(updater.urllib.request, "urlopen", side_effect=responses) as m, mock.patch.object(
            updater.time, "sleep"
        ):
            result = updater.request_json("https://example.invalid/api")
        self.assertEqual(result["tag_name"], "1.0")
        self.assertEqual(m.call_count, 3)

    def test_404_is_not_retried(self):
        with mock.patch.object(updater.urllib.request, "urlopen", side_effect=http_error(404)) as m:
            with self.assertRaises(urllib.error.HTTPError):
                updater.request_json("https://example.invalid/api")
        self.assertEqual(m.call_count, 1)

    def test_incomplete_read_during_body_is_retried(self):
        import http.client
        with mock.patch.object(
            updater.urllib.request,
            "urlopen",
            side_effect=[http.client.IncompleteRead(b"part"), FakeResponse(b'{"tag_name": "2.0"}')],
        ) as m, mock.patch.object(updater.time, "sleep"):
            result = updater.request_json("https://example.invalid/api")
        self.assertEqual(result["tag_name"], "2.0")
        self.assertEqual(m.call_count, 2)

    def test_url_error_is_retried_and_exhaustion_raises(self):
        with mock.patch.object(
            updater.urllib.request, "urlopen", side_effect=urllib.error.URLError("reset")
        ) as m, mock.patch.object(updater.time, "sleep"):
            with self.assertRaises(urllib.error.URLError):
                updater.request_json("https://example.invalid/api")
        self.assertEqual(m.call_count, 3)

    def test_download_writes_atomically_and_reports_archive_layout(self):
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "setdll.7z"
            with mock.patch.object(
                updater.urllib.request, "urlopen", return_value=FakeResponse(b"payload")
            ):
                updater.download("https://example.invalid/setdll.7z", dest)
            self.assertEqual(dest.read_bytes(), b"payload")
            self.assertFalse(dest.with_name("setdll.7z.part").exists())

            extract_dir = Path(tmp) / "extract"
            (extract_dir / "x64").mkdir(parents=True)
            (extract_dir / "x64" / "lz32.dll").write_bytes(b"dll")
            (extract_dir / "setdll.exe").write_bytes(b"exe")
            layout = updater.describe_archive_layout(extract_dir)
            self.assertIn("setdll.exe", layout)
            self.assertIn("x64/lz32.dll", layout)


if __name__ == "__main__":
    unittest.main()
