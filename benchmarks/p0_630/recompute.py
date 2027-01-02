"""Recalculate 630.1 offline compatibility and paired synthetic service data."""
import json
import subprocess
import sys
from pathlib import Path

base = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(base))
from campaign.cost import summarize, percentiles
from p0_630.pages import summarize as pages

folder = base / "results/630"
subprocess.run([sys.executable,"-B",base/"compat620/review.py","--inventory-only",sys.argv[1]],check=True)
pages(folder / "pages.jsonl")
for version, trial in (("A","run1"),("B","run1"),("B","runExit"),("A","runExit")):
    trialdir = folder / (version + "-" + trial)
    audit = json.loads((trialdir/"audit.json").read_text())
    assert audit["unique_to"] == audit["unique_openings"] == audit["total"] == 1000
    assert audit["senders"] == {str(i):250 for i in range(1,5)}
    raw = trialdir / "events.jsonl"
    events = [json.loads(x) for x in raw.read_text().splitlines()]
    by_event = {v["event"]:v for v in events}
    res = {v["stage"]:v for v in events if v["event"]=="resource"}
    assert by_event["finished"]["states"] == [["sent",1000]]
    assert by_event["exit"]["code"] in (-15,0)
    start, end = res["inbox"], res["finished"]
    print(version, trial, "ready_ms", by_event["ready"]["ms"])
    print("task CPU_s / wall_s / peak_RSS_MiB / handoff_ms / status_p95_ms",
          round((end["service"]["cpu_ms"]-start["service"]["cpu_ms"])/1000,3),
          round(end["wall"]-start["wall"],3),
          round(max(max(r["service"]["rss"], r["service"]["peak_rss"] or 0) for r in res.values())/2**20,2),
          by_event["handoff"]["ms"], percentiles([ms for t,ms in by_event["reads"]["samples"] if start["wall"]<=t<end["wall"]])["p95"])
    if trial=="run1":
        s=summarize(raw)
        assert s==json.loads((trialdir/"summary.json").read_text())
        print("service idle10,60 RSS/PSS MiB, idle_cpu_s",*[res[k]["mib"][:2] for k in ("idle10","idle60")],s["idle_cpu_s"])
    else:
        light = {r["stage"]:r for r in map(json.loads, (trialdir/"light.jsonl").read_text().splitlines())}
        for k in ("before","worker_exited","idle10","idle60","inbox"):
            r=light[k]
            print("light",k,"CPU_s / RSS / PSS MiB",round(r["cpu_s"],3),round(r["rss"]/2**20,2),round(r["pss"]/2**20,2))
