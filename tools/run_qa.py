"""Run the Studio unittest suite, isolating each test module in its own process."""

import argparse
import os
from pathlib import Path
import subprocess
import sys
import unittest


ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / "tests"
NO_TESTS = 5
ALL_SKIPPED = 77


def run_module(filename):
    sys.path.insert(0, str(ROOT))
    suite = unittest.defaultTestLoader.discover(str(TESTS), pattern=filename)
    result = unittest.TextTestRunner().run(suite)
    if not result.wasSuccessful():
        return 1
    if result.testsRun == 0:
        return NO_TESTS
    skipped_cases = sum(isinstance(test, unittest.TestCase) for test, _ in result.skipped)
    return ALL_SKIPPED if result.testsRun == skipped_cases else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pattern", default="test*.py")
    parser.add_argument("--module", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.module is not None:
        return run_module(args.module)

    # Git fixtures use temporary repositories. Discard command-line credential
    # helpers and host-specific Git overrides only in the test processes.
    env = {key: value for key, value in os.environ.items()
           if key != "GIT_CONFIG_COUNT" and not key.startswith(("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_"))}
    env["PYTHONUTF8"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"

    passed = 0
    skipped = 0
    failures = []
    for module in sorted(TESTS.glob(args.pattern)):
        if not module.is_file():
            continue
        print(f"== {module.name} ==", flush=True)
        status = subprocess.run([sys.executable, "-I", "-B", __file__, "--module", module.name],
                                cwd=ROOT, env=env, check=False).returncode
        if status == 0:
            passed += 1
        elif status == ALL_SKIPPED:
            skipped += 1
        else:
            failures.append(module.name)
    print(f"QA modules: {passed} passed, {skipped} skipped, {len(failures)} failed.")
    if failures:
        print("Failed modules: " + ", ".join(failures), file=sys.stderr)
    if not passed and not failures:
        print("QA requires at least one executed test.", file=sys.stderr)
    return 0 if passed and not failures else 1


if __name__ == "__main__":
    sys.exit(main())
