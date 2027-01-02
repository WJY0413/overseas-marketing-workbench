"""Linux process groups and live/terminal view behavior. Never measure the user's Mac."""
from collections import Counter
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright
import psutil

from live_fixture import engine
from native_mail import BOOT, server
from native_setup import BOOT as OFFLINE
from resident import Child

# Separately test a server that lacks the IDLE capability. All other setup,
# including the hold before the greeting, is the same loopback fixture.
UNSUPPORTED = BOOT.replace("yield client,client.select_folder",
                           "client.has_capability = lambda name: False\n        yield client,client.select_folder")


def sample(child, baseline):
    def read(process):
        memory = process.memory_full_info()
        cpu = process.cpu_times()
        return dict(name=process.name(), rss=memory.rss, pss=memory.pss,
                    cpu_ms=round(1000 * (cpu.user + cpu.system), 2))

    children = set(psutil.Process().children(recursive=True))
    # Python test harness and the Node driver existed before launching this engine.
    assert child in children and not child.children()
    tree = []
    for proc in children - baseline - {child}:
        try:
            if proc.status() != psutil.STATUS_ZOMBIE:
                tree.append(read(proc))
        except psutil.NoSuchProcess:
            pass
    assert tree
    return dict(service=read(child), engine=tree,
                sums={k:sum(x[k] for x in tree) for k in ("rss", "pss", "cpu_ms")})


def probe(pw, payload, name, mode):
    baseline = set(psutil.Process().children(recursive=True))
    browser = engine(pw, name)
    with TemporaryDirectory(dir="/tmp") as tmp, server() as (fixture, port):
        home = Path(tmp) / "profile"
        home.mkdir(mode=0o700)
        (home / ".native-profile").write_text("Workbench Native 6.1.0\n")
        cfg = 'WORKBENCH_INBOXES=\'{"sample":{"host":"fixture.invalid","username":"fixture"}}\'\n'
        args = [payload.program, payload.resources / "packages", home]
        if mode == "manual":
            override = ["-c", OFFLINE, *args]
        else:
            cfg += "WORKBENCH_IDLE_ACCOUNT=sample\n"
            override = ["-c", BOOT if mode == "idle" else UNSUPPORTED, *args, str(port)]
        (home / ".env").write_text(cfg)
        page = browser.new_page(viewport={"width":1180, "height":760})
        page.set_default_timeout(10000)
        blocked, errors, history = [], [], []
        page.on("pageerror", lambda err: errors.append(type(err).__name__))
        row = dict(engine=name, browser=browser.version, mode=mode)
        with payload.session(home, override) as h:
            origin = "http://127.0.0.1:" + str(h["port"])

            def local(route):
                request = route.request
                location = urlsplit(request.url)
                if location.scheme + "://" + location.netloc != origin:
                    blocked.append(location.scheme)
                    return route.abort()
                history.append(location.path)
                if len(history) == 1:
                    return route.continue_(headers={**request.headers, "x-workbench-launch": h["grant"]})
                route.continue_()

            page.route("**/*", local)
            assert page.goto(origin + "/inbox").status == 200
            page.get_by_text("关闭窗口或按 ⌘Q", exact=False).wait_for()
            if mode == "manual":
                page.get_by_text("当前账户仅手动收件", exact=False).wait_for()
            else:
                page.locator("#mail-watch", has_text="正在连接").wait_for()
                page.wait_for_function("document.querySelector('.mail-list').dataset.revision.length === 24")
                fixture.release.set()
                if mode == "idle":
                    page.locator("#mail-watch", has_text="后台收件已连接").wait_for()
                    page.locator("#m50").wait_for()
                    assert page.locator(".mail-row").count() == 50
                else:
                    page.locator("#mail-watch", has_text="不支持 IDLE").wait_for()
                    page.locator(".mail-list[data-terminal]").wait_for()
            page.wait_for_timeout(500)
            seen = len(history)
            row["before"] = sample(payload.service, baseline)
            start = monotonic()
            page.wait_for_timeout(4000)
            row["duration_ms"] = round(1000 * (monotonic() - start), 3)
            row["after"] = sample(payload.service, baseline)
            row["visible_requests"] = Counter(history)
            row["during_wait"] = Counter(history[seen:])
            if mode != "idle":
                assert "/inbox/changes" not in row["during_wait"]
            if mode == "manual":
                assert "/inbox/changes" not in history
            else:
                # Simulate only the Page Visibility event, never claim an AppKit hide.
                page.evaluate("""() => {
                  Object.defineProperty(document,'hidden',{value:true,configurable:true});
                  document.dispatchEvent(new Event('visibilitychange'));
                }""")
                seen = len(history)
                page.wait_for_timeout(8500)
                row["hidden_simulated"] = Counter(history[seen:])
                assert "/inbox/changes" not in history[seen:]
                page.evaluate("""() => {
                  delete document.hidden;
                  document.dispatchEvent(new Event('visibilitychange'));
                }""")
                page.wait_for_timeout(500)
                assert ("/inbox/changes" in history[seen:]) == (mode == "idle")
            assert not errors and not blocked
            assert fixture.sessions == (0 if mode == "manual" else 1)
            row.update(sessions=fixture.sessions, errors=errors, blocked=blocked)
            page.close()
        assert not payload.service.is_running() and not (home / "agent.sock").exists()
        row["exited"] = True
        browser.close()
        return row


if __name__ == "__main__":
    if not __debug__ or not sys.platform.startswith("linux"):
        raise SystemExit("Linux only, assertions required")
    with sync_playwright() as pw:
        for engine_name in ("chromium", "webkit"):
            for state in ("manual", "idle", "unsupported"):
                print(json.dumps(probe(pw, Child(Path(sys.argv[1])), engine_name, state)), flush=True)
