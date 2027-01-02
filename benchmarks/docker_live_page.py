"""Browser smoke with real GETs on container loopback. No published or host port."""

import asyncio
import base64
import inspect
import json
import sys
from pathlib import Path
from time import monotonic_ns
from urllib.parse import urlsplit

from docker_live import IMAGES, OPTIONS
from live_cost import tree as chromium_tree
from live_receive import OBSERVE
from live_webkit_tree import tree as webkit_tree
from playwright.async_api import async_playwright
from receive50 import APP, CHECK, FakeServer, ms

# The browser is outside --network none. Forward its same-origin GETs only over
# docker stdio, including concurrent change notifications. Do not synthesize DOM,
# revisions, Workbench headers, or app responses. No host browser profile.
PRELUDE = """
import base64, hashlib, json, os, re, socket, socketserver, subprocess, sys, time, zlib
from threading import Thread, Event, Lock
from http.client import HTTPConnection
from pathlib import Path
commands = []
"""
SERVER = """
seed=zlib.decompress(base64.b64decode(sys.stdin.readline()))
Path('workbench.db').write_bytes(seed)
FakeServer.total=0
fixture=socketserver.ThreadingTCPServer(('127.0.0.1',0),FakeServer)
fixture.daemon_threads=True
Thread(target=fixture.serve_forever,args=(.02,),daemon=True).start()
env=dict(PATH=os.environ['PATH'], HOME='/profile', WORKBENCH_DATA_DIR='/profile',
         PYTHONPATH='/opt/workbench', DRY_RUN_EMAIL='true', WORKBENCH_IDLE_ACCOUNT='sample',
         WORKBENCH_INBOXES=json.dumps({'sample':{'host':'fixture.invalid','username':'fixture'}}))
proc=subprocess.Popen([sys.executable,'-B','-P','-c',APP,'8765',str(fixture.server_address[1])],
                      env=env,stdout=sys.stderr)
lock=Lock()
def emit(msg):
    with lock:
        print(json.dumps(msg),flush=True)
def get(key,path,headers):
    conn=HTTPConnection('127.0.0.1',8765,timeout=15)
    try:
        conn.request('GET',path,headers=headers)
        r=conn.getresponse()
        h={k:v for k,v in r.getheaders() if k.lower() not in
           ('transfer-encoding','connection','content-length')}
        emit([key,r.status,h,base64.b64encode(r.read()).decode()])
    except OSError as exc:
        emit([key,0,{},str(exc)])
    finally:
        conn.close()
try:
    assert FakeServer.listening.wait(15)
    for i in range(300):
        try:
            conn=HTTPConnection('127.0.0.1',8765,timeout=4)
            conn.request('GET','/health')
            health=json.loads(conn.getresponse().read())
            assert health['status']=='ok' and not health['core']
            break
        except OSError:
            time.sleep(.02)
        finally:
            conn.close()
    else: raise TimeoutError('health')
    assert FakeServer.sessions==1 and not commands
    emit([hashlib.sha256(seed).hexdigest(),health])
    for line in sys.stdin:
        key,path,headers=json.loads(line)
        if path=='push':
            FakeServer.listening.clear()
            FakeServer.total=50
            FakeServer.push.set()
        elif path=='status':
            emit([key,FakeServer.listening.wait(10),FakeServer.sessions,commands])
        else:
            assert path.startswith('/') and not path.startswith('//')
            Thread(target=get,args=(key,path,headers),daemon=True).start()
finally:
    proc.terminate()
    proc.wait(timeout=24)
    fixture.shutdown()
    fixture.server_close()
"""
WORKER = PRELUDE + inspect.getsource(FakeServer) + "\nAPP=" + repr(APP) + "\n" + SERVER
URL = "http://127.0.0.1:8765"


