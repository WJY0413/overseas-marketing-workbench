"""Isolated one-off activity windows, separate from the 320 timing samples."""

import argparse
from collections import Counter
import json
from time import monotonic
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright
import psutil

from live_fixture import engine, open_empty, publish, trial, visit
from measure import measure
from receive50 import CHECK


def tree(exclude):
    result = {}
    for child in psutil.Process().children(recursive=True):
        try:
            name = child.name()
            if child.pid == exclude or not any(t in name.lower() for t in ("chrom", "webkit", "minibrowser")):
                continue
            m = measure(child)
            result[child.pid] = {k:m[k] for k in ("rss","pss","cpu_ms")}
            result[child.pid]["name"] = name
        except psutil.NoSuchProcess:
            continue
    assert result
    return result


def observe(context, version):
    page, url, port, start, fixture, proc = context
    service = psutil.Process(proc.pid)
    counts = Counter()
    def request(req):
        counts[urlsplit(req.url).path] += 1
    page.on("request",request)
    open_empty(*context)
    page.wait_for_timeout(1200)

    def sample():
        # Drain pending browser-driver notifications before taking a counter snapshot.
        page.evaluate("document.visibilityState")
        return dict(service=measure(service), tree=tree(proc.pid),
                    requests=dict(counts), sessions=fixture.sessions)

    def window(seconds):
        initial = sample()
        before = monotonic()
        page.wait_for_timeout(seconds*1000)
        elapsed = monotonic()-before
        final = sample()
        return dict(seconds=round(elapsed,3), initial=initial, final=final)

    visible = window(24.5)
    # Deterministic simulation of the document lifecycle signal only. No claims
    # about OS background scheduling, actual tabs or power draw.
    page.evaluate("""() => {
      Object.defineProperty(document,'hidden',{configurable:true,value:true});
      document.dispatchEvent(new Event('visibilitychange'));
    }""")
    page.wait_for_timeout(500)
    hidden = window(12)
    counts_before = counts.copy()
    rearm = publish(fixture,50)
    page.wait_for_timeout(1000)
    assert page.evaluate(CHECK)["rows"] == 0
    delta = dict(counts - counts_before)
    assert counts == counts_before, (counts,counts_before)
    page.evaluate("""() => {
      delete document.hidden;
      document.dispatchEvent(new Event('visibilitychange'));
    }""")
    page.wait_for_timeout(1500)
    restored = page.evaluate(CHECK)
    if version == "rc3c":
        assert restored["valid"]
    else:
        assert restored["rows"] == 0
    assert fixture.sessions == 1
    visit(page,url)
    assert page.evaluate(CHECK)["valid"]
    return dict(visible=visible, synthetic_hidden=hidden, hidden_push_rearmed_ms=rearm,
                hidden_requests_after_push=delta,
                restored=restored, sessions=fixture.sessions)


if __name__=="__main__":
    if not __debug__:
        raise SystemExit("Assertions required")
    parser=argparse.ArgumentParser()
    for arg in ("python","baseline","candidate"):
        parser.add_argument("--"+arg,required=True)
    args=parser.parse_args()
    for name,version in [("chromium","rc3b"),("chromium","rc3c"),("webkit","rc3c"),("webkit","rc3b")]:
        with sync_playwright() as pw:
            b=engine(pw,name)
            try:
                program = args.candidate if version=="rc3c" else args.baseline
                with trial(b,args.python,program,"idle_passive") as context:
                    result=observe(context,version)
                print(json.dumps(dict(engine=name,version=version,**result)),flush=True)
            finally:
                b.close()
