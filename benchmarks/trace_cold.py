"""Test-only phase timing. No profiling hook or runtime flag in the shipped server."""

import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from playwright.sync_api import sync_playwright
from measure import LAUNCH, SEED, get
from large_inbox import SEED as MAIL

# Wrap the original imports rather than importing the target dependencies early.
PROBES = r"""
import time
import importlib.machinery as machinery
clock=time.monotonic
loader=machinery.SourceFileLoader
execute=loader.exec_module
def emit(name,t):
    print(name,round(1000*(clock()-t),3),flush=True)
def wrap(module,attr,label):
    fn=getattr(module,attr)
    def timed(*a,**kw):
        t=clock()
        try:return fn(*a,**kw)
        finally:emit(label,t)
    setattr(module,attr,timed)
def track(self,mod):
    name=mod.__name__
    t=clock()
    execute(self,mod)
    if name in ('uvicorn','app.server','app.main','app.entry','app.services.inbox','app.crm_view','fastapi','sqlmodel','jinja2','sqlalchemy','app.models','starlette.templating','app.agent_api'):
        emit("import:"+name,t)
    if name=='app.main':
        wrap(mod,'startup','dispatch_startup')
    if name=='app.entry':
        orig=mod.app
        async def traced(scope,receive,send):
            if scope['type']!='http' or scope['path'] not in ['/inbox','/crm','/send-records','/crm/companies','/templates']:
                return await orig(scope,receive,send)
            t=clock()
            print('begin',scope['path'],flush=True)
            await orig(scope,receive,send)
            emit('ASGI',t)
        mod.app=traced
    if name=='anyio.to_thread':
        fn=mod.run_sync
        async def pooled(f,*a,**kw):
            start=clock()
            def worker(*args):
                emit("wait_worker",start)
                return f(*args)
            return await fn(worker,*a,**kw)
        mod.run_sync=pooled
    if name=='starlette.templating':
        wrap(mod.Jinja2Templates,'TemplateResponse','template')
    if name=='app.crm_view':
        wrap(mod,'snapshot','read_projection')
    if name=='app.services.inbox':
        wrap(mod,'search','search')
    if name=='sqlite3.dbapi2':
        orig_connect=mod.connect
        class C(mod.Cursor):
            def execute(self,*a,**kw):
                t=clock()
                try:return super().execute(*a,**kw)
                finally:emit('sqlite_execute',t)
        class D(mod.Connection):
            def cursor(self,*a,**kw):
                kw.setdefault('factory',C)
                return super().cursor(*a,**kw)
            def execute(self,*a,**kw):return self.cursor().execute(*a,**kw)
        def connect(*a,**kw):
            kw.setdefault('factory',D)
            return orig_connect(*a,**kw)
        mod.connect=connect
loader.exec_module=track
"""


def run(args):
    root = Path(args.root).resolve()
    output = []
    with TemporaryDirectory() as home, sync_playwright() as pw:
        env = dict(
            PATH=os.environ["PATH"],
            HOME=home,
            PYTHONPATH=str(root),
            WORKBENCH_DATA_DIR=home,
            DRY_RUN_EMAIL="true",
            WORKBENCH_INBOXES=json.dumps(
                {"sample": {"host": "invalid", "username": "fixture"}}
            ),
        )
        subprocess.run([args.python, "-c", SEED + MAIL], cwd=home, env=env, check=True)
        browser = pw.chromium.launch(
            executable_path=args.browser, args=["--disable-background-networking"]
        )
        for i in range(args.runs):
            row = {}
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            page = browser.new_page()
            url = f"http://127.0.0.1:{port}"
            with open(Path(home) / "trace", "w+") as log:
                start = monotonic()
                proc = subprocess.Popen(
                    [args.python, "-c", PROBES + LAUNCH, str(port)],
                    cwd=home,
                    env=env,
                    stdout=log,
                )
                try:
                    for _ in range(1000):
                        try:
                            get(port, "/health")
                            break
                        except OSError:
                            if proc.poll() is not None:
                                raise
                            sleep(0.01)
                    row["ready"] = round((monotonic() - start) * 1000, 2)
                    for key, path, sel in [
                        ("inbox", "/inbox", ".mail-list .mail-row"),
                        ("crm", "/crm?library=dealer", ".crm-company summary"),
                        ("repeat", "/crm?library=dealer", ".crm-company summary"),
                        ("next", "/send-records", "h1"),
                    ]:
                        r = page.goto(url + path)
                        assert r.ok and page.locator(sel).first.is_visible()
                        if key == "inbox":
                            assert (
                                page.locator(sel).count() == 50
                                and page.get_by_role(
                                    "button", name="刷新 · sample"
                                ).is_enabled()
                            )
                        if key in ("crm", "repeat"):
                            assert page.locator(".crm-company").count() == 10
                            page.locator(sel).first.evaluate("x=>x.click()")
                            assert page.locator(
                                ".crm-company[open] .crm-contact"
                            ).first.is_visible()
                        row[key] = page.evaluate("""async()=>{
                          const n=performance.getEntriesByType('navigation')[0];
                          await new Promise(ok=>requestAnimationFrame(()=>requestAnimationFrame(ok)));
                          return {ttfb:n.responseStart-n.requestStart, responseEnd:n.responseEnd,
                          load:n.loadEventEnd,checked_frame:performance.now()};
                        }""")
                    # Do not charge a delayed activation to a later unreported click.
                    # One synthetic write to the real endpoint, no redirect or mail.
                    stamp = monotonic()
                    resp = page.request.post(
                        url + "/crm/companies",
                        form={"library": "terminal", "company": f"Write {i}"},
                        max_redirects=0,
                    )
                    row["first_write_ms"] = round((monotonic() - stamp) * 1000, 3)
                    assert (
                        resp.status == 303
                        and "/crm?library=terminal" in resp.headers["location"]
                    )
                    row["core_after_write"] = page.request.get(url + "/health").json()[
                        "core"
                    ]
                    stamp = monotonic()
                    assert page.request.get(url + "/templates").status == 200
                    row["first_templates_ms"] = round((monotonic() - stamp) * 1000, 3)
                    assert page.request.get(url + "/health").json()["core"] is True
                finally:
                    proc.terminate()
                    proc.wait(15)
                    page.close()
                log.seek(0)
                part = "process"
                spans = {part: {}}
                for line in log:
                    assert "blocked connect" not in line
                    tag, value = line.split()
                    if tag == "begin":
                        part = value if value not in spans else "repeat"
                        spans[part] = {}
                    else:
                        spans[part][tag] = round(
                            spans[part].get(tag, 0) + float(value), 3
                        )
                row["spans"] = spans
                output.append(row)
        print(json.dumps(dict(chromium=browser.version, runs=output), indent=2))
        browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("root")
    parser.add_argument("--python", required=True)
    parser.add_argument("--browser", default="/usr/bin/chromium")
    parser.add_argument("--runs", type=int, default=3)
    run(parser.parse_args())
