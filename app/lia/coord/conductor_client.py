"""Optional Studio consumer of the Conductor CLI/JSON protocol."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys


class ConductorClient:
    def __init__(self, launcher, *, home=None):
        self.launcher = Path(launcher).resolve(strict=True)
        self.home = Path(home).resolve() if home is not None else None

    def call(self, *args):
        command = [sys.executable, "-I", "-B", str(self.launcher)]
        if self.home is not None:
            command += ["--home", str(self.home)]
        result = subprocess.run([*command, *map(str, args)], capture_output=True,
                                encoding="utf-8", errors="replace", timeout=90)
        payload = json.loads(result.stdout)
        if payload.get("protocol") != 1 or result.returncode or payload.get("ok") is not True:
            raise ValueError(payload.get("error", {}).get("message", "Conductor protocol error"))
        return payload["data"]

    def discover(self):
        return self.call("discover")

    def legacy_queue(self, discovered):
        external = discovered.get("external_installation")
        if discovered.get("configured") or not external:
            return None
        # Reuse the existing pinned Studio compatibility check.
        from .alethe import load

        entry = Path(external["entry"]).resolve(strict=True)
        directory = Path(external["queue"]).resolve(strict=True)
        config = json.loads((directory / "conductor.json").read_bytes())
        if Path(config["queue"]).resolve() != directory:
            raise ValueError("legacy Conductor queue binding mismatch")
        load(entry)
        return entry, directory

    def queue_call(self, operation, *args):
        legacy = self.legacy_queue(self.discover())
        if legacy is None:
            return self.call("run", operation, *args)
        entry, directory = legacy
        result = subprocess.run([sys.executable, "-I", "-B", str(entry), "--dir",
                                 str(directory), operation, *map(str, args)], capture_output=True,
                                encoding="utf-8", errors="replace", timeout=90)
        if result.returncode:
            raise ValueError(result.stderr.strip() or "legacy Conductor queue error")
        if operation == "receipts":
            return [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
        return json.loads(result.stdout)

    def provision(self, catalog):
        """Explicit host action. Catalog paths point only to locally pinned metadata."""
        root = Path(catalog)
        descriptor = json.loads((root / "runtime.json").read_bytes())
        index = json.loads((root / "index.json").read_bytes())
        lock = json.loads((root / "skill-lock.json").read_bytes())
        entry = next((e for e in index["capabilities"] if e["id"] == descriptor["capability_id"]), None)
        if (index.get("schemaVersion") != 1 or index.get("scope") != "active" or not entry
                or lock.get("lockVersion") != 1 or lock["capabilityId"] != entry["id"]
                or lock["treeSha256"] != entry["treeHash"]
                or lock["version"] != entry["version"] or lock["version"] != descriptor["version"]
                or entry.get("package") != descriptor["package"]
                or descriptor["protocol"] != 1 or descriptor["repository"] != "BloomRX/Lia-Conductor"
                or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", descriptor["version"])
                or not re.fullmatch(r"[A-Za-z0-9.-]+\.lia-capability", Path(entry["package"]).name)
                or entry["package"] != "packages/" + Path(entry["package"]).name
                or not re.fullmatch(r"[0-9a-f]{64}", descriptor["sha256"])):
            raise ValueError("inconsistent Conductor capability catalog")
        package = root / entry["package"]
        with package.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != lock["packageSha256"]:
                raise ValueError("Conductor capability checksum mismatch")
        installed = self.discover()
        if installed.get("version") == descriptor["version"]:
            return {"reused": True, **installed}
        if installed.get("external_installation") and not installed.get("configured"):
            try:
                legacy = self.legacy_queue(installed)
            except (ValueError, OSError, KeyError, TypeError, ImportError):
                return {"adoption_required": True, **installed}
            if legacy:
                return {"reused": True, "transport": "legacy", **installed}
        # Fetch stages a new version. Activation and scheduling remain operator actions.
        return {"reused": False, **self.call("fetch", descriptor["version"], "--sha256", descriptor["sha256"])}

    def configure(self, request):
        discovered = self.discover()
        if discovered.get("external_installation") and not discovered.get("configured"):
            raise ValueError("existing external queue requires explicit adoption before configuration")
        return self.call("configure", request)

    def authorize(self, mission, project, workflow, chat_ref, brief):
        return self.queue_call("authorize-local", mission, "--project", project, "--workflow", workflow,
                         "--chat-ref", chat_ref, "--brief", brief)

    def track(self, mission, cursor=0):
        return self.queue_call("track", mission, "--after", cursor)

    def receipts(self, mission):
        return self.queue_call("receipts", mission)


def main():
    import argparse

    default = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "LiaConductor" / "conductor.py"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--launcher", type=Path, default=default)
    parser.add_argument("--home", type=Path)
    sub = parser.add_subparsers(dest="operation", required=True)
    sub.add_parser("discover")
    sub.add_parser("provision").add_argument("catalog", type=Path)
    sub.add_parser("configure").add_argument("request", type=Path)
    authorize = sub.add_parser("authorize")
    for field in ("mission", "project", "workflow", "chat_ref", "brief"):
        authorize.add_argument(field)
    track = sub.add_parser("track")
    track.add_argument("mission")
    track.add_argument("--after", type=int, default=0)
    sub.add_parser("receipts").add_argument("mission")
    args = parser.parse_args()
    client = ConductorClient(args.launcher, home=args.home)
    calls = dict(discover=lambda: client.discover(), provision=lambda: client.provision(args.catalog),
                 configure=lambda: client.configure(args.request),
                 authorize=lambda: client.authorize(args.mission, args.project, args.workflow, args.chat_ref, args.brief),
                 track=lambda:  client.track(args.mission, args.after),
                 receipts=lambda: client.receipts(args.mission))
    print(json.dumps(calls[args.operation]()))


if __name__ == "__main__":
    main()
