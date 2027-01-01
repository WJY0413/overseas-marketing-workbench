"""Serial AB/BA pairs. Both versions read the same seeded profile, never a real inbox."""

import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from playwright.sync_api import sync_playwright
from large_inbox import SEED
from measure import LAUNCH, get, p


def trial(app, env, browser):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    page = browser.new_page()
    url = f"http://127.0.0.1:{port}"
    start = monotonic()
    proc = subprocess.Popen(
        [app, "-c", LAUNCH, str(port)], env=env, cwd=env["HOME"], stdout=subprocess.PIPE
    )
    try:
        for _ in range(500):
            try:
                get(port, "/health")
                break
            except OSError:
                if proc.poll() is not None:
                    raise
                sleep(0.01)
        ready = monotonic()
        response = page.goto(url + "/inbox")
        assert response.ok and page.locator(".mail-list .mail-row").count() == 50
        assert page.get_by_role("button", name="刷新 · sample").is_enabled()
        stop = monotonic()
        result = page.evaluate("""() => {
            const n=performance.getEntriesByType("navigation")[0]
            if(!document.getElementById("m10000")?.offsetHeight ||
               !document.querySelector('button[value="sync"]').offsetHeight) throw Error("hidden controls")
            return {response:n.responseEnd, load:n.loadEventEnd,
              dom:n.domContentLoadedEventEnd, ttfb:n.responseStart-n.requestStart}
        }""")
        return dict(
            ready=round(1000 * (ready - start), 3),
            checked=round(1000 * (stop - start), 3),
            browser={k: round(v, 3) for k, v in result.items()},
        )
    finally:
        proc.terminate()
        assert b"blocked connect" not in proc.communicate(timeout=12)[0]
        page.close()


def compare(args):
    roots = [str(Path(x).resolve()) for x in (args.before, args.after)]
    pairs = []
    with TemporaryDirectory() as home, sync_playwright() as pw:
        env = dict(
            PATH=os.environ["PATH"],
            HOME=home,
            PYTHONPATH=roots[0],
            WORKBENCH_DATA_DIR=home,
            DRY_RUN_EMAIL="true",
            WORKBENCH_INBOXES=json.dumps(
                {"sample": {"host": "invalid", "username": "fixture"}}
            ),
        )
        subprocess.run([args.python, "-c", SEED], env=env, cwd=home, check=True)
        browser = pw.chromium.launch(
            executable_path=args.browser, args=["--disable-background-networking"]
        )
        for i in range(args.pairs):
            row = {}
            for j in (i % 2, 1 - i % 2):
                env["PYTHONPATH"] = roots[j]
                row[["before", "after"][j]] = trial(args.python, env, browser)
            pairs.append(row)
        report = dict(chromium=browser.version, pairs=pairs)
        browser.close()
    for which in ["before", "after"]:
        report[which] = {
            key: p([row[which][key] for row in pairs]) for key in ["ready", "checked"]
        }
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("before")
    parser.add_argument("after")
    parser.add_argument("--python", required=True)
    parser.add_argument("--browser", default="/usr/bin/chromium")
    parser.add_argument("--pairs", type=int, default=20)
    compare(parser.parse_args())
