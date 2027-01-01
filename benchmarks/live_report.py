"""Recompute receipt and resource observations offline using Python 3.12 stdlib."""

import argparse
import csv
import hashlib
import itertools
import json
from math import isfinite
from pathlib import Path
from statistics import median
import sys

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "results/live"
PREVIOUS = ROOT / "results/receive50"
FROZEN = "d70d09b3080412b05afddffac34bd5ff981dd6c0f227fb6fea8b8d7159fef6d7"


def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def pct(times):
    # No imputation. Missing observations are bounded below by the deadline.
    values = sorted(x for x in times if x is not None)
    assert len(times) == 20 and all(isfinite(t) and t >= 0 for t in values)
    return [values[i] if i < len(values) and (len(values) == 20 or values[i] <= 1000)
            else None for i in (9, 18)]


def load_trials(path):
    meta, *rows = [json.loads(line) for line in path.read_text().splitlines()]
    design = json.loads((DATA / "design.json").read_text())
    old = json.loads((PREVIOUS / "design.json").read_text())
    assert meta["design"] == digest(DATA/"design.json") == FROZEN
    assert digest(PREVIOUS/"design.json") == design["frozen_design_sha256"]
    old_meta = json.loads((PREVIOUS/"samples.jsonl").read_text().splitlines()[0])
    assert digest(PREVIOUS/"samples.jsonl") == "f09141f22e8f89f6c5d990306b099243ded9adeaf027a893a8b98cf26f70f1c2"
    assert meta["python"] == old_meta["python"] and meta["engines"] == old_meta["engines"]
    assert meta["sources"] == {p:digest(ROOT/p) for p in
                               ("live_receive.py","live_fixture.py","receive50.py","mail_flow.py")}
    for version, folder in (("rc3b","plan"), ("rc3c","live")):
        program = meta["programs"][version]
        ident = json.loads((ROOT/"results"/folder/"identity.json").read_text())
        assert program["digest"] == ident["program_manifest_sha256"]
        assert program["application"] == ident["application"] == design["applications"][version]
    cells = list(itertools.product(old["browsers"],old["modes"]))
    assert len(cells) == 8 and len(rows) == 320 and old["gate_ms"] == 1000
    groups = {(e,m):{"rc3b":[], "rc3c":[]} for e,m in cells}
    for n,row in enumerate(rows):
        turn, position = divmod(n,16)
        engine, mode = cells[(turn + position // 2) % 8]
        version = ("rc3b","rc3c")[(n+turn)%2]
        assert (row["n"],row["round"],row["version"],row["engine"],row["mode"]) == (
            n+1,turn,version,engine,mode)
        assert row["sessions"] == 1 and "error" not in row
        assert row["layout"] == {"rows":50,"unread":50,"valid":True}
        assert row["fetches"] == (["headers"] if mode=="manual" else ["headers","flags"])
        assert not set(row["http"]) - {"notices","index"}
        if version=="rc3b" or mode=="manual":
            assert not row["http"]
        if mode=="idle_passive":
            assert row["observed_ms"] >= 1000 and row["original_navigations"] == 0
            assert row["control_get_ms"] > 0 and row["rearmed_ms"] > 0
            assert row["observation"]["confirmed"] == (row["visible_ms"] is not None)
            if row["visible_ms"] is not None:
                assert row["observation"]["snapshot"]["valid"] and row["passive"]["valid"]
                assert row["visible_ms"] <= row["observed_ms"]
        else:
            assert row["health_ms"] > 0 and row["visible_ms"] > row.get("navigation_ms",0)
            if mode=="idle_reopen":
                assert row["navigation_ms"] >= row["rearmed_ms"] > 0
            if mode=="idle_start":
                assert row["navigation_ms"] >= max(row["health_ms"],row["first_idle_ms"])
        groups[(engine,mode)][version].append(row)
    return rows,groups


def summarize(groups):
    results = {}
    for (engine,mode), versions in groups.items():
        cell = results.setdefault(engine,{}).setdefault(mode,{})
        for v,rows in versions.items():
            assert [r["round"] for r in rows] == list(range(20))
            times = [r["visible_ms"] for r in rows]
            hit = sum(t is not None and t <= 1000 for t in times)
            entry = cell[v] = dict(n=20,visible_ms=pct(times),within_1000_ms=hit,
                                  right_censored=times.count(None),p95_gate=hit>=19)
            for key in ("health_ms","observed_ms","rearmed_ms","first_idle_ms","control_get_ms"):
                if key in rows[0]:
                    entry[key] = pct([s[key] for s in rows])
            for key in ("notices","index"):
                entry[key+"_requests"] = sum(s["http"].get(key,0) for s in rows)
            if mode=="idle_passive":
                entry["rows_at_last_check"] = sum(r["passive"]["valid"] for r in rows)
            if mode in ("idle_start","idle_reopen"):
                entry["navigation_to_visible_ms"] = pct(
                    [round(s["visible_ms"]-s["navigation_ms"],3) for s in rows])
        if not any(g["right_censored"] for g in cell.values()):
            ds = [b["visible_ms"]-a["visible_ms"] for a,b in
                  zip(versions["rc3b"],versions["rc3c"],strict=True)]
            cell["paired"] = dict(rc3c_faster=sum(d<0 for d in ds),
                                  median_change_ms=round(median(ds),3))
    return results


def costs(path):
    result = {}
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert [(r["engine"],r["version"]) for r in rows] == [
        ("chromium","rc3b"),("chromium","rc3c"),("webkit","rc3c"),("webkit","rc3b")]
    for row in rows:
        v = row["version"]
        assert row["sessions"] == 1 and not row["hidden_requests_after_push"]
        assert row["restored"]["valid"] == (v=="rc3c")
        cell = result.setdefault(row["engine"],{}).setdefault(v,{})
        for phase,seconds in (("visible",24.5),("synthetic_hidden",12)):
            window = row[phase]
            assert window["seconds"] >= seconds
            a,b = window["initial"],window["final"]
            assert a["sessions"] == b["sessions"] == 1
            delta = {k:x-a["requests"].get(k,0) for k,x in b["requests"].items()
                     if x!=a["requests"].get(k)}
            if v=="rc3b" or phase=="synthetic_hidden":
                assert not delta
            else:
                assert set(delta) <= {"/inbox/changes"}
            usage = cell[phase] = dict(seconds=window["seconds"],http=delta)
            for key in ("cpu_ms","voluntary","forced","read_bytes","write_bytes"):
                usage[key] = b["service"][key]-a["service"][key]
            usage["threads"] = b["service"]["threads"]
            for key in ("rss","pss"):
                usage[key+"_MiB"] = round(b["service"][key]/2**20,3)
                usage["browser_"+key+"_MiB"] = round(sum(p[key] for p in b["tree"].values())/2**20,3)
            usage["browser_scope"] = ("MiniBrowser only" if row["engine"]=="webkit"
                                      else "Chromium processes")
            usage["browser_processes"] = len(b["tree"])
            usage["browser_stable_pids"] = set(a["tree"])==set(b["tree"])
            usage["browser_matched_cpu_ms"] = sum(b["tree"][pid]["cpu_ms"]-a["tree"][pid]["cpu_ms"]
                for pid in set(a["tree"]) & set(b["tree"]))
    return result


def webkit_tree(path):
    rows = [json.loads(s) for s in path.read_text().splitlines()]
    assert [r["version"] for r in rows]==["rc3c","rc3b"]
    result = {}
    for row in rows:
        version = row["version"]
        result[version] = {}
        for phase,seconds in (("visible",24.5),("synthetic_hidden",12)):
            obs = row[phase]
            a,b = obs["initial"],obs["final"]
            assert a.keys()==b.keys() and obs["seconds"]>=seconds and obs["sessions"]==1
            for sample in (a,b):
                assert {"MiniBrowser","WPEWebProcess","WPENetworkProcess"} <= {
                    item["name"] for item in sample.values()
                }
            result[version][phase] = dict(
                browser_rss_MiB=round(sum(p["rss"] for p in b.values()) / 2**20,3),
                browser_pss_MiB=round(sum(p["pss"] for p in b.values()) / 2**20,3),
                browser_matched_cpu_ms=sum(b[k]["cpu_ms"]-a[k]["cpu_ms"] for k in b),
                processes=len(b), seconds=obs["seconds"], http=obs["requests"])
    return result


if __name__=="__main__":
    if not __debug__:
        raise SystemExit("Assertions required")
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv",action="store_true")
    parser.add_argument("--trials-only",action="store_true")
    args=parser.parse_args()
    raw = DATA/"samples.jsonl"
    rows,groups=load_trials(raw)
    summary=dict(sha256=digest(raw), receipt=summarize(groups))
    if args.csv:
        keys = ("n","round","engine","mode","version","visible_ms","observed_ms","rearmed_ms",
                "health_ms","first_idle_ms","navigation_ms","control_get_ms","sessions",
                "original_navigations","notices","index")
        writer=csv.DictWriter(sys.stdout,fieldnames=keys,lineterminator="\n",extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(dict(row,notices=row["http"].get("notices",0),index=row["http"].get("index",0)))
    else:
        if not args.trials_only:
            summary["cost"] = costs(DATA/"cost.jsonl")
            summary["webkit_tree"] = webkit_tree(DATA/"webkit-tree.jsonl")
        print(json.dumps(summary,indent=2))
