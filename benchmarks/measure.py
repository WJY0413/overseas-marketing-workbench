"""Repeatable isolated process benchmark, requires psutil in driver, optional playwright."""

import argparse
import json
import math
import os
import platform
import socket
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory

import psutil

SEED = """
from app.db import create_db_and_tables, engine
from app.models import Company, Contact, SenderAccount, EmailDraft
from sqlmodel import Session
create_db_and_tables()
from app.seed import seed_defaults
seed_defaults()
with Session(engine) as s:
    s.add(SenderAccount(name='Bench', email='bench@local.invalid', smtp_host='smtp.invalid'))
    for i in range(1000):
        s.add(Company(id=str(i), domain=f'{i}.invalid', name=f'Bench {i}'))
        s.add(Contact(id=i+1, company_id=str(i), email=f'u{i}@local.invalid', full_name=f'Name {i}'))
        if i<100:
            s.add(EmailDraft(contact_id=i+1, company_id=str(i), subject='Synthetic',body_html='x'*8192))
    s.commit()
"""
LAUNCH = """
import sys
def audit(event,args):
    if event == 'socket.connect':
        print('blocked connect',flush=True)
        raise PermissionError("offline test")
sys.addaudithook(audit)
import importlib.util
if importlib.util.find_spec('app.server'):
    from app.server import serve
    serve(int(sys.argv[1]))
else:
    import uvicorn
    uvicorn.run('app.main:app',host='127.0.0.1',port=int(sys.argv[1]),log_level='warning',access_log=False)
"""


def measure(proc):
    # Darwin USS needs task_for_pid. Use public RSS counters without extra rights.
    info = proc.memory_info() if sys.platform == "darwin" else proc.memory_full_info()
    cpu = proc.cpu_times()
    try:
        ctx = proc.num_ctx_switches()
    except (AttributeError, NotImplementedError, psutil.AccessDenied):
        ctx = None
    result = dict(
        rss=info.rss,
        pss=getattr(info, "pss", None),
        threads=proc.num_threads(),
        cpu_ms=round((cpu.user + cpu.system) * 1000, 3),
        voluntary=ctx.voluntary if ctx else None,
        forced=ctx.involuntary if ctx else None,
    )
    if sys.platform.startswith("linux") and hasattr(proc, "io_counters"):
        result.update(proc.io_counters()._asdict())
        for line in Path(f"/proc/{proc.pid}/status").read_text().splitlines():
            if line.startswith("VmHWM:"):
                result["peak_rss"] = int(line.split()[1]) * 1024
    return result


def diff(a, b):
    return {k: b[k] - v for k, v in a.items() if v is not None}


def get(port, path):
    start = time.perf_counter()
    with closing(HTTPConnection("127.0.0.1", port, timeout=15)) as http:
        http.request("GET", path)
        response = http.getresponse()
        size = len(response.read())
        if response.status != 200:
            raise RuntimeError((path, response.status))
    return round((time.perf_counter() - start) * 1000, 3), size


def p(values):
    return [sorted(values)[math.ceil(len(values) * q) - 1] for q in (0.50, 0.95)]


def browser_test(port, paths, executable):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            executable_path=executable, args=["--disable-background-networking"]
        )
        page = browser.new_page()
        url = f"http://127.0.0.1:{port}"

        def memory():
            if not sys.platform.startswith("linux"):
                return None
            children = psutil.Process().children(recursive=True)
            return sum(
                getattr(c.memory_full_info(), "pss", 0)
                for c in children
                if "chrom" in c.name().lower()
            )

        result = dict(blank_pss=memory(), version=browser.version)
        for path in paths:
            durations = []
            for i in range(6):
                res = page.goto(url + path)
                assert res.ok and page.locator("h1").count()
                durations.append(
                    page.evaluate(
                        "performance.getEntriesByType('navigation')[0].loadEventEnd"
                    )
                )
            result[path] = durations
        result["open_pss"] = memory()
        browser.close()
        return result


def run(args):
    root = Path(args.root).resolve()
    version = (root / "VERSION").read_text().strip()
    report = dict(
        version=version,
        machine=platform.platform(),
        python=subprocess.check_output([args.python, "-V"], text=True).strip(),
        cpu_count=os.cpu_count(),
        runs=[],
    )
    paths = [
        "/",
        "/crm?library=dealer",
        "/send-records",
        "/templates",
        "/settings",
        "/planner",
    ]
    if (root / "app/templates/inbox.html").exists():
        paths[1:1] = ["/inbox", "/address-book"]
    with TemporaryDirectory() as home:
        env = dict(
            PATH=os.environ["PATH"],
            HOME=home,
            PYTHONPATH=str(root),
            WORKBENCH_DATA_DIR=home,
            DRY_RUN_EMAIL="true",
            BOUNCE_SCAN_ENABLED="false",
            PYTHONNOUSERSITE="1",
        )
        if args.eager:
            env["WORKBENCH_EAGER"] = "1"
            report["eager"] = True
        subprocess.run([args.python, "-c", SEED], cwd=home, env=env, check=True)
        for i in range(args.runs):
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            start = time.monotonic()
            proc = subprocess.Popen(
                [args.python, "-c", LAUNCH, str(port)],
                cwd=home,
                env=env,
                stdout=subprocess.PIPE,
            )
            try:
                while True:
                    try:
                        get(port, "/health")
                        break
                    except OSError:
                        if proc.poll() is not None or time.monotonic() - start > 20:
                            raise
                        time.sleep(0.005)
                row = dict(
                    ready_ms=round((time.monotonic() - start) * 1000, 3), pages={}
                )
                process = psutil.Process(proc.pid)
                row["ready"] = measure(process)
                if i == 0:
                    time.sleep(1.3)
                    before = measure(process)
                    time.sleep(args.idle)
                    row["idle_s"] = args.idle
                    row["idle"] = measure(process)
                    row["idle_delta"] = diff(before, row["idle"])
                for path in paths:
                    samples = [get(port, path) for _ in range(args.pages + 1)]
                    row["pages"][path] = dict(
                        first=samples[0][0],
                        repeat=p([x[0] for x in samples[1:]]),
                        bytes=samples[-1][1],
                        samples=[x[0] for x in samples[1:]],
                    )
                    if path == "/address-book":
                        row["mail_view"] = measure(process)
                row["active"] = measure(process)
                if i == 0 and args.browser:
                    row["browser"] = browser_test(port, paths, args.browser)
                report["runs"].append(row)
            finally:
                proc.terminate()
                out = proc.communicate(timeout=15)[0]
                assert b"blocked connect" not in out
        with closing(sqlite3.connect(Path(home) / "workbench.db")) as db:
            assert db.execute("select count(*) from contacts").fetchone()[0] == 1000
    report["ready_p50_p95"] = p([x["ready_ms"] for x in report["runs"]])
    report["pages_per_repeat"] = args.pages
    report["first_p50_p95"] = {
        path: p([x["pages"][path]["first"] for x in report["runs"]]) for path in paths
    }
    report["repeat_p50_p95"] = {
        path: p([v for x in report["runs"] for v in x["pages"][path]["samples"]])
        for path in paths
    }
    report["startup_dashboard_p50_p95"] = p(
        [x["ready_ms"] + x["pages"]["/"]["first"] for x in report["runs"]]
    )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root")
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--idle", type=float, default=12)
    parser.add_argument("--pages", type=int, default=10)
    parser.add_argument("--browser")
    parser.add_argument("--eager", action="store_true")
    run(parser.parse_args())
