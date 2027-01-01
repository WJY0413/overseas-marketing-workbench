"""RC3b and RC3c. Use frozen order and endpoints, adding a passive DOM observer."""

import argparse
from collections import Counter
import importlib.metadata
import json
from pathlib import Path
import platform
import sys
from time import gmtime, monotonic_ns, sleep, strftime
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

import receive50 as r
from live_fixture import engine, open_empty, trial

HERE = Path(__file__).resolve().parent
DESIGN = HERE / "results/live/design.json"
PLAN = json.loads(DESIGN.read_text())

# No writes, requests, scrolling or clicks. The timeout starts after publishing.
OBSERVE = """() => new Promise(done => {
    const layout = CHECK_LAYOUT;
    let found = false, finished = false;
    const monitor = new MutationObserver(check);
    const timer = setTimeout(() => finish(false), 1000);
    function finish(valid) {
        if (finished) return;
        finished = true;
        clearTimeout(timer);
        monitor.disconnect();
        done({confirmed:valid, snapshot:layout()});
    }
    function check() {
        if (!found && layout().valid) {
            found = true;
            requestAnimationFrame(() => requestAnimationFrame(() => {
                if (layout().valid) finish(true);
                else found = false;
            }));
        }
    }
    monitor.observe(document.querySelector('.mail-list'), {subtree:true, childList:true});
    check();
})""".replace("CHECK_LAYOUT",r.CHECK)


def passive(page, url, port, start, fixture, proc):
    open_empty(page, url, port, start, fixture, proc)
    original = page.url
    navigation = []
    page.on("framenavigated", lambda frame: navigation.append(frame.url))
    fixture.listening.clear()
    trigger = monotonic_ns()
    fixture.total = 50
    fixture.push.set()
    state = page.evaluate(OBSERVE)
    measured = r.ms(trigger)
    remaining = (1000 - measured) / 1000
    if remaining > 0:
        sleep(remaining)
    final = page.evaluate(r.CHECK)
    observed = r.ms(trigger)
    assert page.url == original and not navigation
    if state["confirmed"]:
        assert state["snapshot"]["valid"] and final["valid"]
    assert fixture.listening.wait(10)
    assert fixture.sessions == 1
    control = monotonic_ns()
    r.visit(page, url)
    layout = r.visible(page)
    return dict(
        visible_ms=measured if state["confirmed"] else None,
        observed_ms=observed, observation=state, passive=final,
        rearmed_ms=r.ms(trigger, fixture.listening.when),
        original_navigations=0, control_get_ms=r.ms(control), layout=layout,
        sessions=fixture.sessions, fetches=list(r.commands),
    )


def collect(args):
    roots = {"rc3b":args.baseline.resolve(), "rc3c":args.candidate.resolve()}
    python = args.python.absolute()
    assert r.sha(r.DESIGN) == PLAN["frozen_design_sha256"]
    identity = {"rc3b":r.verify(roots["rc3b"],"plan")}
    selected = sorted(
        p for p in roots["rc3c"].rglob("*") if p.is_file() and "__pycache__" not in p.parts
        and (p.relative_to(roots["rc3c"]).parts[0] == "app"
             or p.relative_to(roots["rc3c"]).as_posix() in
             ("desktop.py","VERSION","requirements-py312.lock","workbench_mcp.py"))
    )
    ident = json.loads((DESIGN.parent/"identity.json").read_text())
    manifest = "".join(f'{r.sha(p)}  {p.relative_to(roots["rc3c"])}\n' for p in selected)
    key = r.hashlib.sha256(manifest.encode()).hexdigest()
    assert len(selected) == ident["program_files"] and key == ident["program_manifest_sha256"]
    identity["rc3c"] = dict(files=len(selected), application=ident["application"], digest=key)
    assert {k:v["application"] for k,v in identity.items()} == PLAN["applications"]
    with sync_playwright() as pw:
        browsers = {name:engine(pw,name) for name in r.PLAN["browsers"]}
        try:
            meta = dict(
                utc=strftime("%Y-%m-%dT%H:%M:%SZ",gmtime()), design=r.sha(DESIGN),
                sources={p:r.sha(HERE/p) for p in ("live_receive.py","live_fixture.py","receive50.py","mail_flow.py")},
                programs=identity, python=r.sha(python), driver=platform.python_version(),
                playwright=importlib.metadata.version("playwright"),
                engines={k:b.version for k,b in browsers.items()},
                system=platform.platform(), cpu_max=Path("/sys/fs/cgroup/cpu.max").read_text().strip(),
                memory_max=Path("/sys/fs/cgroup/memory.max").read_text().strip(),
                cpu=next(x.split(":")[-1].strip() for x in Path("/proc/cpuinfo").read_text().splitlines() if x.startswith("model name")),
            )
            print(json.dumps(meta), flush=True)
            for n,spec in enumerate(r.schedule(),1):
                v = spec["version"] = {"rc2":"rc3b","rc3b":"rc3c"}[spec["version"]]
                mode = spec["mode"]
                requests = Counter()
                try:
                    with trial(browsers[spec["engine"]],python,roots[v],mode) as ctx:
                        def request(req):
                            path = urlsplit(req.url).path
                            if path == "/inbox/changes":
                                requests["notices"] += 1
                            if path == "/inbox" and not req.is_navigation_request():
                                requests["index"] += 1
                        ctx[0].on("request",request)
                        result = (passive(*ctx) if mode == "idle_passive"
                                  else r.run_page(*ctx[:3],mode,*ctx[3:5]))
                        assert result["sessions"] == 1
                        assert result["fetches"] == (["headers"] if mode == "manual" else ["headers","flags"])
                except Exception as exc:
                    print(json.dumps(dict(n=n,**spec,error=str(exc)[:240])),flush=True)
                    raise
                print(json.dumps(dict(n=n,**spec,**result,http=requests),separators=(",",":")),flush=True)
        finally:
            for b in browsers.values():
                b.close()


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Assertions required")
    p = argparse.ArgumentParser(description=__doc__)
    for arg in ("python","baseline","candidate"):
        p.add_argument("--"+arg,type=Path,required=True)
    collect(p.parse_args())
