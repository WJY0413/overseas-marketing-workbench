"""Compare the same synthetic list under a sustained, measured local CPU load."""

import argparse
import json
import os
import platform
import socket
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep

import psutil
from playwright.sync_api import sync_playwright
from large_inbox import SEED
from measure import LAUNCH, get, p

LOAD = """
import zlib, time
block = bytes(range(256))*4096
end = time.monotonic()+480
print("ready",flush=True)
while time.monotonic()<end:
    zlib.compress(block,1)
"""


def cpu(proc):
    times = proc.cpu_times()
    return times.user + times.system


def mem(proc):
    data = proc.memory_full_info()
    return [data.rss, data.pss]


def chromium_tree():
    rows = []
    for child in psutil.Process().children(recursive=True):
        try:
            if (
                "chrom" in child.name().lower()
                and child.status() != psutil.STATUS_ZOMBIE
            ):
                rows.append(mem(child))
        except psutil.NoSuchProcess:
            continue
    assert rows
    return [sum(v[0] for v in rows), sum(v[1] for v in rows), len(rows)]


def trial(app, env, browser, worker):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    page = browser.new_page()
    base = f"http://127.0.0.1:{port}"
    before = cpu(worker)
    start = monotonic()
    proc = subprocess.Popen(
        [app, "-c", LAUNCH, str(port)], env=env, cwd=env["HOME"], stdout=subprocess.PIPE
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
        ready = monotonic()
        res = page.goto(base + "/inbox")
        assert res.ok and page.locator(".mail-list .mail-row").count() == 50
        assert page.get_by_role("button", name="刷新 · sample").is_enabled()
        stop = monotonic()
        used = cpu(worker) - before
        assert used > 0
        service = psutil.Process(proc.pid)
        timing = page.evaluate("""()=>{
            const n=performance.getEntriesByType("navigation")[0];
            if(!document.querySelector("#m10000")?.offsetHeight || !document.querySelector("button[value=sync]")?.offsetHeight)throw Error("not visible");
            return [n.responseStart-n.requestStart,n.responseEnd,n.domContentLoadedEventEnd,n.loadEventEnd];
        }""")
        return {
            "ready": round(1000 * (ready - start), 3),
            "checked": round(1000 * (stop - start), 3),
            "worker_cpu_ms": round(1000 * used, 3),
            "service_cpu_ms": round(cpu(service) * 1000, 3),
            "navigation": [round(x, 3) for x in timing],
            "service": mem(service),
            "browser": chromium_tree(),
        }
    finally:
        proc.terminate()
        assert b"blocked connect" not in proc.communicate(timeout=15)[0]
        page.close()


def compare(args):
    roots = [str(Path(x).resolve()) for x in [args.before, args.after]]
    names = ["before", "after"]
    orders = [(0, 1), (1, 0)]
    if args.third:
        roots.append(str(Path(args.third).resolve()))
        names = ["rc1", "rc2", "rc3"]
        orders = [(0, 1, 2), (2, 1, 0), (1, 2, 0), (0, 2, 1), (2, 0, 1), (1, 0, 2)]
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
        load = subprocess.Popen(
            [sys.executable, "-I", "-c", LOAD],
            cwd=home,
            env=env,
            stdout=subprocess.PIPE,
        )
        try:
            assert load.stdout.readline().strip() == b"ready"
            worker = psutil.Process(load.pid)
            for i in range(args.pairs):
                row = {}
                for j in orders[i % len(orders)]:
                    env["PYTHONPATH"] = roots[j]
                    row[names[j]] = trial(args.python, env, browser, worker)
                pairs.append(row)
                print(
                    i + 1,
                    *(round(row[x]["checked"]) for x in names),
                    file=sys.stderr,
                    flush=True,
                )
            result = {
                "machine": platform.platform(),
                "cpu_max": Path("/sys/fs/cgroup/cpu.max").read_text().strip(),
                "chromium": browser.version,
                "pairs": pairs,
            }
        finally:
            load.terminate()
            load.wait(10)
            browser.close()
    for version in names:
        result[version] = {
            key: p([r[version][key] for r in pairs])
            for key in ("ready", "checked", "worker_cpu_ms", "service_cpu_ms")
        }
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("before")
    ap.add_argument("after")
    ap.add_argument("--python", required=True)
    ap.add_argument(
        "--third", help="Optional third checkout for alternating RC1/2/3 trials"
    )
    ap.add_argument("--browser", default="/usr/bin/chromium")
    ap.add_argument("--pairs", type=int, default=20)
    compare(ap.parse_args())
