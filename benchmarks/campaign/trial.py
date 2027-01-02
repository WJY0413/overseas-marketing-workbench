import http.client
import json
import socket
import socketserver
import sqlite3
import subprocess
import sys
import threading
import time
from collections import Counter
from contextlib import closing
from pathlib import Path
from urllib.parse import unquote_plus, urlencode, urlsplit

import fixture as f
import psutil

sys.path.insert(0, str(f.BENCHMARKS))

import mail_flow
from measure import measure
from contextlib import nullcontext

headless = "--headless-core" in sys.argv
residency = "--residency" in sys.argv
if residency:
    assert headless and "--cost" in sys.argv and "--exit-probe" not in sys.argv
if not headless:
    from live_fixture import engine
    from playwright.sync_api import sync_playwright

# Same synthetic IMAP protocol as the existing project test. One simulated reply subject in the fictitious mailbox.
class Inbox(mail_flow.FakeServer):
    total = 0
    push = threading.Event()
    listening = threading.Event()

    def header(self, i):
        if i == 50:
            return f"From: Alex <{f.email(1)}>\r\nSubject: Re: A site trial for Fieldcraft 0001\r\n"
        return super().header(i)


home = Path.cwd()
assert home.parent == f.DIR and home.name.startswith("run")
assert not (home / "data").exists()
(home / "wire").mkdir(mode=0o700)
(home / "data").mkdir(mode=0o700)
dbfile = home / "data/workbench.db"
with (
    closing(sqlite3.connect((f.DIR / "seed/data/workbench.db").as_uri() + "?mode=ro", uri=True)) as orig,
    closing(sqlite3.connect(dbfile)) as output,
):
    orig.backup(output)


def rows(sql, args=()):
    with closing(sqlite3.connect(dbfile.as_uri() + "?mode=ro", uri=True, timeout=10)) as d:
        return list(d.execute(sql, args))


def scalar(sql):
    return rows(sql)[0][0]


def now():
    return time.monotonic()


def elapsed(t):
    return round((now() - t) * 1000, 2)


def emit(event, **kw):
    log = dict(event=event, wall=now(), **kw)
    with (home / "events.jsonl").open("a") as out:
        print(json.dumps(log, ensure_ascii=False), file=out)
    print(event, str(kw)[:440], flush=True)


def request(path, form=None):
    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=180)) as h:
        headers = {"Origin": origin, "Content-Type": "application/x-www-form-urlencoded"}
        h.request(
            "POST" if form else "GET",
            path,
            body=urlencode(form, doseq=True) if form else None,
            headers=headers,
        )
        r = h.getresponse()
        raw = r.read()
        if r.status == 303:
            return unquote_plus(r.headers.get("Location", ""))
        assert r.status == 200, (r.status, raw[:150])
        return json.loads(raw)


def snap(label):
    data = measure(proc)
    darwin = sys.platform == "darwin"
    b = []
    for p in set(psutil.Process().children(recursive=True)) - baseline - {proc}:
        try:
            if p.status() != psutil.STATUS_ZOMBIE:
                m = p.memory_info() if darwin else p.memory_full_info()
                b.append([p.name(), m.rss, getattr(m, "pss", None)])
        except psutil.Error:
            pass
    emit(
        "resource",
        stage=label,
        service=data,
        engine=b,
        mib=[
            round(x / 1048576, 2) if x is not None else None
            for x in [data["rss"], data["pss"], sum(p[1] for p in b),
                      None if darwin else sum(p[2] for p in b)]
        ],
        sqlite_bytes=sum(x.stat().st_size for x in (home / "data").glob("workbench.db*") if x.is_file()),
    )


def timed_read():
    t = now()
    request("/queue/handoff/status")
    return elapsed(t)


def observe(stop, samples):
    while not stop.wait(0.5):
        try:
            samples.append((now(), timed_read()))
        except Exception as exc:
            samples.append((now(), type(exc).__name__))


