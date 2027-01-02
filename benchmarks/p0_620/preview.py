"""Check the native response in Linux engines with an ephemeral draft and no remote access."""

import json
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "benchmarks")]
from live_fixture import engine

from scripts.test_native610 import Payload, login, request

OFFLINE = """
import sys
def deny(event,args):
    if event in ('socket.connect','socket.getaddrinfo','socket.sendto','smtplib.connect','subprocess.Popen'):
        raise PermissionError(event)
sys.addaudithook(deny)
sys.path[:0]=sys.argv[1:3]
import native_host
native_host.run(native_host.Path(sys.argv[3]))
"""
MARKER = "SYNTHETIC-PREVIEW"
BODY = f"""<p>{MARKER}</p><script>document.body.textContent='EXECUTED'</script>
<img src="https://fixture.invalid/tracker"><iframe src="/settings"></iframe>"""


def check(browser, name, h, cookie, active):
    origin = "http://127.0.0.1:" + str(h["port"])
    ctx = browser.new_context()
    ctx.add_cookies(
        [
            {
                "name": "wb_native",
                "value": cookie["Cookie"].split("=", 1)[1],
                "url": origin + "/",
                "httpOnly": True,
                "sameSite": "Strict",
            }
        ]
    )
    blocked = []

    def local(route):
        url = route.request.url
        if not url.startswith(origin + "/") or url == origin + "/settings":
            blocked.append("unexpected request")
            return route.abort()
        return route.continue_()

    ctx.route("**/*", local)
    page = ctx.new_page()
    errors = []
    page.on(
        "console",
        lambda m: (
            errors.append("frame-ancestors") if "frame-ancestors" in m.text else None
        ),
    )
    assert page.goto(origin + "/", timeout=15000).status == 200
    btn = page.locator('[data-preview-url="/drafts/1/preview"]').first
    assert btn.is_visible()
    btn.click(timeout=5000)
    frame = page.frame_locator("#mail-body iframe")
    frame.get_by_text(MARKER, exact=True).wait_for(state="visible", timeout=5000)
    assert "EXECUTED" not in frame.locator("body").inner_text()
    assert page.locator("#mail-body iframe").get_attribute("sandbox") == ""
    assert not blocked and not errors, (blocked, errors)
    assert json.loads(request(h, "/health", cookie)[2])["core"] == active
    print(
        json.dumps(
            {
                "engine": name,
                "version": browser.version,
                "core": active,
                "marker_visible": True,
                "script_ran": False,
                "unexpected_requests": len(blocked),
                "ancestor_errors": len(errors),
            }
        ),
        flush=True,
    )
    ctx.close()


def main(p):
    with TemporaryDirectory(dir="/tmp") as temp:
        os.environ.update(
            HOME=temp, XDG_CONFIG_HOME=temp + "/config", XDG_CACHE_HOME=temp + "/cache"
        )
        profile = Path(temp) / "test"
        with p.session(
            profile, ["-c", OFFLINE, p.program, p.resources / "packages", profile]
        ) as h:
            cookie = login(h)
            assert request(h, "/templates", cookie)[0] == 200
            with closing(sqlite3.connect(profile / "data/workbench.db")) as db:
                # Fill required values via the application's model in a separate offline Python.
                assert db.execute("SELECT COUNT(*) FROM email_drafts").fetchone() == (
                    0,
                )
            import subprocess

            seed = (
                OFFLINE.split("import native_host")[0]
                + """
import os
os.environ.update(WORKBENCH_DATA_DIR=sys.argv[3],DRY_RUN_EMAIL='true')
from app.db import engine
from app.models import Company, Contact, EmailDraft
from sqlmodel import Session
with Session(engine) as db:
    db.add(Company(id='demo', name='Sample', domain='fixture.invalid'))
    db.flush()
    db.add(Contact(id=1,company_id='demo',email='demo@fixture.invalid'))
    db.flush()
    db.add(EmailDraft(id=1,company_id='demo',contact_id=1,subject='Test',body_html=sys.argv[4]))
    db.commit()
"""
            )
            subprocess.run(
                p.flags
                + [
                    "-c",
                    seed,
                    p.program,
                    p.resources / "packages",
                    profile / "data",
                    BODY,
                ],
                env={"HOME": temp, "PATH": "/usr/bin:/bin"},
                cwd=temp,
                check=True,
            )
            with sync_playwright() as pw:
                for active in (False, True):
                    if active:
                        assert request(h, "/api/sync/bd-database/status", cookie)[0] == 200
                    url = "/drafts/1/preview"
                    assert request(h, url)[0] == 403
                    assert (
                        request(h, url, cookie | {"Sec-Fetch-Site": "cross-site"})[0]
                        == 403
                    )
                    for path in ["/", "/settings", "/drafts/2/preview"]:
                        assert "frame-ancestors 'none'" in ",".join(
                            request(h, path, cookie)[1].get_all(
                                "content-security-policy"
                            )
                        )
                    code, headers, data = request(h, url, cookie)
                    csp = ",".join(headers.get_all("content-security-policy"))
                    assert code == 200 and data.decode() == BODY
                    for part in [
                        "frame-ancestors 'self'",
                        "sandbox",
                        "default-src 'none'",
                        "form-action 'none'",
                        "img-src data:;",
                    ]:
                        assert part in csp, part
                    for name in ("chromium", "webkit"):
                        browser = engine(pw, name)
                        try:
                            check(browser, name, h, cookie, active)
                        finally:
                            browser.close()


if __name__ == "__main__":
    os.umask(0o077)
    main(Payload(Path(sys.argv[1]).resolve()))
