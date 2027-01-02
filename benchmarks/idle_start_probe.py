"""One bounded diagnostic for the frozen Linux receipt fixture. No acceptance runs."""

from collections import Counter
from contextlib import ExitStack
from datetime import datetime, timezone
import hashlib
from importlib.metadata import version
import json
import os
from pathlib import Path
import platform
from time import monotonic_ns
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

import live_fixture as fixture
from live_report import DATA, ROOT, digest, load_trials
import receive50 as r

DESIGN = ROOT / "results/idle-start/design.json"
PLAN = json.loads(DESIGN.read_text())
BASE = Path("/workspace/next/plan-fixture")
PYTHON = BASE / "runtime/bin/python"
ROOTS = {"B": BASE / "program", "C": Path("/workspace/next/live/candidate")}
ENGINES = {"C": "chromium", "W": "webkit"}

# Only the local test connector in the child gets these stopwatch reads.
# Store relative times later, after the original visibility assertion.
MARK = """
import time
def mark(label):
    point = time.monotonic_ns(), time.process_time_ns()
    with open("fixture-clock", "a") as f:
        print(label, *point, file=f)
mark("server_begin")
"""


def verify():
    assert digest(DATA / "samples.jsonl") == PLAN["formal_sha256"]
    load_trials(DATA / "samples.jsonl")
    meta = json.loads((DATA / "samples.jsonl").read_text().splitlines()[0])
    assert digest(PYTHON) == meta["python"]
    assert r.verify(ROOTS["B"], "plan") == meta["programs"]["rc3b"]
    root = ROOTS["C"]
    paths = sorted(p for p in root.rglob("*") if p.is_file() and "__pycache__" not in p.parts
                   and (p.relative_to(root).parts[0] == "app" or p.relative_to(root).as_posix()
                        in ("desktop.py", "workbench_mcp.py", "VERSION", "requirements-py312.lock")))
    manifest = "".join(f"{digest(p)}  {p.relative_to(root)}\n" for p in paths)
    assert hashlib.sha256(manifest.encode()).hexdigest() == meta["programs"]["rc3c"]["digest"]
    assert len(paths) == 87 and len(PLAN["blocks"]) == 4
    assert version("playwright") == meta["playwright"] and platform.python_version() == meta["driver"]
    assert fixture.APP == r.APP and 'raise PermissionError("No other sockets")' in r.APP
    assert platform.platform() == meta["system"]
    assert Path("/sys/fs/cgroup/cpu.max").read_text().strip() == meta["cpu_max"]
    assert Path("/sys/fs/cgroup/memory.max").read_text().strip() == meta["memory_max"]
    assert meta["cpu"] in Path("/proc/cpuinfo").read_text()
    return meta


def snapshot(pid, start):
    now = monotonic_ns()
    service = Path(f"/proc/{pid}")
    st = service.joinpath("stat").read_text().rsplit(")", 1)[1].split()
    run, wait, slices = map(int, service.joinpath("schedstat").read_text().split())
    group = dict(line.split() for line in Path("/sys/fs/cgroup/cpu.stat").read_text().splitlines())
    steal = [int(line.split()[8]) for line in Path("/proc/stat").read_text().splitlines()
             if line.startswith("cpu") and line[3].isdigit()]
    return dict(ms=r.ms(start, now), service_ticks=int(st[11])+int(st[12]),
                leader_cpu=int(st[36]), leader_run_ns=run, leader_wait_ns=wait, slices=slices,
                vm_steal_ticks=steal, throttled_us=int(group["throttled_usec"]),
                throttles=int(group["nr_throttled"]), read_ms=r.ms(now))


def observe(ctx):
    page, url, port, start, server, proc = ctx
    http = Counter()
    page.on("request", lambda req: http.update([urlsplit(req.url).path]))
    stamps = {"spawn_return": snapshot(proc.pid, start)}
    get, visit = r.get, r.visit
    polls = 0

    def health(*args):
        nonlocal polls
        polls += 1
        value = get(*args)
        stamps["health"] = snapshot(proc.pid, start)
        return value

    def navigate(*args):
        stamps["before_visit"] = snapshot(proc.pid, start)
        visit(*args)
        stamps["after_load"] = snapshot(proc.pid, start)

    try:
        r.get, r.visit = health, navigate
        end = r.run_page(page, url, port, "idle_start", start, server)
    finally:
        r.get, r.visit = get, visit
    stamps["visible"] = snapshot(proc.pid, start)
    assert end["fetches"] == ["headers", "flags"] and end["sessions"] == 1
    # Diagnostics below are outside the timed section.
    clock = Path(f"/proc/{proc.pid}/cwd/fixture-clock").read_text()
    marks = {name: [r.ms(start, int(t)), round(int(cpu)/1e6, 3)]
             for name, t, cpu in (line.split() for line in clock.splitlines())}
    nav = page.evaluate("""() => {
        const n = performance.getEntriesByType('navigation')[0];
        if (!n) return null;
        return [n.requestStart,n.responseStart,n.responseEnd,n.domContentLoadedEventEnd,n.loadEventEnd];
    }""")
    return dict(**end, polls=polls, launcher_wall_cpu_ms=marks, stamps=stamps,
                page_navigation_ms=nav, http=http)


def main():
    meta = verify()
    fixture.APP = (r.APP.replace("from app.server import serve", MARK+"from app.server import serve")
                   .replace("from app.services import inbox", 'mark("server_end")\nfrom app.services import inbox\nmark("inbox_end")')
                   .replace("    from imapclient import IMAPClient",
                            '    mark("connector")\n    from imapclient import IMAPClient\n    mark("client_imported")'))
    print(json.dumps(dict(utc=datetime.now(timezone.utc).isoformat(), formal=meta,
                          script=digest(Path(__file__)), design=digest(DESIGN),
                          clock_hz=os.sysconf("SC_CLK_TCK"), cpus=sorted(os.sched_getaffinity(0)),
                          roots={k:str(v) for k,v in ROOTS.items()}, runtime=str(PYTHON))), flush=True)
    n = 0
    with sync_playwright() as pw:
        for block, (order, *pairs) in enumerate(PLAN["blocks"], 1):
            with ExitStack() as stack:
                engines = {}
                for key in order:
                    browser = engines[key] = fixture.engine(pw, ENGINES[key])
                    stack.callback(browser.close)
                    assert browser.version == meta["engines"][ENGINES[key]]
                for key, first, second in pairs:
                    for v in (first, second):
                        n += 1
                        spec = dict(n=n, block=block, launch=order, engine=ENGINES[key], version="rc3"+v.lower())
                        try:
                            with fixture.trial(engines[key], PYTHON, ROOTS[v], "idle_start") as ctx:
                                row = observe(ctx)
                        except Exception as exc:
                            print(json.dumps(dict(**spec, error=type(exc).__name__)), flush=True)
                            raise
                        print(json.dumps(dict(**spec, **row), separators=(",", ":")), flush=True)
    assert n == 16


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Assertions required")
    main()
