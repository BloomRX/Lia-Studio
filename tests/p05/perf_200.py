"""Medição manual. python -I -B tests/p05/perf_200.py [checkout] [--profile]"""
import argparse
import cProfile
import math
import os
from pathlib import Path
import statistics
import sys
import tempfile
import pstats
from time import perf_counter_ns


def measure(count, operation):
    times = []
    for position in range(count):
        start = perf_counter_ns()
        operation(position)
        times.append((perf_counter_ns() - start) / 1e6)
    return statistics.median(times), sorted(times)[math.ceil(count * .95) - 1], sum(times)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("checkout", type=Path, nargs="?", default=Path(__file__).resolve().parents[2])
    parser.add_argument("--profile", action="store_true", help="instrumenta somente as 50 escritas com N=200")
    args = parser.parse_args()
    sys.path.insert(0, str(args.checkout.resolve()))
    if Path(os.environ["TEMP"]).resolve().is_relative_to(Path(__file__).resolve().parents[2]):
        parser.error("TEMP deve ficar fora do checkout")
    for key in ("GOOGLE_API_KEY", "GEMINI_API_KEY"):
        os.environ.pop(key, None)
    print(sys.version.split()[0], sys.platform, os.cpu_count(), "CPUs")
    print("N operation median_ms p95_ms total_ms")
    for size in ((200,) if args.profile else (50, 100, 200, 400)):
        with tempfile.TemporaryDirectory(dir=os.environ["TEMP"]) as tmp:
            root = Path(tmp) / "projects"
            os.environ.update(LOCALAPPDATA=str(Path(tmp) / "local"), LIA_PROJECTS_DIR=str(root),
                              USERPROFILE=tmp, HOME=tmp)
            from app.lia.storage import Storage
            store = Storage(root)
            ids = []
            for name, count, operation in (
                ("create", size, lambda i: ids.append(store.create_project(f"P{i}")["id"])),
                ("list", 50, lambda _: store.list_projects()),
                ("write", 50, lambda i: store.write_doc(ids[i], "GDD.md", "x" * 1000)),
            ):
                if args.profile and name == "write":
                    with cProfile.Profile() as profiler:
                        measure(count, operation)
                    pstats.Stats(profiler).strip_dirs().sort_stats("tottime").print_stats(20)
                else:
                    print(size, name, *(f"{t:.3f}" for t in measure(count, operation)), flush=True)


if __name__ == "__main__":
    main()
