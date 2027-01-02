"""Run from the 6.20 checkout, passing a staged Resources payload and old Python."""

import contextlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

root = Path.cwd()
sys.path[:0] = [str(root), str(root / "benchmarks")]
from live_fixture import engine
from playwright.sync_api import Error, sync_playwright

from scripts.test_native610 import Payload, login, request

a = "7ee8335d441471082b84f20d5f0012a0086e53cf"
b = "f35d467ad0c6b1c1d51c58be04eb5e39018b2d90"
payload = Payload(Path(sys.argv[1]).resolve())
old_python = os.path.abspath(sys.argv[2])
files = subprocess.check_output(
    [
        "git",
        "ls-tree",
        "-r",
        "--name-only",
        b,
        "app",
        "desktop.py",
        "VERSION",
        "workbench_mcp.py",
        "requirements-py312.lock",
        "macos/native_host.py",
    ],
    text=True,
).splitlines()
assert payload.info["CFBundleVersion"] == "620.2" and len(files) == 96
for name in files:
    staged = payload.program / name.removeprefix("macos/")
    assert (
        subprocess.check_output(["git", "show", b + ":" + name]) == staged.read_bytes()
    ), name
guard = """import sys, os
def guard(ev,args):
    if ev in ('smtplib.connect','smtplib.send','subprocess.Popen','os.system','socket.sendto'):
        raise RuntimeError('blocked '+ev)
    if ev in ('socket.connect','socket.getaddrinfo','socket.bind'):
        addr=args[0] if ev=='socket.getaddrinfo' else args[1]
        if isinstance(addr,tuple): addr=addr[0]
        if addr not in ('127.0.0.1','localhost','::1','agent.sock','ui.sock',None) and not (ev!='socket.getaddrinfo' and args[0].family==1):
            raise RuntimeError('blocked '+ev)
sys.addaudithook(guard)
"""
old = (
    guard
    + """
import socket
sys.path.insert(0,sys.argv[1])
import desktop
from app.db import engine
from sqlmodel import Session
from app.models import Company,Contact,EmailDraft
s=socket.socket()
s.bind(('127.0.0.1',0))
desktop.PORT=s.getsockname()[1]
desktop.URL=f'http://127.0.0.1:{desktop.PORT}'
with desktop.local_server(s):
    with Session(engine) as db:
        db.add(Company(id='t',name='Test',domain='test.invalid'))
        db.flush()
        db.add(Contact(id=1,company_id='t',email='test@test.invalid'))
        db.flush()
        db.add(EmailDraft(id=1,company_id='t',contact_id=1,subject='Test',body_html='<p>WB-PREVIEW-620</p>'))
        db.commit()
    print(desktop.PORT,flush=True)
    sys.stdin.readline()
"""
)
new = (
    guard
    + """
from pathlib import Path
sys.path[:0]=sys.argv[1:3]
import native_host
native_host.run(Path(sys.argv[3]))
"""
)


def check(hello, auth):
    origin = "http://127.0.0.1:" + str(hello["port"])
    out = {"http": {}}
    for path in [
        "/",
        "/senders",
        "/settings",
        "/templates",
        "/crm",
        "/send-records",
        "/planner",
        "/linkedin-connections",
        "/linkedin-library",
        "/rules",
        "/compliance",
        "/queue/handoff/status",
        "/reports/sending.xlsx",
        "/api/sync/bd-database/status",
        "/drafts/1/preview",
    ]:
        status, headers, data = request(hello, path, auth)
        out["http"][path] = status
    out.update(
        marker_in_response=b"WB-PREVIEW-620" in data,
        csp=headers.get_all("content-security-policy"),
        unauthenticated_status=request(hello, "/api/sync/bd-database/status")[0],
    )
    with sync_playwright() as pw:
        for name in ["chromium", "webkit"]:
            browser = engine(pw, name)
            context = browser.new_context()
            context.route(
                "**/*",
                lambda r: (
                    r.continue_()
                    if r.request.url.startswith(origin + "/")
                    else r.abort()
                ),
            )
            if auth:
                context.add_cookies(
                    [
                        {
                            "name": "wb_native",
                            "value": auth["Cookie"].split("=", 1)[1],
                            "url": origin + "/",
                            "httpOnly": True,
                            "sameSite": "Strict",
                        }
                    ]
                )
            page = context.new_page()
            errors = []
            page.on(
                "console",
                lambda m, errors=errors: (
                    errors.append(m.text.replace(origin, "<loopback>"))
                    if "frame-ancestors" in m.text
                    else None
                ),
            )
            page.goto(origin + "/", wait_until="load", timeout=10000)
            btn = page.locator('[data-preview-url="/drafts/1/preview"]').first
            result = out[name] = {
                "version": browser.version,
                "button": bool(btn.count()),
                "frame_errors": errors,
            }
            if result["button"]:
                result["direct_click"] = btn.is_visible()
                if result["direct_click"]:
                    btn.click(timeout=3000)
                else:
                    btn.evaluate("b=>b.click()")
                result["frame_visible"] = page.locator("#mail-body iframe").is_visible()
                result["marker_visible"] = False
                for _ in range(20):
                    page.wait_for_timeout(100)
                    try:
                        if any(
                            f.get_by_text("WB-PREVIEW-620").is_visible()
                            for f in page.frames[1:]
                        ):
                            result["marker_visible"] = True
                            break
                    except Error as exc:
                        if "detached" not in str(exc).lower():
                            raise
            browser.close()
    print(json.dumps(out, ensure_ascii=False), flush=True)


os.umask(0o077)
with tempfile.TemporaryDirectory(dir="/tmp") as td:
    lab = Path(td)
    os.environ.update(
        HOME=td, XDG_CONFIG_HOME=td + "/conf", XDG_CACHE_HOME=td + "/cache"
    )
    src = lab / "old"
    src.mkdir()
    subprocess.run(
        ["tar", "-xf", "-", "-C", src],
        input=subprocess.check_output(
            ["git", "archive", a, "app", "desktop.py", "VERSION", "templates"]
        ),
        check=True,
    )
    with subprocess.Popen(
        [old_python, "-I", "-B", "-c", old, src],
        cwd=src,
        env={
            "PATH": "/usr/bin:/bin",
            "HOME": td,
            "WORKBENCH_DATA_DIR": str(src / "data"),
            "DRY_RUN_EMAIL": "true",
            "BOUNCE_SCAN_ENABLED": "false",
        },
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as proc:
        try:
            check({"port": int(proc.stdout.readline())}, {})
        finally:
            proc.stdin.close()
    assert proc.returncode == 0
    profile = lab / "native"
    (profile / "data").mkdir(parents=True)
    (profile / ".native-profile").write_text("Workbench Native 6.1.0\n")
    with (
        contextlib.closing(sqlite3.connect(src / "data/workbench.db")) as db,
        contextlib.closing(sqlite3.connect(profile / "data/workbench.db")) as dest,
    ):
        db.backup(dest)
    with payload.session(
        profile, ["-c", new, payload.program, payload.resources / "packages", profile]
    ) as hello:
        check(hello, login(hello))
