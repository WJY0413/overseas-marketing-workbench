"""Reconcile the committed Linux logs without launching software."""

from pathlib import Path
import hashlib
import json
import re

BASE = Path(__file__).resolve().parent
DATA = BASE / "results/native-n1"


def read(name):
    return (DATA / name).read_text()


def verify():
    if not __debug__:
        raise SystemExit("Assertions required")
    manifest = {}
    for line in (BASE.parent / "SHA256SUMS.txt").read_text().splitlines():
        checksum, key = line.split("  ", 1)
        manifest[key] = checksum
    for file in sorted(DATA.iterdir()):
        if file.is_file():
            assert hashlib.sha256(file.read_bytes()).hexdigest() == manifest[str(file.relative_to(BASE.parent))]
    identity = json.loads(read("identity.json"))
    assert identity["source"] == "1ca5e505113fab697f6d0141220462a7dd602cbf"
    assert identity["final"]["file_count"] == json.loads(read("packed.out"))["files"]
    assert not identity["swiftc"] and not identity["macOS"]
    for run in ("run-final.txt", "run-payload.txt"):
        statuses = re.findall(r"exit_code=(\d+)", read(run))
        assert statuses == ["0"] * 5
    assert "FAILED (failures=1)" in read("native1.txt")
    assert "Ran 5 tests" in read("native2.txt") and read("native2.txt").strip().endswith("OK")
    tests = set()
    for name, count in (("final-native.err",6), ("shared.err",20)):
        raw = read(name)
        cases = re.findall(r"^test_\w+ \(([^)]+)\)", raw, re.M)
        assert len(set(cases)) == len(cases) == count and not tests.intersection(cases)
        assert raw.rstrip().endswith("OK") and f"Ran {count} tests" in raw
        tests.update(cases)
    assert read("cache.txt").count("cache hit False") == 3
    assert read("cache.out").count("cache hit True") == 3
    assert "stdlib compiles 138 " in read("counter-before.txt")
    assert "stdlib compiles 0 " in read("counter.out")
    print("Linux payload and shared checks", len(tests))
    print("Linux payload size", identity["final"]["bytes"], "bytes")
    for name in ("mail1.jsonl","first-receipt.out","final-receipt.out"):
        env,*rows = map(json.loads, read(name).splitlines())
        assert env["app"] == "6.1.0" and env["system"].startswith("Linux")
        assert [(x["engine"],x["held"]) for x in rows] == [
            (e,h) for e in ("chromium","webkit") for h in (True,False)]
        for r in rows:
            assert r["sessions"] == r["inbox_navigations"] == 1
            assert r["fetches"] == ["headers","flags"] and not r["errors"] and not r["refused"]
            assert r["layout"] == dict(rows=50,unread=50,valid=True) and r["saved_card"]
            if r["held"]:
                assert r["initial_rows"] == 0 and r["load_ms"] < r["release_after_load_ms"] < r["first_idle_ms"]
                assert r["release_after_load_ms"] < r["visible_ms"]
            print(name,r["engine"],"held" if r["held"] else "immediate", r["visible_ms"])


if __name__ == "__main__":
    verify()
