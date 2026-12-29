import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from app.lia.coord.conductor_client import ConductorClient


class CatalogTest(unittest.TestCase):
    def test_reuse_staged_version_and_reject_package_mutation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "packages").mkdir()
            package = root / "packages/fixture.lia-capability"
            package.write_bytes(b"fixture")
            entry = {"id": "fixture", "package": "packages/fixture.lia-capability",
                     "version": "0.2.1", "treeHash": "a" * 64}
            data = {
                "index.json": {"schemaVersion": 1, "scope": "active", "capabilities": [entry]},
                "skill-lock.json": {"lockVersion": 1, "capabilityId": "fixture",
                                    "treeSha256": entry["treeHash"], "version": entry["version"],
                                    "packageSha256": hashlib.sha256(package.read_bytes()).hexdigest()},
                "runtime.json": {"protocol": 1, "repository": "BloomRX/Lia-Conductor",
                                 "capability_id": "fixture", "package": entry["package"],
                                 "version": entry["version"], "sha256": "b" * 64},
            }
            for filename, value in data.items():
                (root / filename).write_text(json.dumps(value), encoding="utf-8")
            client = ConductorClient(Path(__file__), home=root)
            client.call = Mock(return_value={"version": "0.2.1", "installed": True})
            self.assertTrue(client.provision(root)["reused"])
            client.call.assert_called_once_with("discover")
            client.call.reset_mock()
            client.call.side_effect = [{"version": "0.2.0", "installed": True}, {"installed_version": "0.2.1"}]
            self.assertFalse(client.provision(root)["reused"])
            client.call.assert_called_with("fetch", "0.2.1", "--sha256", "b" * 64)
            client.call.reset_mock()
            client.call.side_effect = None
            client.call.return_value = {"installed": False, "external_installation": {"queue": "external"}}
            self.assertTrue(client.provision(root)["adoption_required"])
            client.call.assert_called_once_with("discover")
            package.write_bytes(b"tampered")
            with self.assertRaisesRegex(ValueError, "checksum"):
                client.provision(root)


if __name__ == "__main__":
    unittest.main()
