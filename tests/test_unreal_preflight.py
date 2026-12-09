import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.lia import unreal_adapter, unreal_preflight, windows_process_launch


@unittest.skipUnless(os.name == "nt", "mutex Live Coding no Windows")
class PreflightTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.project = root / "game" / "Fixture.uproject"
        self.receipt = unreal_adapter._editor_receipt(self.project, "FixtureEditor")
        self.receipt.parent.mkdir(parents=True)
        self.receipt.write_text(json.dumps({"TargetName": "FixtureEditor", "Platform": "Win64",
            "TargetType": "Editor", "Configuration": "Development",
            "Project": os.path.relpath(self.project, self.receipt.parent),
            "Launch": "$(EngineDir)/Binaries/Win64/UnrealEditor.exe"}), encoding="utf-8")
        self.install = {"verified": True, "root": str(root / "engine")}

    def check(self, build="build", install=None):
        unreal_preflight.check(build, self.project, "FixtureEditor", "Development", install or self.install)

    def test_only_mutex_for_matching_executable_blocks_and_release_allows_resume(self):
        path = Path(self.install["root"]) / unreal_adapter.EDITOR_REL
        name = "Global\\LiveCoding_" + str(path).replace(":", "+").replace("\\", "+")
        api = ctypes.WinDLL("kernel32", use_last_error=True, winmode=0x800)
        bind = windows_process_launch.bind
        mutex = bind(api, "CreateMutexW", wintypes.HANDLE, wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
        close = bind(api, "CloseHandle", wintypes.BOOL, wintypes.HANDLE)
        handle = mutex(None, False, name)
        self.assertTrue(handle, ctypes.get_last_error())
        try:
            self.check(install={**self.install, "root": self.install["root"] + "-other"})
            self.check("test")
            self.check("package")
            with self.assertRaisesRegex(unreal_preflight.LiveCodingActive, "Live Coding"):
                self.check()
        finally:
            close(handle)
        self.check()

    def test_absent_or_mismatched_receipt_defers_to_ubt(self):
        self.receipt.write_text('{"Launch":"$(EngineDir)/Binaries/Win64/UnrealEditor.exe"}', encoding="utf-8")
        with patch.object(unreal_preflight, "_active") as active:
            self.check()
            self.receipt.unlink()
            self.check()
            active.assert_not_called()


if __name__ == "__main__":
    unittest.main()