def run(browser):
    if browser:
        page = browser.new_page(viewport=dict(width=1280, height=860))
        page.set_default_timeout(30000)
        errors = []
        refused = []
        page.on("pageerror", lambda e: errors.append(str(e)[:200]))

        def local(route):
            if not route.request.url.startswith(origin + "/"):
                refused.append(urlsplit(route.request.url).scheme)
                return route.abort()
            route.continue_()

        page.route("**/*", local)
    start = now()
    for _ in range(500):
        if child.poll() is not None:
            raise RuntimeError(child.returncode)
        try:
            assert request("/health")["core"]
            break
        except OSError:
            time.sleep(0.04)
    emit("ready", ms=elapsed(start), webkit=browser.version if browser else None)
    assert scalar("select value from app_settings where key='queue_paused'") == "true"
    if browser:
        start = now()
        assert page.goto(origin + "/inbox").status == 200
        page.locator(".mail-list").wait_for()
        assert Inbox.listening.wait(10)
        emit("inbox", ms=elapsed(start))
    else:
        assert Inbox.listening.wait(10)
        emit("headless_core")
    host = None
    if sys.platform == "darwin" and "--cost" in sys.argv:
        from host_cost import HostProbe
        host = HostProbe(proc)
    if residency:
        snap("pre_idle")
        time.sleep(5)
    snap("inbox")
    if browser:
        start = now()
        assert page.goto(origin + "/planner").status == 200
        page.select_option("#planner-library", "dealer")
        emit("planner_open", ms=elapsed(start))
        t = now()
        with page.expect_response("**/api/planner/run") as reply:
            page.click("#run-planner")
        plan = reply.value.json()
    else:
        t = now()
        plan = request("/api/planner/run", dict(customer_library="dealer", limit=5000))
    emit(
        "planner",
        summary=plan.get("summary"),
        reasons=Counter(x["reason"] for x in plan.get("excluded", [])),
        ms=elapsed(t),
    )
    if browser:
        page.locator("#planner-preview tbody tr").first.wait_for()
        emit("planner_visible", visible=page.locator("#planner-preview tbody tr").count(), ms=elapsed(t))
        page.screenshot(path=str(home / "planner.png"))
    approved = plan["planned"]
    assert len(approved) == 1000 and {x["contact_id"] for x in approved} == set(range(1, 1001))
    assert all(x["template_id"] == 1 and x["recipient_email"] == f.email(x["contact_id"]) for x in approved)
    ids = [x["contact_id"] for x in approved]
    assert scalar("select count(*) from email_drafts") == 14363
    t = now()
    result = request("/draft-prep/add-from-crm", dict(contact_ids=ids, crm_library="dealer"))
    emit("prep", ms=elapsed(t), result=result[:190])
    assert scalar("select count(*) from draft_prep_items") == 1000
    if "--cost" in sys.argv:
        samples = []
        stop = threading.Event()
        sampler = threading.Thread(target=observe, args=(stop, samples), daemon=True)
        snap("prepared")
        sampler.start()
    begin = now()
    for k in range(0, 1000, 50):
        t = now()
        resp = request("/drafts/generate-batch", dict(template_id=1, contact_ids=ids[k : k + 50]))
        emit("generated", batch=k // 50 + 1, ms=elapsed(t), result=resp.get("stats"))
        assert resp["stats"]["auto_approved"] == 50, rows(
            "select status,substr(error_message,1,140) from email_drafts where draft_id>14363 and status!='approved' limit 2"
        )
    emit("generation", ms=elapsed(begin))
    snap("generated")
    emit(
        "blobs",
        storage=rows("select count(*),sum(length(payload)) from draft_images"),
        html=scalar("select sum(length(body_html)) from email_drafts where draft_id>14363"),
    )
    drafts = dict(
        rows("select contact_id,draft_id from email_drafts where draft_id>14363 and status='approved'")
    )
    assert len(drafts) == 1000
    draft_ids = [drafts[i] for i in ids]
    t = now()
    start = request("/send/start", dict(send_mode="rotate", sender_ids=[1, 2, 3, 4], draft_ids=draft_ids))
    emit("handoff", ms=elapsed(t), response=start[:280])
    assert scalar("select count(*) from queue_handoff_runs") == 1
    last = -1
    while elapsed(t) < 420000:
        status, count, skips = rows("select status,queued_count,excluded_count from queue_handoff_runs")[0]
        if count != last:
            emit("intake", ms=elapsed(t), count=count, skips=skips, status=status)
            last = count
        if status not in ["pending", "running"]:
            break
        time.sleep(0.2)
    emit("queued", ms=elapsed(t), from_generation_ms=elapsed(begin), status=status, count=count, skips=skips)
    assert count == 1000 and not skips, rows(
        "select status,substr(error_message,1,120) from email_drafts where draft_id>14363 and status!='queued' limit 2"
    )
    roster = rows(
        """select d.draft_id,d.contact_id,c.primary_email,d.sender_account_id,d.scheduled_at,d.status,d.cc_emails from email_drafts d join contacts c using(contact_id) where d.draft_id>14363 order by d.scheduled_at,d.draft_id"""
    )
    assert len(roster) == 1000 and not (home / "sink.jsonl").exists()
    for j, (did, cid, addr, sid, stamp, status, cc) in enumerate(roster):
        assert (did, cid, addr, sid, status) == (
            draft_ids[j],
            ids[j],
            f.email(ids[j]),
            j % 4 + 1,
            "queued",
        ) and not cc
    (home / "roster.json").write_text(json.dumps(roster))
    emit("verified", first=roster[0][4], last=roster[-1][4], by_sender=Counter(x[3] for x in roster))
    snap("queued")
    t = now()
    (home / "roster_verified").touch(exist_ok=False)
    last = -1
    while elapsed(t) < 600000:
        if child.poll() is not None:
            raise RuntimeError(child.returncode)
        n = scalar("select count(*) from activity_records where activity_id>13689")
        if n // 100 != last:
            last = n // 100
            emit("progress", count=n, ms=elapsed(t))
            if last in [1, 5, 9]:
                snap("sent" + str(n))
        if n == 1000:
            break
        if not scalar(
            "select count(*) from email_drafts where draft_id>14363 and status in ('queued','sending')"
        ):
            break
        time.sleep(0.2)
    emit(
        "finished",
        ms=elapsed(t),
        from_generation_ms=elapsed(begin),
        states=rows("select status,count(*) from email_drafts where draft_id>14363 group by status"),
        events=rows("select event_type,count(*) from email_events where event_id>128682 group by event_type"),
    )
    snap("finished")
    if "--cost" in sys.argv:
        stop.set()
        sampler.join()
        emit("reads", samples=samples)
        if headless and "--exit-probe" in sys.argv:
            return  # trial finally stops only its own synthetic worker
        end = now()
        if headless:
            for seconds in ((3, 10, 30, 60, 300) if residency else (3, 10, 30, 60)):
                time.sleep(max(0, end + seconds - now()))
                snap(f"idle{seconds}")
        else:
            time.sleep(3)
        snap("settled")
        emit("after", samples=[timed_read() for _ in range(20)])
        snap("reused")
        if residency:
            assert Inbox.listening.wait(10)
            assert not scalar("SELECT count(*) FROM inbox_headers")
            t = now()
            Inbox.total = 50
            Inbox.push.set()
            while scalar("SELECT count(*) FROM inbox_headers") != 50:
                assert elapsed(t) < 10000
                time.sleep(.01)
            emit("background_index", ms=elapsed(t), sessions=Inbox.sessions,
                 count=scalar("SELECT count(*) FROM inbox_headers"), commands=mail_flow.commands)
            assert Inbox.listening.wait(10)
            snap("received_idle")
        if host is not None:
            emit("host", summary=host.finish(), samples=host.samples)
        assert samples and all(isinstance(ms, float) for _, ms in samples)
    assert scalar("select count(*) from activity_records where activity_id>13689") == 1000
    if not browser:
        return
    revisit = now()
    assert page.goto(origin + "/inbox").status == 200
    page.locator(".mail-list").wait_for()
    emit("revisit", ms=elapsed(revisit))
    assert Inbox.listening.wait(10)
    page.wait_for_timeout(200)
    assert page.locator(".mail-row").count() == 0
    stamp = now()
    Inbox.total = 50
    Inbox.push.set()
    page.wait_for_function("document.querySelectorAll('.mail-row').length===50")
    page.get_by_text("Re: A site trial for Fieldcraft 0001", exact=False).first.wait_for()
    emit(
        "received",
        ms=elapsed(stamp),
        visible=page.locator(".mail-row").count(),
        commands=mail_flow.commands,
        sessions=Inbox.sessions,
    )
    page.screenshot(path=str(home / "inbox.png"))
    stamp = now()
    page.locator(".mail-list .mail-row").filter(has_text="Fieldcraft 0001").first.click()
    page.get_by_text("Hello world", exact=False).first.wait_for(timeout=5000)
    emit("open_body", ms=elapsed(stamp), commands=mail_flow.commands)
    emit(
        "mark_reply",
        result=request("/drafts/" + str(drafts[1]) + "/mark-replied", dict(ack=1)),
        state=rows("select status from companies where company_id='1'"),
    )
    emit("browser", blocked=refused, errors=errors)
    assert not errors and not refused
    page.close()


with (nullcontext() if headless else sync_playwright()) as pw, socketserver.ThreadingTCPServer(("127.0.0.1", 0), Inbox) as mock:
    mock.daemon_threads = True
    threading.Thread(target=mock.serve_forever, args=(0.03,), daemon=True).start()
    baseline = set(psutil.Process().children(recursive=True))
    browser = None if headless else engine(pw, "webkit")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    origin = f"http://127.0.0.1:{port}"
    env = dict(
        PATH="/usr/bin:/bin",
        HOME=str(home),
        DRY_RUN_EMAIL="true",
        BOUNCE_SCAN_ENABLED="false",
        WORKBENCH_DATA_DIR=str(home / "data"),
        PUBLIC_BASE_URL=origin,
        LANG="C.UTF-8",
    )
    record_machine = headless and "--cost" in sys.argv and sys.platform == "darwin"
    if record_machine:
        from host_cost import snapshot
        emit("machine", stage="before_service", sample=snapshot())
    with (home / "service.log").open("xb") as log:
        child = subprocess.Popen(
            [
                sys.executable,
                "-I",
                "-S",
                "-B",
                Path(__file__).resolve().with_name("serve.py"),
                str(port),
                str(mock.server_address[1]),
            ],
            cwd=home,
            env=env,
            stdout=log,
            stderr=log,
        )
        proc = psutil.Process(child.pid)
        try:
            run(browser)
        finally:
            if browser:
                browser.close()
            if child.poll() is None:
                child.terminate()
            child.wait(timeout=24)
            mock.shutdown()
            emit("exit", code=child.returncode)
            if record_machine:
                time.sleep(3)
                emit("machine", stage="after_exit_3s", sample=snapshot())
