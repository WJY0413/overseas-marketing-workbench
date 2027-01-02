"""AB/BA WebKit smoke on two completed synthetic runs, in fresh native profiles.

This checks repeated page usability after restart. The in-process post-drain
measurements are separate (trial.py --cost). No real delivery or accounts.
"""
from contextlib import ExitStack, closing
import json
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import time

from playwright.sync_api import sync_playwright

from cost import percentiles

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.test_native610 import Payload


def open_page(stack, browser, root, profile, version, errors, planner):
    payload = Payload(root / "payload")
    assert payload.info["CFBundleVersion"] == version
    run = root / ("seed" if planner else "run01")
    if not planner:
        report = json.loads((run / "audit.json").read_text())
        assert report["unique_to"] == 1000 and report["external"] == 0
    profile.mkdir(mode=0o700)
    (profile / ".native-profile").write_text("Workbench Native 6.1.0\n")
    (profile / "data").mkdir(mode=0o700)
    source = (run / "data/workbench.db").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(source, uri=True)) as db:
        assert db.execute("SELECT count(*) FROM email_drafts WHERE status IN ('queued','sending')").fetchone() == (0,)
        assert db.execute("SELECT count(*) FROM activity_records WHERE activity_id>13689").fetchone() == (0 if planner else 1000,)
        assert db.execute("SELECT count(*) FROM sender_accounts WHERE smtp_host='mock.invalid'").fetchone() == (4,)
        with closing(sqlite3.connect(profile / "data/workbench.db")) as copy:
            db.backup(copy)
    hello = stack.enter_context(payload.session(profile))
    origin = f"http://127.0.0.1:{hello['port']}"
    page = browser.new_page(viewport={"width": 1280, "height": 860})
    stack.callback(page.close)
    page.set_default_timeout(12000)
    page.on("pageerror", lambda _: errors.append("page"))
    page.on("response", lambda r: errors.append(r.status) if r.status >= 400 else None)

    def local(route):
        if route.request.url.startswith(origin + "/"):
            return route.continue_()
        errors.append("off-origin")
        route.abort()

    page.route("**/*", local)
    page.set_extra_http_headers({"X-Workbench-Launch": hello["grant"]})
    assert page.goto(origin + "/inbox").status == 200
    page.set_extra_http_headers({})
    assert page.request.get(origin + "/api/sync/bd-database/status").status == 200
    assert page.goto(origin + "/inbox").status == 200
    return page


def cycle(page):
    samples = {}
    for name, ready in [
        ("address-book", page.locator('section.content.mail input[name="q"]')),
        ("inbox", page.get_by_text("连接第一个收件账户", exact=True)),
    ]:
        start = time.monotonic()
        page.locator(f'#main-nav a[href="/{name}"]').click()
        ready.wait_for()
        assert ready.is_enabled()
        samples[name] = round((time.monotonic() - start) * 1000, 2)
    return samples


def plan(page):
    start = time.monotonic()
    page.locator('#main-nav a[href="/planner"]').click()
    page.select_option("#planner-library", "dealer")
    opened = time.monotonic()
    with page.expect_response("**/api/planner/run") as reply:
        page.click("#run-planner")
    data = reply.value.json()
    assert len(data["planned"]) == 1000
    page.locator("#planner-preview tbody tr").first.wait_for()
    done = time.monotonic()
    page.locator('#main-nav a[href="/inbox"]').click()
    page.get_by_text("连接第一个收件账户", exact=True).wait_for()
    return dict(open=round((opened - start) * 1000, 2), visible=round((done - opened) * 1000, 2))


def main(old, new, planner=False):
    os.umask(0o077)
    errors = []
    rows = []
    with TemporaryDirectory() as tmp, sync_playwright() as pw, ExitStack() as stack:
        browser = pw.webkit.launch()
        stack.callback(browser.close)
        pages = {v: open_page(stack, browser, Path(folder).resolve(), Path(tmp) / v, v, errors, planner)
                 for v, folder in [("610.7", old), ("610.8", new)]}
        action = plan if planner else cycle
        warm = {v: action(p) for v, p in pages.items()}
        for i in range(4 if planner else 20):
            for v in list(pages)[::(-1 if i % 2 else 1)]:
                rows.append(dict(version=v, **action(pages[v])))
        report = {v: {k: percentiles([r[k] for r in rows if r["version"] == v])
                      for k in warm[v]} for v in pages}
        assert not errors, errors
        print(json.dumps(dict(webkit=browser.version, warmup=warm, samples_ms=rows,
                              summary_ms=report, errors=errors), indent=2))


if __name__ == "__main__":
    if not __debug__ or len(sys.argv) < 3 or sys.argv[3:] not in ([], ["--planner"]):
        raise SystemExit("python benchmarks/campaign/switch.py OLD_LAB NEW_LAB [--planner]")
    main(*sys.argv[1:3], planner="--planner" in sys.argv)
