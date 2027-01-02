"""Recompute child-process costs from --cost events. No app or network access."""
import json
import math
from pathlib import Path
import sys


def percentiles(data):
    values = sorted(data)
    return dict(n=len(values), p50=values[math.ceil(len(values) * .5) - 1],
                p95=values[math.ceil(len(values) * .95) - 1], maximum=values[-1])


def summarize(path):
    events = [json.loads(line) for line in path.read_text().splitlines()]
    samples = {e["stage"]: e for e in events if e["event"] == "resource"}
    by_name = {e["event"]: e for e in events}
    points = by_name["reads"]["samples"]
    assert points and all(isinstance(ms, float) for _, ms in points)

    def interval(start, end):
        a, b = samples[start], samples[end]
        cpu = (b["service"]["cpu_ms"] - a["service"]["cpu_ms"]) / 1000
        wall = b["wall"] - a["wall"]
        reads = [ms for t, ms in points if a["wall"] <= t < b["wall"]]
        return dict(cpu_s=round(cpu, 3), elapsed_s=round(wall, 3),
                    one_core_pct=round(100 * cpu / wall, 2),
                    status_ms=percentiles(reads) if reads else None)

    assert by_name["finished"]["states"] == [["sent", 1000]]
    assert by_name["verified"]["by_sender"] == {str(i): 250 for i in range(1, 5)}
    headless = "headless_core" in by_name
    if not headless:
        assert by_name["received"]["visible"] == 50
        assert by_name["browser"]["errors"] == by_name["browser"]["blocked"] == []
    after = by_name["after"]["samples"]
    assert len(after) == 20
    # VmHWM and smaps (psutil) use different kernel counters. Never report a
    # peak lower than a directly observed RSS; preserve both counters.
    hwm = max((v["service"].get("peak_rss") or 0) for v in samples.values())
    host = by_name.get("host", {}).get("summary", {})
    observed = max(v["service"]["rss"] for v in samples.values())
    return {
        "planner_ms": by_name["planner"]["ms"],
        "handoff_ms": by_name["handoff"]["ms"],
        "including_plan": interval("inbox", "finished"),
        "plan_and_prep": interval("inbox", "prepared"),
        "generate": interval("prepared", "generated"),
        "enqueue": interval("generated", "queued"),
        "dispatch": interval("queued", "finished"),
        "settle": interval("finished", "settled"),
        "including_release": interval("inbox", "settled"),
        "peak_rss_mib": round(max(hwm, observed, host.get("sampled_service_peak_bytes", 0)) / 2**20, 2),
        "vmhwm_mib": round(hwm / 2**20, 2) if hwm else None,
        "host": host or None,
        "machine": {e["stage"]: e["sample"] for e in events if e["event"] == "machine"} or None,
        "idle_cpu_s": interval("finished", "settled")["cpu_s"],
        "generated_to_queued_ms": by_name["queued"]["from_generation_ms"],
        "queued_db_mib": round(samples["queued"]["sqlite_bytes"] / 2**20, 2),
        "service_rss_pss_mib": {k: v["mib"][:2] for k, v in samples.items()},
        "browser_rss_pss_mib": None if headless else {k: v["mib"][2:] for k, v in samples.items()},
        "first_status_after_ms": after[0],
        "after_ms": percentiles(after),
        "web_kit_ms": None if headless else {k: by_name[k]["ms"] for k in
                       ("inbox", "planner_visible", "revisit", "received", "open_body")},
    }


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) < 2:
        raise SystemExit("python -I benchmarks/campaign/cost.py FILE.jsonl [FILE.jsonl ...]")
    for file in sys.argv[1:]:
        print(json.dumps(summarize(Path(file)), indent=2))
