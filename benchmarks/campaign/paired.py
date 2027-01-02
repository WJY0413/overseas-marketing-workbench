"""Compare simultaneous synthetic jobs, including the intersection of their busy windows."""

import hashlib
import json
from pathlib import Path
import sys

if not __debug__:
    raise SystemExit("Enable assertions")
sys.path.insert(0, str(Path(__file__).resolve().parent))
from check import check
from cost import percentiles, summarize

folder = Path(__file__).resolve().parents[1] / "results/batch/paired"
versions = ("610.7", "610.8")
series, samples, result = {}, {}, {}
for build in versions:
    check(build, folder)
    raw = json.loads((folder / f"{build}-raw.json").read_text())
    for name in ("audit.json", "events.jsonl"):
        path = folder / f"{build}-{name}"
        assert hashlib.sha256(path.read_bytes()).hexdigest() == raw[name]
    other = json.loads((folder.parent / f"{build}-raw.json").read_text())
    for k in ("roster.json", "audit.json", "seed.db", "app_digest"):
        assert raw[k] == other[k], (build, k)
    assert (folder / f"{build}-timing.csv").read_bytes() == (folder.parent / f"{build}-timing.csv").read_bytes()
    series[build] = summarize(path)
    events = [json.loads(line) for line in path.read_text().splitlines()]
    samples[build] = next(e["samples"] for e in events if e["event"] == "reads")
    result[build] = {e["stage"]: e["wall"] for e in events if e["event"] == "resource"}

print(json.dumps(series, indent=2))
for start, end in (("prepared", "finished"), ("prepared", "generated"),
                   ("generated", "queued"), ("queued", "finished")):
    lo = max(d[start] for d in result.values())
    hi = min(d[end] for d in result.values())
    print(start, end, "overlap_s", round(max(hi - lo, 0), 3))
    for version, pairs in samples.items():
        values = [ms for t, ms in pairs if lo <= t < hi]
        print(version, "status_ms", percentiles(values) if values else None)
