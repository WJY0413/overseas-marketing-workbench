"""Offline summaries. Nearest rank quantiles, using paired totals per process."""
from pathlib import Path
from math import ceil
import json
import sys

root = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent


def rows(file):
    return [json.loads(r) for r in (root / file).read_text().splitlines()]


def quant(values):
    v = sorted(values)
    return tuple(round(v[ceil(len(v)*p)-1], 3) for p in (.5, .95))


samples = rows("pairs.jsonl")[1:]
for mode in ("loaded", "new"):
    records = sorted([r for r in samples if r["mode"] == mode], key=lambda r:(r["pair"],r["build"]))
    assert len(records) == 40
    pairs = list(zip(records[::2], records[1::2]))
    assert all(a["build"] == "610.5" and b["build"] == "610.6" and a["pair"] == b["pair"]
               for a,b in pairs)
    for r in records:
        m = r["ms"]
        m["to_save_sum"] = m["browse_sum"] + m.get("setup", 0) + m.get("saved", 0)
        m["ready_plus_all"] = m["ready"] + m["all_sum"]
    for key in ("ready", "queue", "queue_hot", "browse_sum", "to_save_sum", "rules", "all_sum", "ready_plus_all"):
        delta = [b["ms"][key]-a["ms"][key] for a,b in pairs]
        print(mode, key, "N2", quant([a["ms"][key] for a,b in pairs]),
              "N3", quant([b["ms"][key] for a,b in pairs]),
              "N3 faster", sum(d < 0 for d in delta), "paired N3-N2 ms", quant(delta))
docker = rows("docker.jsonl")[1:]
assert len(docker) == 12
for build in ("n2","n3"):
    g = [r for r in docker if r["build"] == build]
    assert len(g) == 6
    for k in ("first_ms", "repeat_ms", "first_rules_ms"):
        print(build, k, quant([r[k] for r in g]))
    for k in ("before_KiB","after_KiB","back_KiB"):
        print(build, k.split("_")[0], "MiB", [(f,quant([r[k][f]/1024 for r in g])) for f in ("Rss","Pss")])
if (root / "browser.jsonl").exists():
    for row in rows("browser.jsonl"):
        a, b = row["before"], row["after"]
        print(row["engine"], row["mode"], "sessions", row["sessions"], "processes",len(b["engine"]),
              "requests",row["during_wait"],"visible",row["visible_requests"])
        for k in ("service","sums"):
            print(k,"RSS PSS MiB",*[round(b[k][field]/2**20, 3) for field in ("rss","pss")],
                  "CPU ms",round(b[k]["cpu_ms"]-a[k]["cpu_ms"],2))
