"""Offline attribution only. Read frozen logs, never launch a service or browser."""

import csv
import json
from statistics import mean
import sys

from live_report import DATA, ROOT, digest, load_trials, pct

OUT = ROOT / "results/idle-start"
PLAN = json.loads((OUT / "design.json").read_text())
PROBE = OUT / "probe.jsonl"
STAGES = ("health", "idle_minus_health", "driver_gap", "navigation_to_visible", "total")


def parts(r):
    # Convert individually rounded endpoints to integer microseconds before subtraction.
    h, i, n, t = [round(r[k] * 1000) for k in
                  ("health_ms", "first_idle_ms", "navigation_ms", "visible_ms")]
    assert 0 < h <= i <= n < t  # Observed order only, not a protocol invariant.
    return dict(zip(STAGES, [v/1000 for v in (h, i-h, n-i, t-n, t)], strict=True))


def cold(data):
    rows, _ = load_trials(data)
    assert digest(data) == PLAN["formal_sha256"]
    first = {}
    out = []
    for r in rows:
        if r["mode"] != "idle_start":
            continue
        n, turn = r["n"], r["round"]
        out.append(dict(n=n, round=turn, engine=r["engine"], version=r["version"],
                        slot=(n-1)%16//2+1, pair_position=(n-1)%2+1,
                        earlier_cold_engine=first.setdefault(turn, r["engine"]),
                        **parts(r), idle_at=r["first_idle_ms"], visit_at=r["navigation_ms"],
                        over_1000=r["visible_ms"] > 1000))
    assert len(out) == 80
    return out


def describe(rows):
    return dict(n=len(rows), misses=sum(r["over_1000"] for r in rows),
                means={k:round(mean(r[k] for r in rows), 3) for k in STAGES},
                health_range=[f(r["health"] for r in rows) for f in (min, max)])


def formal(rows, engine):
    groups = {v:[r for r in rows if r["engine"] == engine and r["version"] == v]
              for v in ("rc3b", "rc3c")}
    result = {}
    for v, g in groups.items():
        assert [r["round"] for r in g] == list(range(20))
        ordered = sorted(g, key=lambda r:r["total"])
        entry = result[v] = dict(
            **describe(g),
            p50_p95_ms={k:pct([r[k] for r in g]) for k in (*STAGES, "idle_at", "visit_at")},
            rank_n={rank:ordered[rank-1]["n"] for rank in (10, 19, 20)},
            misses_n=[r["n"] for r in g if r["over_1000"]],
            already_late={k:[r["n"] for r in g if r[k] > 1000]
                          for k in ("health", "idle_at", "visit_at")})
        for label, condition in [
            ("deadline", lambda r:r["over_1000"]),
            ("runs_first_in_pair", lambda r:r["pair_position"] == 1),
            ("earlier_cold_engine", lambda r:r["earlier_cold_engine"] == engine),
            ("round_0_to_9", lambda r:r["round"] < 10),
        ]:
            entry[label] = {str(flag):describe([r for r in g if condition(r) == flag])
                            for flag in (True, False)}
        # Sensitivities only. Hold all other segments fixed. No retimed samples.
        for label, key in [("omit_driver_gap", "idle_at"), ("omit_health_to_visit", "health")]:
            values = [round(r[key] + r["navigation_to_visible"], 3) for r in g]
            entry[label] = dict(misses=sum(x > 1000 for x in values), p95=pct(values)[1])
    pairs = list(zip(*groups.values(), strict=True))
    assert all(abs(b["n"]-c["n"]) == 1 for b,c in pairs)
    result["pair_counts"] = dict(
        c_faster=sum(c["total"] < b["total"] for b,c in pairs),
        same_faster_version_health_total=sum((b["health"]-c["health"])*(b["total"]-c["total"]) > 0
                                            for b,c in pairs))
    return result


def probes():
    assert digest(PROBE) == "eb44543c9d0e4951dc28488a08ebaf1289062e0bf76f692713f68a493b954faa"
    meta, *rows = map(json.loads, PROBE.read_text().splitlines())
    assert meta["script"] == digest(ROOT / "idle_start_probe.py")
    assert meta["design"] == digest(OUT / "design.json")
    assert meta["formal"] == json.loads((DATA / "samples.jsonl").read_text().splitlines()[0])
    expected = [(block, launch, {"C":"chromium", "W":"webkit"}[pair[0]], "rc3"+v.lower())
                for block,(launch, *pairs) in enumerate(PLAN["blocks"], 1)
                for pair in pairs for v in pair[1:]]
    for n, (r, item) in enumerate(zip(rows, expected, strict=True), 1):
        assert (r["n"], r["block"], r["launch"], r["engine"], r["version"]) == (n, *item)
        assert r["layout"] == {"rows":50, "unread":50, "valid":True}
        assert r["sessions"] == 1 and r["fetches"] == ["headers", "flags"]
        s = r["stamps"]
        a, h, load, end = [s[k] for k in ("spawn_return", "health", "after_load", "visible")]
        x, y, z = [r["launcher_wall_cpu_ms"][k] for k in ("server_begin", "server_end", "inbox_end")]
        req, response, *_ = r["page_navigation_ms"]
        yield dict(n=n, block=r["block"], launch=r["launch"], engine=r["engine"], version=r["version"],
                   **parts(r), before_server=x[0], server_import=round(y[0]-x[0], 3),
                   server_import_cpu=round(y[1]-x[1], 3), inbox_import=round(z[0]-y[0], 3),
                   after_inbox_to_health=round(r["health_ms"]-z[0], 3),
                   service_cpu_at_health=h["service_ticks"]*1000/meta["clock_hz"],
                   leader_wait_at_health=round(h["leader_wait_ns"]/1e6, 3),
                   leader_start_cpu=a["leader_cpu"], leader_health_cpu=h["leader_cpu"],
                   vm_steal_ticks_delta=sum(h["vm_steal_ticks"])-sum(a["vm_steal_ticks"]),
                   throttles=end["throttles"]-a["throttles"],
                   response_minus_request=round(response-req, 3),
                   visit_to_load=round(load["ms"]-r["navigation_ms"], 3),
                   load_to_visible=round(r["visible_ms"]-load["ms"], 3),
                   max_snapshot=max(v["read_ms"] for v in s.values()))


def main():
    if not __debug__:
        raise SystemExit("Assertions required")
    rows = cold(DATA / "samples.jsonl")
    extra = list(probes())
    if sys.argv[1:] in (["formal"], ["probe"]):
        table = rows if sys.argv[1] == "formal" else extra
        writer = csv.DictWriter(sys.stdout, fieldnames=table[0], lineterminator="\n")
        writer.writeheader()
        writer.writerows(table)
    elif len(sys.argv) == 1:
        engines = ("chromium", "webkit")
        summary = {e:formal(rows, e) for e in engines}
        summary["diagnostic_only"] = {
            "n":len(extra), "throttles":sum(r["throttles"] for r in extra),
            "range":{k:[f(r[k] for r in extra) for f in (min, max)] for k in
                     ("leader_wait_at_health", "response_minus_request", "max_snapshot")},
            "mean_health":{e:{order:round(mean(r["health"] for r in extra
                                               if r["engine"] == e and r["launch"] == order), 3)
                              for order in ("CW", "WC")} for e in engines}}
        print(json.dumps(summary, indent=2))
    else:
        raise SystemExit("Use no argument for summary, or formal / probe for CSV")


if __name__ == "__main__":
    main()
