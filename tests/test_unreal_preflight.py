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

    def test_no_editor_or_other_actions_pass(self):
        with mock.patch.object(unreal_preflight, "_editors", return_value=[]):
            unreal_preflight.check("build")
        with mock.patch.object(unreal_preflight, "_editors", return_value=[{"pid": 1}]):
            unreal_preflight.check("playtest")

    def test_listing_failure_fails_open(self):
        with mock.patch("subprocess.run", side_effect=OSError("sem powershell")):
            self.assertEqual(unreal_preflight._editors() if __import__("os").name == "nt" else [], [])


if __name__ == "__main__":
    unittest.main()
