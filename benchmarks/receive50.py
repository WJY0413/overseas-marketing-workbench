"""Serial, headless first-receipt test. Native programs only, no operator profiles."""

import argparse
import hashlib
import importlib.metadata
import itertools
import json
import os
from pathlib import Path
import platform
import socket
import socketserver
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic_ns, sleep, strftime, gmtime

from playwright.sync_api import sync_playwright

from mail_flow import APP, FakeServer, commands
from measure import get

ROOT = Path(__file__).resolve().parent
DESIGN = ROOT / "results/receive50/design.json"
PLAN = json.loads(DESIGN.read_text())

# A full list needs scrolling. Check every row has layout and the first is in view.
CHECK = """() => {
 const rows = [...document.querySelectorAll('.mail-list .mail-row')];
 const unread = document.querySelectorAll('.mail-list [aria-label="未读"]').length;
 const bounds = rows[0]?.querySelector('strong')?.getBoundingClientRect();
 const valid = rows.length === 50 && unread === 50 && rows.every((row,i) =>
   row.offsetWidth > 0 && row.offsetHeight > 0 && getComputedStyle(row).visibility === 'visible' &&
   row.querySelector('strong').textContent.trim() === 'Fixture ' + (50-i) + ' epoch 90') &&
   bounds.top >= 0 && bounds.bottom <= innerHeight && bounds.left < innerWidth &&
   bounds.right > 0 && document.visibilityState === 'visible';
 return {rows:rows.length, unread, valid};
}"""


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify(root, folder):
    ref = json.loads((ROOT / "results" / folder / "identity.json").read_text())
    files = sorted(p for p in root.rglob("*") if p.is_file() and "__pycache__" not in p.parts)
    manifest = "".join(f"{sha(p)}  {p.relative_to(root)}\n" for p in files)
    digest = hashlib.sha256(manifest.encode()).hexdigest()
    assert digest == ref["program_manifest_sha256"]
    return dict(files=len(files), application=ref["application"], digest=digest)


def schedule():
    cells = list(itertools.product(PLAN["browsers"], PLAN["modes"]))
    for i in range(PLAN["rounds"]):
        shift = i % len(cells)
        for engine, mode in cells[shift:] + cells[:shift]:
            for version in (("rc3b", "rc2") if i % 2 else ("rc2", "rc3b")):
                yield dict(round=i, engine=engine, mode=mode, version=version)


class Listening(Event):
    def set(self):
        self.when = monotonic_ns()
        super().set()


def visible(page):
    page.wait_for_function("() => (" + CHECK + ")().valid")
    page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => done(true))))")
    result = page.evaluate(CHECK)
    assert result["valid"], result
    return result


def ms(start, end=None):
    return round(((end or monotonic_ns()) - start) / 1e6, 3)


def visit(page, url):
    assert page.goto(url, wait_until="load").status == 200


def run_page(page, url, port, mode, start, fixture):
    for _ in range(1200):
        try:
            get(port, "/health")
            break
        except OSError:
            sleep(0.01)
    else:
        raise TimeoutError("health")
    out = dict(health_ms=ms(start))
    if mode != "manual":
        assert fixture.listening.wait(10)
        out["first_idle_ms"] = ms(start, fixture.listening.when)
    if mode == "idle_start":
        trigger = start
        out["navigation_ms"] = ms(trigger)
        visit(page, url)
    else:
        visit(page, url)
        assert page.evaluate(CHECK)["rows"] == 0 and not commands
        if mode == "manual":
            assert fixture.sessions == 0
            trigger = monotonic_ns()
            page.get_by_role("button", name="刷新 · sample").click()
        else:
            assert fixture.sessions == 1
            fixture.listening.clear()
            trigger = monotonic_ns()
            fixture.total = 50
            fixture.push.set()
            if mode == "idle_passive":
                # The unmodified page has no push listener or polling. Observe
                # without navigating. A later control GET cannot satisfy the gate.
                sleep(PLAN["gate_ms"] / 1000)
                observation = page.evaluate(CHECK)
                out.update(passive=observation, observed_ms=ms(trigger))
            assert fixture.listening.wait(10)
            out["rearmed_ms"] = ms(trigger, fixture.listening.when)
            out["navigation_ms"] = ms(trigger)
            visit(page, url)
    layout = visible(page)
    elapsed = ms(trigger)
    if mode == "idle_passive":
        out["visible_ms"] = None
        out["control_get_ms"] = round(elapsed - out["navigation_ms"], 3)
    else:
        out["visible_ms"] = elapsed
    assert fixture.sessions == 1 and commands.count("headers") == 1
    assert set(commands) <= {"headers", "flags"}
    out.update(layout=layout, sessions=fixture.sessions, fetches=list(commands))
    return out


