import importlib.util
import io
import json
from pathlib import Path
import urllib.error
import unittest
from unittest import mock

MODULE_PATH = Path(__file__).with_name("dispatch_child_builds.py")
SPEC = importlib.util.spec_from_file_location("dispatch_child_builds", MODULE_PATH)
dispatcher = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(dispatcher)


class FakeResponse:
    status = 204

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class DispatchRetryTests(unittest.TestCase):
    def test_503_then_success(self):
        err = urllib.error.HTTPError("u", 503, "bad", {}, io.BytesIO(b"boom"))
        with mock.patch.object(
            dispatcher.urllib.request, "urlopen", side_effect=[err, FakeResponse()]
        ) as m, mock.patch.object(dispatcher.time, "sleep"):
            dispatcher.dispatch("tok", "o/r", "build.yml", "main")
        self.assertEqual(m.call_count, 2)

    def test_403_not_retried_and_keeps_error_message(self):
        err = urllib.error.HTTPError(
            "u", 403, "forbidden", {}, io.BytesIO(b'{"message":"no access"}')
        )
        with mock.patch.object(dispatcher.urllib.request, "urlopen", side_effect=err) as m, mock.patch.object(
            dispatcher.time, "sleep"
        ):
            with self.assertRaises(RuntimeError) as ctx:
                dispatcher.dispatch("tok", "o/r", "build.yml", "main")
        self.assertIn("403", str(ctx.exception))
        self.assertEqual(m.call_count, 1)

    def test_main_continues_past_one_failing_child(self):
        workflows = [
            {"repository": "Piracola/A", "workflow": "build.yml", "ref": "main"},
            {"repository": "Piracola/B", "workflow": "build.yml", "ref": "main"},
        ]
        with mock.patch.dict(
            dispatcher.os.environ,
            {"CHILD_REPO_TOKEN": "tok", "CHILD_WORKFLOWS": json.dumps(workflows)},
            clear=False,
        ), mock.patch.object(
            dispatcher, "dispatch", side_effect=[RuntimeError("403"), None]
        ) as m:
            with self.assertRaises(RuntimeError):
                dispatcher.main()
        self.assertEqual(m.call_count, 2)


if __name__ == "__main__":
    unittest.main()
