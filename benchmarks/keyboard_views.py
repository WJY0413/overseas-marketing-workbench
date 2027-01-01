"""Headless semantic and keyboard checks. Neither Safari nor screen-reader certification."""

import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
from tempfile import TemporaryDirectory
from time import sleep

from playwright.sync_api import sync_playwright
from large_inbox import SEED as MAIL
from measure import get, LAUNCH, SEED


def check(pw, args, url, engine):
    options = {"executable_path": args.browser} if engine == "chromium" else {}
    browser = getattr(pw, engine).launch(**options)
    page = browser.new_page(viewport={"width": 1280, "height": 800})
    page.set_default_timeout(6000)
    errors = []
    page.on("pageerror", lambda msg: errors.append(str(msg)))
    observations = {"engine": engine, "version": browser.version}
    assert page.goto(url + "/inbox").ok
    assert page.get_by_role("heading", name="收件箱", exact=True).is_visible()
    assert page.get_by_role("img", name="未读").count() == 50
    assert page.get_by_role("navigation", name="主导航").count() == 1
    search = page.get_by_role("searchbox", name="本地搜索")
    page.keyboard.press("/")
    assert search.evaluate("x=>x===document.activeElement")
    page.locator(".mail-row").first.press("ArrowDown")
    focus = page.locator(".mail-row").nth(1)
    assert focus.evaluate(
        "x=>x===document.activeElement && getComputedStyle(x).outlineStyle!=='none'"
    )
    focus.press("ArrowUp")
    assert page.locator(".mail-row").first.evaluate("x=>x===document.activeElement")
    observations["unread_count"] = 50
    observations["reflow"] = []
    for width in [640, 375, 320]:
        page.set_viewport_size(dict(width=width, height=720))
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        toggle = page.get_by_role("button", name="导航", exact=True)
        toggle.press("Enter")
        assert toggle.get_attribute("aria-expanded") == "true"
        page.locator('#main-nav a[href="/address-book"]').press("Escape")
        assert toggle.evaluate(
            "x=>x===document.activeElement && x.getAttribute('aria-expanded')==='false'"
        )
        observations["reflow"].append(width)
    toggle.press("Enter")
    page.locator('#main-nav a[href="/address-book"]').press("Enter")
    page.wait_for_function(
        'location.pathname==="/address-book" && document.activeElement.tagName==="H1"'
    )
    assert page.get_by_role("searchbox", name="搜索").is_visible()
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    assert (
        page.locator("#main-nav a[aria-current]").get_attribute("href")
        == "/address-book"
    )
    observations["nav_focus"] = page.locator("h1").inner_text()
    page.set_viewport_size(dict(width=1280, height=800))
    assert page.goto(url + "/crm?library=dealer").ok
    assert page.get_by_role("textbox", name="公司名称").is_visible()
    assert page.locator(".crm-company").count() == 10
    page.locator(".crm-company-summary").first.press("Enter")
    assert page.locator(".crm-company[open] .crm-contact").first.is_visible()
    page.locator(".crm-company[open] .crm-contact-summary").first.press("Enter")
    assert page.locator(".crm-contact[open] .crm-route-value").first.is_visible()
    observations["crm_nested_details"] = True
    if args.catalog:
        from time import monotonic

        assert page.goto(url + "/templates").ok
        assert page.locator("h1").inner_text() == "邮件模板"
        form = page.locator('form[action="/templates"]')
        form.locator('[name="name"]').fill("Browser Fixture " + engine)
        form.locator('[name="subject"]').fill("Hello {{ company }}")
        form.locator(".rich-editor").fill("Local synthetic text")
        started = monotonic()
        with page.expect_navigation() as request:
            form.get_by_role("button", name="保存模板").click()
        assert request.value.ok
        assert "new immutable ID" in page.locator(".notice").first.inner_text()
        assert (
            page.locator("summary").filter(has_text="Browser Fixture " + engine).count()
            == 1
        )
        observations["save_to_list_ms"] = round((monotonic() - started) * 1000, 3)
        assert page.goto(url + "/settings").ok
        assert page.locator('input[name="smtp_password"]').first.input_value() == ""
        assert page.goto(url + "/planner").ok
        assert (
            page.locator("summary").filter(has_text="Browser Fixture " + engine).count()
            == 1
        )
        assert not page.request.get(url + "/health").json()["core"]
        observations["write_and_views_without_dispatch"] = True
        with page.expect_response(url + "/api/planner/run") as response:
            page.get_by_role("button", name="运行计划").click()
        assert response.value.ok and response.value.json()["read_only"]
        if args.deferred_plan:
            assert not page.request.get(url + "/health").json()["core"]
            observations["plan_without_dispatch"] = True
            assert page.request.get(url + "/queue/handoff/status").ok
        assert page.request.get(url + "/health").json()["core"]
        observations["plan_clicked"] = True
    observations["page_errors"] = len(errors)
    assert not errors
    browser.close()
    return observations


def run(args):
    with TemporaryDirectory() as home, sync_playwright() as pw:
        root = Path(__file__).resolve().parents[1]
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
        subprocess.run([args.python, "-c", SEED + MAIL], env=env, cwd=home, check=True)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        proc = subprocess.Popen(
            [args.python, "-c", LAUNCH, str(port)],
            env=env,
            cwd=home,
            stdout=subprocess.PIPE,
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
            for engine in args.engines:
                print(
                    json.dumps(
                        check(pw, args, f"http://127.0.0.1:{port}", engine),
                        ensure_ascii=False,
                    ),
                    flush=True,
                )
        finally:
            proc.terminate()
            assert b"blocked connect" not in proc.communicate(timeout=12)[0]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--python", required=True)
    parser.add_argument("--deferred-plan", action="store_true")
    parser.add_argument("--catalog", action="store_true")
    parser.add_argument("--browser", default="/usr/bin/chromium")
    parser.add_argument("--engines", nargs="+", default=["chromium", "webkit"])
    args = parser.parse_args()
    if args.catalog:
        for engine in args.engines:
            run(argparse.Namespace(**{**vars(args), "engines": [engine]}))
    else:
        run(args)
