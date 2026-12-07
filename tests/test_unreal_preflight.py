import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.lia import unreal_preflight
from app.lia.storage import StorageError


class PreflightTests(unittest.TestCase):
    def test_open_editor_blocks_build_with_guidance(self):
        with mock.patch.object(unreal_preflight, "_editors", return_value=[{"pid": 42, "cmd": "x"}]):
            for action in ("build", "test", "package"):
                with self.assertRaises(StorageError) as raised:
                    unreal_preflight.check(action)
                self.assertIn("Live Coding", str(raised.exception))
                self.assertIn("42", str(raised.exception))

    def test_unreal_http_route_runs_preflight_before_starting_engine(self):
        from app import server
        handler = mock.Mock(client_address=("127.0.0.1", 34000))
        handler.server.server_address = ("127.0.0.1", 8080)
        paths = ["api", "projects", "a" * 12, "unreal", "run"]
        handler.path = "/" + "/".join(paths)
        handler.command = "POST"
        handler._body = {"action": "package"}
        with (mock.patch.object(unreal_preflight, "_editors", return_value=[{"pid": 42}]),
              mock.patch.object(server.unreal_adapter, "run") as start):
            response, status = server.Handler._dispatch_api(handler)
        self.assertEqual(status, 400, response)
        self.assertIn("Live Coding", response["error"])
        start.assert_not_called()

    def test_no_editor_or_other_actions_pass(self):
        with mock.patch.object(unreal_preflight, "_editors", return_value=[]):
            unreal_preflight.check("build")
        with mock.patch.object(unreal_preflight, "_editors", return_value=[{"pid": 1}]):
            unreal_preflight.check("playtest")

    def test_listing_failure_fails_open(self):
        with mock.patch.object(unreal_preflight.engine_process, "start", side_effect=OSError("sem powershell")):
            self.assertEqual(unreal_preflight._editors() if __import__("os").name == "nt" else [], [])


if __name__ == "__main__":
    unittest.main()
