"""Recompute the RC3b receipt evidence. Offline Python standard library only."""

import argparse
import csv
import hashlib
import itertools
import json
import math
from pathlib import Path
from statistics import median
import sys

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "results" / "receive50"
OLD = ROOT / "results" / "plan"
DESIGN = "657d39ee1b6d5143d8b95109fbf3aa63543644a14c38ba3f470833ed36fde100"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def quantiles(values):
    values = sorted(values)
    assert len(values) == 20 and all(math.isfinite(x) and x >= 0 for x in values)
    return [round(values[i], 3) for i in (9, 18)]


def verify(path):
    meta, *rows = [json.loads(line) for line in path.read_text().splitlines()]
    plan = json.loads((DATA / "design.json").read_text())
    assert digest(DATA / "design.json") == meta["design"] == DESIGN
    assert meta["runner"] == digest(ROOT / "receive50.py")
    assert meta["fixture"] == digest(ROOT / "mail_flow.py")
    for version, name in (("rc2", "checkpoint"), ("rc3b", "plan")):
        identity = json.loads((ROOT / "results" / name / "identity.json").read_text())
        src = meta["programs"][version]
        assert src["application"] == identity["application"] == plan["applications"][version]
        assert src["digest"] == identity["program_manifest_sha256"]
        assert src["files"] == identity["equal_source_install_image"]
    assert len(rows) == 320
    cells = list(itertools.product(plan["browsers"], plan["modes"]))
    groups = {(e, m): {"rc2": [], "rc3b": []} for e, m in cells}
    for n, row in enumerate(rows):
        turn, offset = divmod(n, 16)
        engine, mode = cells[(turn + offset // 2) % 8]
        version = ("rc2", "rc3b")[(turn + n) % 2]
        assert (row["n"], row["round"], row["engine"], row["mode"], row["version"]) == (
            n + 1, turn, engine, mode, version
        )
        assert "error" not in row and row["health_ms"] > 0
        assert row["sessions"] == 1 and row["layout"] == {"rows":50, "unread":50, "valid":True}
        assert row["fetches"] == (["headers"] if mode == "manual" else ["headers", "flags"])
        if mode != "manual":
            assert row["first_idle_ms"] > 0
            if mode == "idle_start":
                assert row["navigation_ms"] >= max(row["first_idle_ms"], row["health_ms"])
            else:
                assert row["navigation_ms"] >= row["rearmed_ms"] > 0
        if mode == "idle_passive":
            assert row["visible_ms"] is None and row["observed_ms"] >= plan["gate_ms"]
            assert row["passive"] == {"rows":0, "unread":0, "valid":False}
            assert row["control_get_ms"] > 0
        else:
            assert row["visible_ms"] > row.get("navigation_ms", 0)
        groups[(engine, mode)][version].append(row)
    return meta, rows, groups


def report(groups):
    result = {}
    for (engine, mode), versions in groups.items():
        cell = result.setdefault(engine, {}).setdefault(mode, {})
        for version, rows in versions.items():
            assert [r["round"] for r in rows] == list(range(20))
            vals = [r["visible_ms"] for r in rows]
            entry = cell[version] = {"n":len(rows)}
            if mode == "idle_passive":
                entry.update(visible_ms=None, censored=len(rows), empty_at_check=len(rows),
                             within_1000_ms=0, gate="not observed")
            else:
                q = quantiles(vals)
                entry.update(visible_ms=q, max_ms=max(vals), within_1000_ms=sum(v <= 1000 for v in vals),
                             gate="pass" if q[1] <= 1000 else "fail")
            for field in ("health_ms","first_idle_ms","rearmed_ms","observed_ms","control_get_ms"):
                if field in rows[0]:
                    entry[field] = quantiles([r[field] for r in rows])
            if mode in ("idle_start", "idle_reopen"):
                entry["navigation_to_visible_ms"] = quantiles(
                    r["visible_ms"] - r["navigation_ms"] for r in rows
                )
        if mode != "idle_passive":
            diff = [b["visible_ms"] - a["visible_ms"] for a,b in
                    zip(versions["rc2"], versions["rc3b"], strict=True)]
            cell["paired"] = dict(rc3b_faster=sum(d < 0 for d in diff),
                                  rc3b_minus_rc2_median_ms=round(median(diff),3))
    return result


def historical():
    assert digest(OLD / "contention.json") == "e872440edaaafa1b6b9923fa3d25461b6089b388adbaf427eeb27837c05aea89"
    assert digest(OLD / "catalog.jsonl") == "ebdf883e6c7ec94f5efb6fbbf383935160bada4afb49c915593df65c8f294d62"
    assert digest(OLD / "summary.json") == "cf3cba1f90cb78133f7eff1209d42e6e8e6d67fd07e24c80552c2a1c3979314e"
    prior = json.loads((OLD / "summary.json").read_text())
    contention = json.loads((OLD / "contention.json").read_text())["pairs"]
    assert len(contention) == 20
    output = {}
    for key in ("rc1","rc2","rc3"):
        stages = []
        for i, sample in enumerate(contention,1):
            r = sample[key]
            ttfb, response, dom, load = r["navigation"]
            assert 0 < ttfb <= response <= dom <= load
            remaining = r["checked"] - r["ready"]
            # Driver timestamps bracket but do not individually isolate Playwright
            # operations. The residual includes pre-navigation and check overhead.
            stages.append(dict(round=i, ready=r["ready"], request_to_first_byte=ttfb,
                               navigation_to_response_end=response, navigation_to_dom=dom,
                               navigation_to_load=load, residual=round(remaining-load,3),
                               after_ready=round(remaining,3), checked=r["checked"]))
        summary = {k:quantiles(r[k] for r in stages) for k in stages[0] if k != "round"}
        summary["over_1500_ms"] = sum(r["checked"]>1500 for r in stages)
        summary["rank19"] = sorted(stages,key=lambda row:row["checked"])[18]
        for name in ("ready","checked"):
            assert summary[name] == prior["contention"][key][name]
        output[key if key != "rc3" else "rc3b"] = summary
    docker = prior["docker"]["sequence"]
    preserved = {}
    for name, key in (("rc2","rc2"), ("rc3b","rc3")):
        record = docker[key]
        preserved[name] = dict(crm_http=record["first_ms"]["/crm?library=dealer"],
                               through_dispatch=record["actions_ms"]["through_dispatch"],
                               views=record["stages"]["views"], full=record["stages"]["full"])
    return {"contention_ms":output, "docker":preserved}


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Use assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=DATA/"samples.jsonl")
    parser.add_argument("--csv", action="store_true")
    parser.add_argument("--historical", action="store_true")
    args = parser.parse_args()
    old = historical()
    if args.historical:
        print(json.dumps(old, indent=2))
    else:
        meta, rows, groups = verify(args.data)
        results = report(groups)
        if args.csv:
            keys = ("n","round","engine","mode","version","visible_ms","observed_ms",
                    "health_ms","first_idle_ms","rearmed_ms","navigation_ms","control_get_ms")
            writer = csv.DictWriter(sys.stdout, fieldnames=keys, extrasaction="ignore", lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
        else:
            print(json.dumps(dict(raw_sha256=digest(args.data), receipt=results, **old), indent=2))
