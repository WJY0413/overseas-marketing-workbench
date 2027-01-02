"""Compare test identities across stored unittest output, without re-running mail."""
from pathlib import Path
import re

root = Path(__file__).resolve().parents[1] / "results"


def read(path):
    log = (root / path).read_text()
    ids = re.findall(r"^test_\w+ \((test_[\w.]+)\)", log, re.M)
    total = int(re.search(r"^Ran (\d+) tests", log, re.M)[1])
    assert len(set(ids)) == len(ids) == total
    failed = set(re.findall(r"^(?:FAIL|ERROR): test_\w+ \((test_[\w.]+)\)", log, re.M))
    skipped = set(re.findall(r"^test_\w+ \((test_[\w.]+)\) \.\.\. skipped ", log, re.M))
    assert len(skipped) == 1 and next(iter(skipped)).endswith("test_preview_then_install_preserves_operator_data")
    assert ("\nOK (" in log and not failed) or f"FAILED (failures={len(failed)}, skipped=1)" in log
    print(path, total, "pass", total-len(failed)-len(skipped), "failed", sorted(failed), "skipped", sorted(skipped))
    return set(ids)


old = read("630/regression.txt")
assert len(old) == 372
for build in ["631.1", "631.2"]:
    current = read(f"pre631/{build}.txt")
    assert old <= current and len(current) == 374
    print("added", sorted(current-old), "missing", sorted(old-current))