async def one(pw, engine, rc, packet, *, crm_only=False):
    proc = await asyncio.create_subprocess_exec(
        *OPTIONS,
        IMAGES[rc],
        "python",
        "-B",
        "-c",
        WORKER,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        limit=2**23,
    )
    browser = reader = None
    requests, errors, waiting = [], [], {}
    closing = False

    async def responses():
        while line := await proc.stdout.readline():
            key, *data = json.loads(line)
            future = waiting.pop(key)
            if not future.done():
                future.set_result(data)

    def enqueue(key, path, headers):
        proc.stdin.write((json.dumps([key, path, headers]) + "\n").encode())
        if path != "push":
            waiting[key] = asyncio.get_running_loop().create_future()
            return waiting[key]

    async def relay(route):
        request = route.request
        url = urlsplit(request.url)
        if request.method != "GET" or url.scheme + "://" + url.netloc != URL:
            errors.append("unexpected request")
            await route.abort()
            return
        path = url.path + (("?" + url.query) if url.query else "")
        key = len(requests)
        record = {"path": url.path, "navigation": request.is_navigation_request()}
        requests.append(record)
        headers = {
            k: v
            for k, v in (await request.all_headers()).items()
            if k.lower() not in ("connection", "accept-encoding", "content-length")
        }
        status, h, body = await asyncio.wait_for(enqueue(key, path, headers), 20)
        if not closing:
            record["status"] = status
            if status != 200:
                errors.append([url.path, status])
            await route.fulfill(status=status, headers=h, body=base64.b64decode(body))

    try:
        proc.stdin.write(packet)
        await proc.stdin.drain()
        fixture, health = json.loads(await asyncio.wait_for(proc.stdout.readline(), 90))
        reader = asyncio.create_task(responses())
        options = (
            {}
            if engine == "webkit"
            else {
                "executable_path": "/usr/bin/chromium",
                "args": ["--disable-background-networking"],
            }
        )
        browser = await getattr(pw, engine).launch(**options)
        page = await browser.new_page(viewport={"width": 1280, "height": 800})
        page.set_default_timeout(10000)
        await page.route("**/*", relay)
        page.on("pageerror", lambda e: errors.append(str(e)))
        result = {
            "rc": rc,
            "image": IMAGES[rc],
            "engine": engine,
            "version": browser.version,
            "fixture": fixture,
            "health": health,
            "requests": requests,
            "errors": errors,
        }
        # Reuse trace_cold's CRM detail and second-frame criterion. First browser
        # page of an already healthy process, with IDLE listening on empty INBOX.
        start = monotonic_ns()
        assert (await page.goto(URL + "/crm?library=dealer")).ok
        first = page.locator(".crm-company summary").first
        assert (
            await first.is_visible()
            and await page.locator(".crm-company").count() == 10
        )
        await first.evaluate("x=>x.click()")
        assert await page.locator(".crm-company[open] .crm-contact").first.is_visible()
        await page.evaluate(
            "()=>new Promise(ok=>requestAnimationFrame(()=>requestAnimationFrame(()=>ok(true))))"
        )
        result["crm_checked_ms"] = ms(start)
        result["crm_tree"] = (
            webkit_tree() if engine == "webkit" else chromium_tree(None)
        )
        if rc == "c" and not crm_only:
            assert (await page.goto(URL + "/inbox")).ok
            assert await page.locator(".mail-list .mail-row").count() == 0
            nav = []
            page.on("framenavigated", lambda f: nav.append(f.url))
            cutoff = len(requests)
            start = monotonic_ns()
            enqueue("push", "push", {})
            state = await page.evaluate(OBSERVE)
            elapsed = ms(start)
            final = await page.evaluate(CHECK)
            rearmed, sessions, commands = await asyncio.wait_for(
                enqueue("status", "status", {}), 15
            )
            assert not nav and page.url == URL + "/inbox"
            assert rearmed and sessions == 1 and commands.count("headers") == 1
            assert state["confirmed"] and final["valid"]
            assert sum(r["path"] == "/inbox" for r in requests[cutoff:]) == 1
            result["passive"] = {
                "state": state,
                "final": final,
                "elapsed_ms": elapsed,
                "navigations": len(nav),
                "sessions": sessions,
                "fetches": commands,
                "rearmed": rearmed,
            }
        assert not errors, errors
        return result
    finally:
        closing = True
        if browser:
            await browser.close()
        proc.stdin.close()
        assert await asyncio.wait_for(proc.wait(), 45) == 0
        if reader:
            await reader


async def main(packet):
    async with async_playwright() as pw:
        for engine, order in [("chromium", "bc"), ("webkit", "cb")]:
            for rc in order:
                print(json.dumps(await one(pw, engine, rc, packet)), flush=True)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions")
    asyncio.run(main(Path(sys.argv[1]).read_bytes()))
