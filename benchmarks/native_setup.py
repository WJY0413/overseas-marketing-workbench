"""Drive the isolated native payload. Only the test driver may connect to loopback."""

import argparse
import json
from pathlib import Path
import platform
import sys
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright
from live_fixture import engine

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.test_native610 import Payload

# No calls to a real provider. A successful flow with even one attempted connect fails.
BOOT = """
import sys
program, packages, profile = sys.argv[1:]
sys.path[:0] = [program, packages]
import native_host
attempts = []
def audit(event, args):
    if event in ('socket.connect', 'socket.getaddrinfo', 'socket.gethostbyname'):
        attempts.append(event)
        raise PermissionError('no network')
sys.addaudithook(audit)
native_host.run(native_host.Path(profile))
assert not attempts
"""


def run(payload, browser, name, output):
    with TemporaryDirectory(dir="/tmp") as folder:
        profile = Path(folder) / "profile"
        override = ["-c", BOOT, payload.program, payload.resources / "packages", profile]
        errors, refused, views = [], [], []
        context = browser.new_context(viewport={"width": 1180, "height": 760}, color_scheme="light")
        page = context.new_page()
        page.set_default_timeout(9000)
        page.on("pageerror", lambda e: errors.append(type(e).__name__))

        def record(label):
            w, maximum = page.evaluate("[innerWidth,document.documentElement.scrollWidth]")
            assert w >= maximum, (label, w, maximum)
            assert not page.evaluate("localStorage.length + sessionStorage.length")
            views.append([label, w])
            if output:
                page.screenshot(path=output / f"{name}-{label}.png", full_page=True)

        with payload.session(profile, override) as h:
            assert h["welcome"]
            origin = "http://127.0.0.1:" + str(h["port"])
            pending = True

            def local(route):
                nonlocal pending
                req = route.request
                location = urlsplit(req.url)
                if location.scheme + "://" + location.netloc != origin:
                    refused.append(location.scheme)
                    return route.abort()
                if pending and req.is_navigation_request():
                    assert location.path == "/welcome"
                    pending = False
                    return route.continue_(headers={**req.headers, "x-workbench-launch": h["grant"]})
                route.continue_()

            context.route("**/*", local)
            assert page.goto(origin + "/welcome").status == 200
            record("home")
            first = page.locator(".list a").first
            first.focus()
            page.keyboard.press("Enter")
            page.locator(".receive").wait_for()
            record("receive")
            page.locator("#feishu").click()
            assert page.locator("[name=host]").input_value() == "imap.feishu.cn"
            page.locator("[name=password]").fill("discarded")
            page.locator("[name=host]").fill("imap.example.test")
            assert not page.locator("[name=password]").input_value()
            assert page.locator("#reset-note").inner_text()
            page.locator("[name=email]").fill("studio@example.test")
            page.locator("[name=password]").fill("synthetic-incoming")
            page.locator("#setup .primary").click()
            page.locator(".send .notice").wait_for()
            assert page.locator("[name=email]").input_value() == "studio@example.test"
            assert not page.locator("[name=password]").input_value()
            assert not page.evaluate("fetch('/health').then(r => r.json()).then(r => r.core)")
            record("send")
            page.locator("[name=name]").fill("Studio")
            page.locator("#feishu").click()
            assert page.locator("[name=host]").input_value() == "smtp.feishu.cn"
            page.locator("[name=host]").fill("smtp.example.test")
            page.locator("[name=daily]").fill("24")
            page.locator("[name=zone]").select_option("other")
            page.locator("[name=custom_zone]").fill("Europe/Rome")
            assert "Europe/Rome" in page.locator("output").inner_text()
            page.locator("[name=zone]").select_option("America/New_York")
            assert not page.locator("[name=custom_zone]").is_visible()
            page.locator("[name=mode]").select_option("fixed")
            page.locator("[name=fixed]").fill("7")
            page.locator(".remove").last.click()
            assert page.locator(".remove").is_disabled()
            page.locator("#add").click()
            page.locator("[name=start]").last.fill("11:30")
            page.locator("[name=end]").last.fill("15:00")
            page.locator("[name=password]").fill("synthetic-outgoing")
            page.locator("#setup .primary").click()
            page.locator(".error").wait_for()
            assert "相接" in page.locator(".error").inner_text()
            assert not page.locator("[name=password]").input_value()
            assert "synthetic-outgoing" not in page.content()
            assert not page.evaluate("fetch('/health').then(r => r.json()).then(r => r.core)")
            page.locator("[name=start]").last.fill("13:35")
            assert "固定 7 分钟" in page.locator("output").inner_text()
            page.set_viewport_size({"width": 360, "height": 740})
            page.emulate_media(color_scheme="dark")
            record("narrow")
            page.locator("#setup .primary").click()
            page.locator(".guide .notice").wait_for()
            record("guide")
            page.set_viewport_size({"width": 1180, "height": 760})
            page.locator("button[value=senders]").click()
            page.locator("td", has_text="studio@example.test").first.wait_for()
            table = page.locator("table").first.inner_text()
            for value in ("America/New_York", "13:35-15:00", "420 秒", "/24"):
                assert value in table, value
            page.get_by_role("link", name="使用引导").click()
            page.locator(".home").wait_for()
            page.get_by_role("button", name="先体验通讯录").click()
            page.wait_for_url(origin + "/address-book")
            assert not errors and not refused
            context.close()
        with payload.session(profile, override) as h:
            assert not h["welcome"]
        return dict(engine=name, version=browser.version, views=views, errors=errors, refused=refused,
                    before_valid_sender_core=False, daily=24, fixed_seconds=420, time_zone="America/New_York",
                    entered_contacts=True, resumed_inbox=True, attempted_outbound=0)


if __name__ == "__main__":
    if not __debug__ or not sys.platform.startswith("linux"):
        raise SystemExit("Requires the isolated Linux test driver and assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("payload", type=Path)
    parser.add_argument("--screens", type=Path)
    args = parser.parse_args()
    payload = Payload(args.payload)
    print(json.dumps(dict(platform=platform.platform(), python=platform.python_version(),
                          version=payload.info["CFBundleShortVersionString"])), flush=True)
    with sync_playwright() as pw:
        for name in ("chromium", "webkit"):
            browser = engine(pw, name)
            try:
                print(json.dumps(run(payload, browser, name, args.screens)), flush=True)
            finally:
                browser.close()
