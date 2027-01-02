"""Check campaign audit/ordering and recompute summaries from a lab or saved logs."""
from pathlib import Path
import json
from statistics import mean, median
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from campaign.cost import percentiles, summarize
from drain.pages import ORDER, ORDERS, SEED


def records(file):
    return [json.loads(line) for line in file.read_text().splitlines()]


def run(folder, key, n):
    path = folder / key / f"run{n:02d}"
    events = records(path/"events.jsonl")
    snapshots = {e["stage"]:e for e in events if e["event"]=="resource"}
    single = {e["event"]:e for e in events}
    assert single["exit"]["code"] in (-15, 0)
    assert single["background_index"]["count"] == 50
    assert single["background_index"]["sessions"] == 1
    assert single["background_index"]["commands"].count("headers") >= 1
    assert not any(r["engine"] for r in snapshots.values())
    audit = json.loads((path/"audit.json").read_text())
    assert audit["unique_to"] == audit["unique_openings"] == audit["total"] == 1000
    assert audit["senders"] == {str(i):250 for i in range(1,5)}
    assert not any(audit[k] for k in ("missing","duplicate","failed_audits","external","diff_strict_abcd"))
    cost = summarize(path/"events.jsonl")
    assert cost == json.loads((path/"summary.json").read_text())

    def cpu(start, end):
        return round((snapshots[end]["service"]["cpu_ms"]-snapshots[start]["service"]["cpu_ms"])/1000,3)

    result = dict(label=key, trial=n, ready_ms=single["ready"]["ms"],
                  pre_idle_cpu_s=cpu("pre_idle","inbox"),
                  active_cpu_s=cost["including_plan"]["cpu_s"],
                  active_wall_s=cost["including_plan"]["elapsed_s"],
                  status_p95_ms=cost["including_plan"]["status_ms"]["p95"],
                  submit_ms=cost["handoff_ms"], peak_rss=cost["peak_rss_mib"],
                  sampled_peak_pss=max(s["mib"][1] for s in snapshots.values()),
                  first_reuse_ms=cost["first_status_after_ms"],
                  idle_index_ms=single["background_index"]["ms"])
    for stage in ("inbox","finished","idle10","idle60","idle300","received_idle"):
        result[stage+"_rss"],result[stage+"_pss"] = snapshots[stage]["mib"][:2]
        if stage.startswith("idle"):
            actual = snapshots[stage]["wall"] - snapshots["finished"]["wall"]
            assert actual >= int(stage[4:])
            result[stage+"_cpu_s"] = cpu("finished",stage)
    result["residual_rss"] = round(result["idle300_rss"]-result["inbox_rss"],2)
    return result, snapshots


def campaign(folder):
    cases = []
    last = 0
    for n, label in enumerate("ABBA",1):
        case, snaps = run(folder, label, n)
        assert snaps["pre_idle"]["wall"] > last
        last = snaps["idle10"]["wall"]
        cases.append(case)
    print("MiB, seconds or ms as indicated. Means by label, no tail estimate across two runs.")
    print("metric  A1 B2 B3 A4  meanA meanB")
    for key in list(cases[0])[2:]:
        a,b,c,d = (r[key] for r in cases)
        print(key, a,b,c,d, round(mean([a,d]),3),round(mean([b,c]),3))


def pages(folder):
    meta,*rows = records(folder/"pages.jsonl")
    assert meta["seed_sha256"] == SEED and len(rows)==80
    assert [(r["label"],r["order"]) for r in rows] == [
        (k,order) for i,k in enumerate(ORDER) for order in ORDERS[::1 if i%2==0 else -1]]
    for view in ("rules","compliance"):
        assert len({r[key]["sha256"] for r in rows for key in (view,"hot_"+view)})==1
    for row in rows:
        assert not row["rules"]["core"] and not row["compliance"]["core"] and row["full"]["core"]
        assert row["pair_ms"]==row["rules"]["ms"]+row["compliance"]["ms"]
        assert row["total_ms"]==row["pair_ms"]+row["full"]["ms"]
    for order in ORDERS:
        for k in "AB":
            subset=[r for r in rows if r["label"]==k and r["order"]==order]
            assert len(subset)==20
            print(order,k,"n=20, median nearest-rank-p95 maximum")
            def show(name, values):
                p=percentiles(values)
                print(name,round(median(values),3),round(p["p95"],3),round(p["maximum"],3))
            for stage in ("rules","compliance","full","hot_rules","hot_compliance"):
                show(stage+"_ms",[r[stage]["ms"] for r in subset])
            for key in ("pair_ms","total_ms"):
                show(key,[r[key] for r in subset])
            show("full_cpu_s",[r["full"]["cpu_s"]-r["before"]["cpu_s"] for r in subset])
            for stage in ("before",order.split("-")[1],"full"):
                show(stage+"_rss_MiB",[r[stage]["rss"]/2**20 for r in subset])
                show(stage+"_pss_MiB",[r[stage]["pss"]/2**20 for r in subset])


def ownership(folder):
    by_label={}
    for key in "AB":
        by_label[key]=next(r for r in records(folder/key/"owner.jsonl") if "ddl" in r)
        assert by_label[key]["complete_after"] == 19
        print(key, "probe, stage / RSS / PSS / anonymous MiB")
        for r in records(folder/key/"owner.jsonl"):
            if "stage" in r:
                print(r["stage"],*(round(r["KiB"][k]/1024,3) for k in ("Rss","Pss","Anonymous")))
        samples=records(folder/key/"checked.jsonl")
        assert samples[0] == dict(initial_sessions=1, initial_fetches=["flags"])
        assert samples[-1]==dict(exit=0,attempts=1000)
        assert samples[-3]["sessions"]==1 and samples[-3]["headers"]==51
        assert samples[-3]["fetches"]==["flags","headers","flags"]
        print(key,"native reopen, stage / RSS / PSS MiB / cumulative CPU s")
        for r in samples:
            if "stage" in r:
                print(r["stage"],round(r["rss"]/2**20,3),round(r["pss"]/2**20,3),round(r["cpu_s"],3))
        print("51st header index_ms",round(samples[-3]["receipt_ms"],3))
    for k in ("ddl","schemas"):
        assert by_label["A"][k]==by_label["B"][k]


if __name__=="__main__":
    base=Path(sys.argv[1]) if len(sys.argv)>1 else Path(__file__).resolve().parents[1]/"results/drain"
    campaign(base)
    pages(base)
    ownership(base)
