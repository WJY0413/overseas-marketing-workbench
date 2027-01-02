"""Recount the published paired runs. No service, browser or database needed."""
import hashlib
import json
from pathlib import Path
import sys

if not __debug__:
    raise SystemExit("Enable assertions")
sys.path.insert(0, str(Path(__file__).resolve().parent))
from check import check
from cost import summarize

folder = Path(__file__).resolve().parents[1] / "results/batch"
data = {}
for build in ("610.7", "610.8"):
    check(build, folder)
    hashes = json.loads((folder / f"{build}-raw.json").read_text())
    for name in ("audit.json", "events.jsonl"):
        path = folder / f"{build}-{name}"
        assert hashlib.sha256(path.read_bytes()).hexdigest() == hashes[name]
    audit = json.loads((folder / f"{build}-audit.json").read_text())
    assert audit["unique_to"] == audit["unique_openings"] == audit["total"] == 1000
    assert all(audit[k] == 0 for k in ("duplicate", "missing", "failed_audits", "external", "diff_strict_abcd"))
    assert audit["events"]["sent"] == audit["events"]["send_attempt_started"] == 1000
    data[build] = summarize(folder / f"{build}-events.jsonl")
    data[build]["roster"] = hashes["roster.json"]
a, b = data.values()
assert a["roster"] == b["roster"]
assert (folder / "610.7-timing.csv").read_bytes() == (folder / "610.8-timing.csv").read_bytes()
print(json.dumps(data, indent=2))
for k in ("including_plan", "including_release", "generate", "enqueue", "dispatch"):
    print(k, "CPU reduction (%)", round(100 * (1 - b[k]["cpu_s"] / a[k]["cpu_s"]), 2))
