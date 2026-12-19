"""B11u em processos distintos da C0. O índice continua sendo um substituto."""
import sys
from pathlib import Path

POINTS = ("before_rename", "after_rename", "P1", "P2", "P3", "P4")


def run():
    # Um lease por queda, mantido até o segundo processo terminar a prova.
    # verify_alpha.check normalmente encerra a raiz após um único processo.
    import os
    import subprocess
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from p05 import bench

    failures = []
    for point in POINTS:
        with bench.fresh() as (root, env):
            for step in ("crash", "recover"):
                command = [*bench.BOOT, "tests/p05/c3a/test_crashes.py", step, point]
                if os.name == "nt":
                    result = subprocess.run([*bench.BOOT, "--supervise", *command], cwd=bench.REPO,
                                            env=env, stdin=subprocess.DEVNULL, timeout=45,
                                            creationflags=subprocess.CREATE_NO_WINDOW)
                    passed = result.returncode == 0
                else:
                    passed = bench.run_group(command, env)
                if not passed or (root / ".violation").exists():
                    failures.append((point, step))
                    break
            else:
                print(f"B11u {point} OK", flush=True)
    if failures:
        raise SystemExit(f"B11u falhou em {failures}")


def exercise(step, point):
    from p05 import sandbox
    from hashlib import sha256
    import time
    import unittest
    from p05.c3a.test_registry import IndexStub, NOW, read, reg, fakes

    root = sandbox.ROOT / "projects"
    index = IndexStub(root)
    hooks = fakes.Hooks()
    registry = reg.LifecycleRegistry(root, hook=hooks)
    claim_ns = time.time_ns()
    if step == "crash":
        index.create()
        # Só o hook encerra com 0. Retorno normal, exceção e timeout reprovam.
        hooks.crash(point, code=0)
        initial = registry.attach(index, claim_ns=claim_ns)
        source = reg.token(initial["projects"]["a"])
        registry.transition(index, "a", "archive", source, "r1")
        raise AssertionError("o ponto de queda não foi alcançado")

    check = unittest.TestCase()
    check.assertEqual(step, "recover")
    check.assertIn(point, POINTS)
    path, backup, ref = registry.path, registry.backup, registry.reference
    temporaries = list(root.glob("*.tmp"))
    check.assertEqual(len(temporaries), int(point == "before_rename" or
                                             (point == "after_rename" and sys.platform != "win32")))
    check.assertEqual(index.list_projects()[0]["archived"], point in ("P2", "P3", "P4"))
    if point in POINTS[:2]:
        check.assertEqual(path.exists(), point == "after_rename")
        check.assertFalse(backup.exists())
        check.assertFalse(ref.exists())
        if temporaries:
            check.assertLess(temporaries[0].stat().st_mtime_ns, claim_ns)
        initial = read(path if path.exists() else temporaries[0])
        check.assertEqual(initial["seq"], 0)
    else:
        current = read(path)
        check.assertEqual(current["seq"], 2 if point in ("P3", "P4") else 1)
        check.assertEqual(read(ref)["seq"], 2 if point == "P4" else 0)
        check.assertEqual("transition" in current["projects"]["a"], point in ("P1", "P2"))
        check.assertEqual("transition" in read(backup)["projects"]["a"], point in ("P3", "P4"))
        check.assertEqual(current["sha_prev"] if point in ("P3", "P4") else read(ref)["sha256"],
                          sha256(backup.read_bytes()).hexdigest())
        initial = current

    recovered = registry.attach(index, claim_ns=claim_ns)
    check.assertEqual(list(root.glob("*.tmp")), [])
    check.assertEqual(read(path), recovered)
    check.assertEqual(read(ref), {"schema_version": 2, "deleted": {},
                                  "seq": recovered["seq"], "sha256": sha256(path.read_bytes()).hexdigest(),
                                  "projects": recovered["projects"], "ledgers": {}})
    a, b = index.list_projects()
    check.assertEqual(b, {"id": "b", "archived": False, "status": "ativo", "updated": NOW})
    if point != "before_rename":
        check.assertEqual(recovered["projects"]["b"], initial["projects"]["b"])
    if point in POINTS[:2]:
        check.assertEqual(a, {**b, "id": "a"})
        check.assertEqual(recovered["seq"], 0)
        check.assertEqual(recovered["replay"], {})
        check.assertEqual(backup.read_bytes(), path.read_bytes())
        check.assertEqual(recovered["projects"]["a"]["state"], "open")
        if point == "after_rename":
            check.assertEqual(initial, recovered)
    else:
        check.assertEqual(a, {"id": "a", "archived": True, "status": "arquivado",
                              "updated": "2026-01-01T00:00:01+00:00"})
        check.assertEqual(recovered["seq"], 2)
        lineage = initial["projects"]["a"]["lineage"]
        check.assertEqual(recovered["projects"]["a"], {"lineage": lineage, "epoch": 1, "state": "archived"})
        check.assertEqual(recovered["sha_prev"], sha256(backup.read_bytes()).hexdigest())
        replay = registry.transition(index, "a", "archive", lineage + ".0", "r1")
        check.assertEqual(recovered["replay"], {"a": [replay]})
        check.assertEqual(replay["to_token"], lineage + ".1")
    paths = (path, backup, ref, index.path)
    before = [p.read_bytes() for p in paths]
    check.assertEqual(registry.attach(index, claim_ns=claim_ns), recovered)
    check.assertEqual([p.read_bytes() for p in paths], before)


if __name__ == "__main__":
    if "p05.sandbox" in sys.modules:
        exercise(*sys.argv[1:])
    else:
        run()
