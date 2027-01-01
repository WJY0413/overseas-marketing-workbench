"""Supplement only the missing WPE child accounting. Never rerun the delivery gate."""

import argparse
from collections import Counter
import json
from time import monotonic
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright
import psutil

from live_fixture import engine, open_empty, trial
from measure import measure


def tree():
    roots = [p for p in psutil.Process().children(recursive=True) if p.name()=="MiniBrowser"]
    assert len(roots) == 1
    processes = roots + roots[0].children(recursive=True)
    result = {}
    for proc in processes:
        info = measure(proc)
        result[proc.pid] = dict(name=proc.name(), rss=info["rss"], pss=info["pss"],
                                cpu_ms=info["cpu_ms"])
    assert {"MiniBrowser","WPEWebProcess","WPENetworkProcess"} <= {p["name"] for p in result.values()}
    return result


def observe(ctx):
    page, _, _, _, fixture, _ = ctx
    requests = Counter()
    page.on("request",lambda req:requests.update([urlsplit(req.url).path]))
    open_empty(*ctx)
    page.wait_for_timeout(1200)
    windows = {}
    for name,seconds in (("visible",24.5),("synthetic_hidden",12)):
        if name=="synthetic_hidden":
            page.evaluate("""() => {
              Object.defineProperty(document,'hidden',{configurable:true,value:true});
              document.dispatchEvent(new Event('visibilitychange'));
            }""")
            page.wait_for_timeout(500)
        before = requests.copy()
        a = tree()
        start = monotonic()
        page.wait_for_timeout(seconds*1000)
        elapsed = monotonic()-start
        b = tree()
        assert fixture.sessions == 1 and a.keys() == b.keys()
        windows[name]=dict(seconds=round(elapsed,3), initial=a, final=b,
                           requests=dict(requests-before), sessions=fixture.sessions)
    return windows


if __name__=="__main__":
    if not __debug__:
        raise SystemExit("Assertions required")
    p=argparse.ArgumentParser()
    for option in ("python","baseline","candidate"):
        p.add_argument("--"+option,required=True)
    args=p.parse_args()
    for v,root in [("rc3c",args.candidate),("rc3b",args.baseline)]:
        with sync_playwright() as pw:
            b=engine(pw,"webkit")
            try:
                with trial(b,args.python,root,"idle_passive") as ctx:
                    windows=observe(ctx)
            finally:
                b.close()
        print(json.dumps(dict(version=v, **windows)),flush=True)