def trial(browser, mode, root, python):
    class Fixture(FakeServer):
        total = 50 if mode in ("manual", "idle_start") else 0
        sessions = 0
        listening = Listening()
        push = Event()

    commands.clear()
    with TemporaryDirectory() as work, socketserver.ThreadingTCPServer(
        ("127.0.0.1", 0), Fixture
    ) as server:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        home = f"http://127.0.0.1:{port}/inbox"
        env = dict(
            PATH=os.environ["PATH"], HOME=work, PYTHONPATH=str(root),
            WORKBENCH_DATA_DIR=work, DRY_RUN_EMAIL="true",
            WORKBENCH_IDLE_ACCOUNT="" if mode == "manual" else "sample",
            WORKBENCH_INBOXES=json.dumps({"sample":{"host":"fixture.invalid","username":"fixture"}}),
            PYTHONNOUSERSITE="1",
        )
        context = browser.new_context(viewport={"width":1280,"height":800})
        page = context.new_page()
        page.set_default_timeout(10000)
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        thread = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            start = monotonic_ns()
            proc = subprocess.Popen(
                [python, "-B", "-P", "-c", APP, str(port), str(server.server_address[1])],
                cwd=work, env=env,
            )
            try:
                result = run_page(page, home, port, mode, start, Fixture)
                assert not errors, errors
                return result
            finally:
                proc.terminate()
                proc.wait(timeout=20)
        finally:
            server.shutdown()
            thread.join()
            context.close()


def run(args):
    roots = dict(rc2=args.rc2.resolve(), rc3b=args.rc3b.resolve())
    identity = {k:verify(root, "checkpoint" if k=="rc2" else "plan") for k,root in roots.items()}
    assert {k:v["application"] for k,v in identity.items()} == PLAN["applications"]
    python = args.python.absolute()
    with sync_playwright() as pw:
        browsers = dict(
            chromium=pw.chromium.launch(executable_path=args.chromium, args=["--disable-background-networking"]),
            webkit=pw.webkit.launch(),
        )
        try:
            meta = dict(
                utc=strftime("%Y-%m-%dT%H:%M:%SZ",gmtime()), design=sha(DESIGN),
                runner=sha(Path(__file__)), fixture=sha(ROOT/"mail_flow.py"),
                programs=identity, python=sha(python),
                runtime=subprocess.check_output([python,"-I","-B","--version"],text=True).strip(),
                driver=platform.python_version(), playwright=importlib.metadata.version("playwright"),
                engines={k:b.version for k,b in browsers.items()},
                system=platform.platform(), cpu_max=Path("/sys/fs/cgroup/cpu.max").read_text().strip(),
                memory_max=Path("/sys/fs/cgroup/memory.max").read_text().strip(),
                cpu=next(x.split(":")[-1].strip() for x in Path("/proc/cpuinfo").read_text().splitlines() if x.startswith("model name")),
            )
            print(json.dumps(meta),flush=True)
            for n, spec in enumerate(schedule(),1):
                try:
                    result = trial(browsers[spec["engine"]], spec["mode"], roots[spec["version"]], python)
                except Exception as exc:
                    print(json.dumps(dict(n=n,**spec,error=str(exc)[:240])),flush=True)
                    raise
                print(json.dumps(dict(n=n,**spec,**result),separators=(",",":")),flush=True)
        finally:
            for b in browsers.values():
                b.close()


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Assertions required")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python",required=True,type=Path)
    parser.add_argument("--rc2",required=True,type=Path)
    parser.add_argument("--rc3b",required=True,type=Path)
    parser.add_argument("--chromium",default="/usr/bin/chromium")
    run(parser.parse_args())
