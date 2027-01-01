"""Indexed 10k conversations. No real accounts or external service requests."""

import gzip
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from concurrent.futures import ThreadPoolExecutor

import psutil
from playwright.sync_api import sync_playwright

from measure import get, measure, diff, p, LAUNCH

ROOT = Path(__file__).resolve().parents[1]
SEED = """
from app.services import inbox,address_book
from app.mail_store import transaction
inbox.setup()
address_book.setup()
key=inbox.identity('sample')
with transaction() as db:
    db.executemany('INSERT INTO inbox_headers(account,generation,uid,thread,sender,subject,stamp,unread) VALUES (?,1,?,?,?,?,?,1)',
    ((key,i,str(i),f"Fixture {i} <fixture{i}@example.test>",f"Synthetic mail {i}","Fri, 1 Jan 2027 10:00:00 +0000") for i in range(1,10001)))
    db.execute("INSERT INTO inbox_state VALUES (?,1,10000)",(key,))
    db.executemany('INSERT INTO address_cards(name,email,category) VALUES (?,?,?)',((f"Contact {i}",f"c{i}@example.test","team") for i in range(10000)))
"""


def run():
    stats = {"mail_threads": 10000, "cards": 10000, "cold_to_list_ms": []}
    with TemporaryDirectory() as home, sync_playwright() as pw:
        env = dict(
            PATH=os.environ["PATH"],
            HOME=home,
            PYTHONPATH=str(ROOT),
            WORKBENCH_DATA_DIR=home,
            DRY_RUN_EMAIL="true",
            WORKBENCH_INBOXES=json.dumps(
                {"sample": {"host": "invalid", "username": "fixture"}}
            ),
        )
        subprocess.run([sys.argv[1], "-c", SEED], cwd=home, env=env, check=True)
        browser = pw.chromium.launch(
            executable_path=sys.argv[2], args=["--disable-background-networking"]
        )
        stats["chromium"] = browser.version
        for sample in range(20):
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            page = browser.new_page()
            url = f"http://127.0.0.1:{port}"
            requests = []
            page.on("request", lambda request: requests.append(request.url))
            start = monotonic()
            proc = subprocess.Popen(
                [sys.argv[1], "-c", LAUNCH, str(port)],
                cwd=home,
                env=env,
                stdout=subprocess.PIPE,
            )
            try:
                for _ in range(500):
                    try:
                        get(port, "/health")
                        break
                    except OSError:
                        sleep(0.01)
                response = page.goto(url + "/inbox")
                assert (
                    response.ok and page.locator(".mail-list .mail-row").count() == 50
                )
                assert page.get_by_role("button", name="刷新 · sample").is_enabled()
                stats["cold_to_list_ms"].append(round((monotonic() - start) * 1000, 3))
                if sample != 19:
                    continue
                stats["gzip_html_css_bytes"] = len(
                    gzip.compress(response.body())
                ) + len(gzip.compress((ROOT / "app/static/mail.css").read_bytes()))
                stats["image_bytes"] = (
                    (ROOT / "app/static/workbench.png").stat().st_size
                )
                assert all(x.startswith(url + "/") for x in requests)
                stats["initial_requests"] = len(requests)
                procinfo = psutil.Process(proc.pid)
                sleep(1.5)
                before = measure(procinfo)
                count = len(requests)
                page.wait_for_timeout(60000)
                stats["idle_60s_delta"] = diff(before, measure(procinfo))
                stats["idle_60s_requests"] = len(requests) - count
                assert count == len(requests)
                cdp = page.context.new_cdp_session(page)

                def heap():
                    cdp.send("HeapProfiler.collectGarbage")
                    return cdp.send("Runtime.getHeapUsage")["usedSize"]

                page.goto(url + "/address-book")
                page.goto(url + "/inbox")
                stats["heap_before"] = heap()
                # Click the production link. Measure from click to the frame following
                # the visible view swap, without an extra Playwright command per frame.
                times = page.evaluate("""async () => {
                    const samples=[];
                    for(let i=0; i<100; i++){
                        const target=i%2?"/inbox":"/address-book";
                        const link=document.querySelector('#main-nav a[href="'+target+'"]');
                        const start=performance.now();
                        await new Promise((resolve,reject)=>{
                            const timeout=setTimeout(()=>reject(Error("switch timeout")),5000);
                            document.addEventListener("mailview",()=>{
                                clearTimeout(timeout);
                                requestAnimationFrame(()=>requestAnimationFrame(resolve));
                            },{once:true});
                            link.click();
                        });
                        if (location.pathname!==target || !document.querySelector("h1").offsetHeight)
                            throw Error("Wrong view");
                        samples.push(Math.round((performance.now()-start)*10)/10);
                    }
                    return samples;
                }""")
                stats["heap_after"] = heap()
                stats["switch_p50_p95"] = p(times)
                stats["switch_samples_ms"] = times
                with ThreadPoolExecutor(max_workers=4) as pool:
                    timings = list(
                        pool.map(
                            lambda i: get(
                                port,
                                [
                                    "/inbox?q=no-hit",
                                    "/address-book?q=no-hit",
                                    "/inbox?before=100",
                                    "/address-book?p=300",
                                ][i % 4],
                            )[0],
                            range(200),
                        )
                    )
                stats["four_readers_200_http_p50_p95"] = p(timings)
                stats["after"] = measure(procinfo)
            finally:
                proc.terminate()
                assert b"blocked connect" not in proc.communicate(timeout=10)[0]
                page.close()
        stats["cold_p50_p95"] = p(stats["cold_to_list_ms"])
        browser.close()
    print(json.dumps(stats, indent=2))


if __name__ == "__main__":
    run()
