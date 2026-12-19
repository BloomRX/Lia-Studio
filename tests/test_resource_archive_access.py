"""Selective catalog asset staging against disposable ZIP, RAR and 7Z fixtures."""
from contextlib import closing, nullcontext
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import struct
import subprocess
import sys
import tempfile
from unittest import TestCase, main, skipUnless
from unittest.mock import patch
import zipfile
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.lia import assets, engine_process, planning, resource_admission, resource_archive, resource_catalog
from app.lia.storage import Storage, StorageError


CONTENT = b"Lia Studio disposable asset fixture\n"
MEMBER = "Stage/selected.fbx"
OTHER = "Stage/ignored.fbx"


def rar_fixture(path):
    """RAR4 with two uncompressed files and checked headers, no external creator."""
    def header(kind, flags, data):
        body = struct.pack("<BHH", kind, flags, len(data) + 7) + data
        return struct.pack("<H", zlib.crc32(body) & 0xFFFF) + body

    def stored(name, payload):
        filename = name.encode("ascii")
        fields = struct.pack("<IIBIIBBHI", len(payload), len(payload), 3, zlib.crc32(payload),
                             0, 20, 0x30, len(filename), 0o100644)
        return header(0x74, 0x8000, fields + filename) + payload

    path.write_bytes(b"Rar!\x1a\x07\x00" + header(0x73, 0, b"\x00" * 6)
                     + stored(MEMBER, CONTENT) + stored(OTHER, b"never extracted") + header(0x7B, 0, b""))


class ResourceArchiveTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.store = Storage(self.root / "studio")
        self.game = self.root / "game"
        self.game.mkdir()
        descriptor = self.game / "fixture.uproject"
        descriptor.write_text("{}", encoding="utf-8")
        self.pid = self.store.create_project("fixture", source={"engine": "unreal", "descriptor": str(descriptor)})["id"]
        module = planning.create_module(self.store, self.pid, {"name": "Assets fixture"})
        self.target = "module:" + module["id"]
        self.catalog = self.root / "catalog.sqlite"
        schema = """
            PRAGMA user_version=3;
            CREATE TABLE resources(id TEXT PRIMARY KEY, name TEXT, kind TEXT, category TEXT,
                compatibility TEXT, availability TEXT, acquisition TEXT, license TEXT, rights_class TEXT,
                active INTEGER, size INTEGER, mtime_ns INTEGER, details TEXT, path TEXT, format TEXT, parent_id TEXT);
            CREATE TABLE rights(id TEXT, layer TEXT, status TEXT, terms_url TEXT, evidence TEXT);
        """
        with closing(sqlite3.connect(self.catalog)) as db, db:
            db.executescript(schema)
        self.enterContext(patch.dict(os.environ, {resource_catalog.ENV_PATH: str(self.catalog)}))
        self.admission = self.enterContext(patch.object(resource_admission, "reserve", side_effect=lambda _: nullcontext()))

    def zip_archive(self, entries=None):
        archive = self.root / "bundle.zip"
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as handle:
            for name, data in entries or [(MEMBER, CONTENT), (OTHER, b"never extracted")]:
                handle.writestr(name, data)
        return archive

    def register(self, archive, *, member=MEMBER, acquisition="owner_attested", documentary=False, limit=None):
        info = archive.stat()
        with closing(sqlite3.connect(self.catalog)) as db, db:
            db.execute("DELETE FROM resources")
            db.execute("DELETE FROM rights")
            db.execute("INSERT INTO resources VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       ("parent", "Fixture library", "package", "model_3d", "UE5", "local", acquisition, None,
                        "RESEARCH_ONLY", 1, info.st_size, info.st_mtime_ns, None, str(archive), archive.suffix[1:], None))
            db.execute("INSERT INTO resources VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       ("member", "Fixture asset", "component", "model_3d", "UE5", "in_archive", acquisition,
                        "fixture terms" if documentary else None, "RESEARCH_ONLY", 1, limit, None,
                        json.dumps({"member": member, "crc32": None}), None, "fbx", "parent"))
            if documentary:
                db.execute("INSERT INTO rights VALUES(?,?,?,?,?)",
                           ("member", "asset", "verified", "https://example.invalid/terms", "fixture evidence"))
        resource = resource_catalog.lookup("member")
        return assets.link_resource(self.store, self.pid, {"resource_id": "member", "revision": resource["revision"],
                                                          "target_ref": self.target, "confirm": True})

    def materialize(self, link):
        return assets.materialize_resource(self.store, self.pid, link["id"], {"confirm": True})

    def check_asset(self, result, archive, before):
        staged = Path(result["staged_path"])
        self.assertTrue(staged.is_relative_to(self.store.projects_dir))
        self.assertEqual(staged.read_bytes(), CONTENT)
        self.assertEqual(result["sha256"], hashlib.sha256(CONTENT).hexdigest())
        self.assertEqual(result["bytes"], len(CONTENT))
        self.assertEqual({p.name for p in staged.parent.iterdir()}, {"selected.fbx", "receipt.json"})
        self.assertEqual(archive.read_bytes(), before)
        self.assertEqual([p.name for p in self.game.iterdir()], ["fixture.uproject"])
        self.assertNotIn(str(archive), json.dumps(result))
        self.assertIs(result["engine_integrated"], False)

    def test_zip_stages_only_selected_asset_and_recovers_receipt(self):
        archive = self.zip_archive()
        link = self.register(archive, limit=len(CONTENT))
        original = archive.read_bytes()
        catalog = self.catalog.read_bytes()
        result = self.materialize(link)
        self.check_asset(result, archive, original)
        self.assertEqual(result["acquisition"], "owner_attested")
        self.assertEqual(result["verified_license_layers"], [])
        self.assertEqual(result["purpose"], "private_local_review")
        self.assertEqual(result["archive_format"], "zip")
        self.admission.assert_called_once_with("archive")
        self.assertEqual(self.catalog.read_bytes(), catalog)
        self.store = Storage(self.store.projects_dir)
        self.assertEqual(self.materialize(link), {**result, "reused": True})
        self.admission.assert_called_once()
        Path(result["staged_path"]).write_bytes(b"altered")
        with self.assertRaisesRegex(StorageError, "integridade"):
            self.materialize(link)

    @skipUnless(os.name == "nt", "backend Windows")
    def test_rar_stages_only_selected_asset_and_distinguishes_documentary_rights(self):
        archive = self.root / "bundle.rar"
        rar_fixture(archive)
        link = self.register(archive, documentary=True)
        original = archive.read_bytes()
        result = self.materialize(link)
        self.check_asset(result, archive, original)
        self.assertEqual(result["archive_format"], "rar")
        self.assertEqual(result["acquisition"], "owner_attested")
        self.assertEqual(result["verified_license_layers"], ["asset"])

    @skipUnless(os.name == "nt", "backend Windows")
    def test_7z_stages_only_selected_asset_using_system_reader(self):
        archive = self.root / "bundle.7z"
        (self.root / "Stage").mkdir()
        (self.root / MEMBER).write_bytes(CONTENT)
        (self.root / OTHER).write_bytes(b"never extracted")
        subprocess.run([str(resource_archive._system_tar()), "-c", "--format=7zip", "-f", str(archive), MEMBER, OTHER],
                       cwd=self.root, check=True, capture_output=True, timeout=20)
        original = archive.read_bytes()
        link = self.register(archive)
        result = self.materialize(link)
        self.check_asset(result, archive, original)
        self.assertEqual(result["archive_format"], "7z")

    def test_scope_and_acquisition_are_checked_before_a_write(self):
        archive = self.zip_archive()
        link = self.register(archive, acquisition="unknown")
        with self.assertRaisesRegex(StorageError, "aquisição"):
            self.materialize(link)
        with self.assertRaisesRegex(StorageError, "confirme"):
            assets.materialize_resource(self.store, self.pid, link["id"], {"confirm": True, "path": str(archive)})
        self.assertFalse((self.store.projects_dir / ".resource-staging").exists())
        self.admission.assert_not_called()

    def test_rejects_escaping_members_special_names_and_executable_extensions(self):
        cases = ("../fixture.fbx", "C:/fixture.fbx", "/fixture.fbx", "Stage/AUX.fbx",
                 "Stage/a.fbx:stream", "Stage/fixture.exe")
        for name in cases:
            with self.subTest(name=name), self.assertRaises(StorageError):
                resource_archive.member_name(name)
        archive = self.zip_archive()
        link = self.register(archive, member="../selected.fbx")
        with self.assertRaisesRegex(StorageError, "caminho"):
            self.materialize(link)
        self.assertFalse((self.store.projects_dir / ".resource-staging").exists())

    def test_rejects_zip_link_and_duplicate_member_names(self):
        symlink = zipfile.ZipInfo(MEMBER)
        symlink.create_system = 3
        symlink.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive = self.zip_archive([(symlink, b"target"), (OTHER, CONTENT)])
        link = self.register(archive)
        with self.assertRaisesRegex(StorageError, "arquivo regular"):
            self.materialize(link)
        self.zip_archive([(MEMBER, CONTENT), (MEMBER.upper(), b"ambiguous Windows name")])
        with closing(sqlite3.connect(self.catalog)) as db, db:
            db.execute("UPDATE resources SET size=?,mtime_ns=? WHERE id='parent'",
                       (archive.stat().st_size, archive.stat().st_mtime_ns))
        with self.assertRaisesRegex(StorageError, "ambíguos"):
            self.materialize(link)
        publish = self.store.projects_dir / ".resource-staging" / self.pid
        self.assertEqual(list(publish.iterdir()), [])

    def test_archive_change_and_over_limit_leave_no_partial_publication(self):
        archive = self.zip_archive()
        link = self.register(archive)
        with patch.object(resource_archive, "MAX_BYTES", len(CONTENT) - 1):
            with self.assertRaisesRegex(StorageError, "tamanho"):
                self.materialize(link)
        with archive.open("ab") as stream:
            stream.write(b"changed")
        with self.assertRaisesRegex(StorageError, "pacote mudou"):
            self.materialize(link)
        publish = self.store.projects_dir / ".resource-staging" / self.pid
        self.assertEqual(list(publish.iterdir()), [])

    @skipUnless(os.name == "nt", "Windows Job")
    def test_reader_job_rejects_memory_beyond_its_limit(self):
        script = "try:\n bytearray(128 * 1024**2)\nexcept MemoryError:\n print('job-limit')\n"
        reader = engine_process.start([sys.executable, "-I", "-S", "-c", script], self.root, engine_process.minimal_env(),
                                      memory_limit_bytes=64 * 1024**2)
        result = reader.wait(timeout=20)
        self.assertEqual(result["exit_code"], 0)
        self.assertEqual(result["stdout"].strip(), "job-limit")


if __name__ == "__main__":
    main(verbosity=2)
