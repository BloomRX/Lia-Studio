"""Compare duas pastas de logs part1.txt … part10.txt sem criar evidências."""
import argparse
from pathlib import Path
import re


def totals(output):
    summaries = re.findall(r"^OK(?: \(([^)]*)\))?\s*$", output, re.M)
    ran = re.findall(r"^Ran (\d+) tests? in ", output, re.M)
    if (not ran or len(ran) != len(summaries) or " FAIL" in output
            or "NÃO EXECUTADO (Node.js" in output or "FAILED (" in output):
        raise ValueError("log incompleto ou com falhas")
    skipped = sum(int(value) for line in summaries for value in re.findall(r"\bskipped=(\d+)", line))
    skipped += sum(map(int, re.findall(r"^(?:ℹ|#) skipped (\d+)\s*$", output, re.M)))
    return sum(map(int, ran)), skipped


def compare(baseline, current):
    ok = True
    for part in range(1, 11):
        try:
            outputs = [(folder / f"part{part}.txt").read_text(encoding="utf-8-sig")
                       for folder in (baseline, current)]
            (previous, expected), (ran, skipped) = map(totals, outputs)
            groups = [re.findall(r"^CHECK_RESULT (\S+) PASS\s*$", log, re.M) for log in outputs]
            passed = (bool(groups[0]) and groups[1] == (["sandbox"] if part == 1 else []) + groups[0]
                      and ran >= previous and skipped == expected)
            print(f"part {part} ran={ran} skipped_tests={skipped} baseline={expected}",
                  "PASS" if passed else "FAIL")
            ok &= passed
        except (OSError, ValueError):
            print(f"part {part} FAIL log ausente, inválido ou incompleto")
            ok = False
    return ok


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("current", type=Path)
    args = parser.parse_args()
    raise SystemExit(0 if compare(args.baseline, args.current) else 1)
