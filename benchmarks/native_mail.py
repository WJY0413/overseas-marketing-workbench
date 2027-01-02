"""Headless Linux payload checks only. Never launch AppKit or open a real mailbox."""

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import platform
import socketserver
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic_ns
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright
from live_fixture import engine
from receive50 import FakeServer, Listening, commands, visible, ms

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.test_native610 import Payload

# Install a local connector in the disposable Python launcher only. Hold IMAP
# before the greeting to prove the window can open before the first IDLE.
BOOT = """
from contextlib import contextmanager
import sys
program, packages, profile, port = sys.argv[1:]
def audit(event, args):
    if event == 'socket.connect' and args[1] != ('127.0.0.1', int(port)):
        raise PermissionError('fixture only')
sys.addaudithook(audit)
sys.path[:0] = [program, packages]
from app.services import inbox
import native_host
@contextmanager
def connect(account):
    from imapclient import IMAPClient
    with IMAPClient('127.0.0.1', port=int(port), ssl=False, timeout=10) as client:
        client.login('fixture','fixture')
        yield client,client.select_folder('INBOX',readonly=True)
inbox.connect = connect
assert 'imapclient' not in sys.modules
native_host.run(native_host.Path(profile))
"""


@contextmanager
def server():
    class Fixture(FakeServer):
        total = 50
        sessions = 0
        push = Event()
        listening = Listening()
        release = Event()

        def handle(self):
            if not self.release.wait(12):
                return
            super().handle()

    commands.clear()
    with socketserver.ThreadingTCPServer(("127.0.0.1", 0), Fixture) as fixture:
        thread = Thread(target=fixture.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            yield Fixture, fixture.server_address[1]
        finally:
            Fixture.release.set()
            fixture.shutdown()
            thread.join()


def check(payload, browser, name, held):
    with TemporaryDirectory(dir="/tmp") as base, server() as (fixture, port):
        home = Path(base) / "profile"
        home.mkdir(mode=0o700)
        (home / ".native-profile").write_text("Workbench Native 6.1.0\n")
        (home / ".env").write_text(
            'WORKBENCH_INBOXES=\'{"sample":{"host":"fixture.invalid","username":"fixture"}}\'\n'
            'WORKBENCH_IDLE_ACCOUNT=sample\n')
        override = ["-c", BOOT, payload.program, payload.resources / "packages", home, str(port)]
        context = browser.new_context(viewport={"width": 1280, "height": 800})
        page = context.new_page()
        page.set_default_timeout(10000)
        errors, navigation, refused = [], [], []
        page.on("pageerror", lambda e: errors.append(type(e).__name__))
        if not held:
            fixture.release.set()
        start = monotonic_ns()
        with payload.session(home, override) as ready:
            handshake = ms(start)
            origin = "http://127.0.0.1:" + str(ready["port"])

            def local(route):
                req = route.request
                location = urlsplit(req.url)
                if location.scheme + "://" + location.netloc != origin:
                    refused.append(location.scheme)
                    return route.abort()
                if req.is_navigation_request():
                    navigation.append(location.path)
                    if len(navigation) == 1:
                        return route.continue_(headers={**req.headers,"x-workbench-launch":ready["grant"]})
                route.continue_()

            context.route("**/*", local)
            try:
                assert page.goto(origin+"/inbox", wait_until="load").status == 200
                loaded = ms(start)
                initial_rows = page.locator(".mail-list .mail-row").count()
                if held:
                    assert initial_rows == 0 and not fixture.listening.is_set() and not commands
                    page.locator("[name=q]").fill("unchanged")
                    page.locator("[name=q]").focus()
                release = ms(start)
                fixture.release.set()
                layout = visible(page)
                shown = ms(start)
                assert fixture.listening.wait(5)
                if payload.info["CFBundleVersion"] == "610.6":
                    page.locator("#mail-watch", has_text="后台收件已连接").wait_for()
                    assert "隐藏窗口仍可收件" in page.locator("#mail-watch").inner_text()
                assert navigation == ["/inbox"] and fixture.sessions == 1
                assert commands == ["headers","flags"]
                if held:
                    assert page.locator("[name=q]").input_value() == "unchanged"
                    assert page.evaluate("document.activeElement.name") == "q"
                cookie = next(x for x in context.cookies() if x["name"] == "wb_native")
                assert cookie["httpOnly"] and cookie["sameSite"] == "Strict"
                assert not page.evaluate("document.cookie")
                assert page.evaluate("fetch('/health').then(r => r.json()).then(r => r.core)") is False
                # Simulate a native menu GET and a user-initiated same-origin form submission.
                assert page.goto(origin+"/address-book").status == 200
                page.locator("summary").click()
                page.locator("input[name=name]").fill("Synthetic")
                page.locator("input[name=email]").fill("one@example.test")
                page.get_by_role("button", name="保存联系人").click()
                page.locator("td", has_text="one@example.test").wait_for()
                assert not errors and not refused
                row = dict(engine=name, version=browser.version, held=held, ready_ms=handshake,
                           load_ms=loaded, initial_rows=initial_rows, release_after_load_ms=release if held else None,
                           first_idle_ms=ms(start, fixture.listening.when), visible_ms=shown,
                           inbox_navigations=navigation.count("/inbox"), layout=layout,
                           sessions=fixture.sessions, fetches=list(commands), cookies="HttpOnly Strict",
                           saved_card=True, errors=errors, refused=refused)
            finally:
                context.close()
        assert not (home / "agent.sock").exists()
        return row


if __name__ == "__main__":
    if not __debug__ or not sys.platform.startswith("linux"):
        raise SystemExit("Requires the isolated Linux test driver and assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("payload", type=Path)
    payload = Payload(parser.parse_args().payload)
    print(json.dumps(dict(system=platform.platform(), python=platform.python_version(),
                          app=payload.info["CFBundleShortVersionString"])), flush=True)
    with sync_playwright() as pw:
        for name in ("chromium","webkit"):
            b = engine(pw, name)
            try:
                for held in (True, False):
                    print(json.dumps(check(payload, b, name, held)), flush=True)
            finally:
                b.close()
