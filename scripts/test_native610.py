"""Exercise the exact staged Python payload on POSIX. No desktop or real account."""

from contextlib import contextmanager
from http.client import HTTPConnection
import importlib.util
import json
import sqlite3
import os
from pathlib import Path
import plistlib
import selectors
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import urlencode


class Payload:
    def __init__(self, root):
        contents = root / "Contents"
        self.resources = contents / "Resources"
        self.program = self.resources / "program"
        self.info = plistlib.loads((contents / "Info.plist").read_bytes())
        self.python = self.info["WorkbenchInterpreter"]
        if self.python == "embedded":
            self.python = self.resources / "runtime/bin/python3.12"
        self.flags = [self.python, "-I", "-S", "-B"]
        self.host = self.program / "native_host.py"

    def launch(self, profile, override=None):
        # Deliberately include hostile inherited settings. The shell must ignore these.
        return subprocess.Popen(self.flags + (override or [self.host, "--serve", profile]),
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                cwd=self.program, env=dict(PATH="/usr/bin:/bin", HOME=str(profile),
                                DRY_RUN_EMAIL="false", WORKBENCH_AGENT_WRITE="true",
                                WORKBENCH_INBOXES="not-json", DATABASE_URL="invalid"))

    @contextmanager
    def session(self, profile, override=None):
        child = self.launch(profile, override)
        try:
            with selectors.DefaultSelector() as sel:
                sel.register(child.stdout, selectors.EVENT_READ)
                if not sel.select(15):
                    raise RuntimeError("Native handshake timeout")
            line = child.stdout.readline(513)
            if not line or len(line) > 512:
                raise RuntimeError("Missing native handshake")
            hello = json.loads(line)
            if (set(hello) - {"control"} != {"port", "grant", "version", "welcome"}
                    or not isinstance(hello["welcome"], bool) or hello["version"] != self.info["CFBundleShortVersionString"]):
                raise RuntimeError("Unexpected native handshake")
            yield hello
        finally:
            child.stdin.close()
            try:
                code = child.wait(timeout=20)
            except subprocess.TimeoutExpired:
                child.terminate()
                child.wait(timeout=10)
                raise
            finally:
                child.stdout.close()
                child.stderr.close()
            if code != 0:
                raise RuntimeError(f"Unexpected native exit {code}")

    def mcp(self, profile, method, **params):
        raw = json.dumps(dict(jsonrpc="2.0", id=1, method=method, params=params))
        reply = subprocess.check_output(self.flags + [self.host, "--mcp", profile], text=True,
                                        input=raw+"\n", cwd=self.program, timeout=10)
        return json.loads(reply)


def request(hello, path, headers=None, *, body=None):
    client = HTTPConnection("127.0.0.1", hello["port"], timeout=10)
    try:
        client.request("GET" if body is None else "POST", path, headers=headers or {}, body=body)
        response = client.getresponse()
        return response.status, response.headers, response.read()
    finally:
        client.close()


def login(hello):
    auth = {"X-Workbench-Launch": hello["grant"]}
    status, headers, body = request(hello, "/inbox", auth)
    cookie = headers.get("set-cookie", "")
    if status != 200 or "HttpOnly" not in cookie or "SameSite=Strict" not in cookie:
        raise RuntimeError("Session not established")
    if hello["grant"].encode() in body or "connect-src 'self'" not in headers["content-security-policy"]:
        raise RuntimeError("Unprotected response")
    return {"Cookie": cookie.split(";")[0]}


@unittest.skipUnless(os.name == "posix", "macOS / Linux payload")
class Native(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = os.environ.get("WB_TEST_NATIVE_PAYLOAD")
        if root:
            cls.bundle = Path(root)
        else:
            from scripts.build_native import stage
            temp = TemporaryDirectory()
            cls.addClassCleanup(temp.cleanup)
            cls.bundle = Path(temp.name) / "Staged core"
            stage(cls.bundle, resources_only=True, isolated_check=True)
        cls.payload = Payload(cls.bundle)

    def setUp(self):
        temporary = TemporaryDirectory(dir="/tmp")
        self.addCleanup(temporary.cleanup)
        self.profile = Path(temporary.name) / "独立 profile"

    def test_background_intake_survives_view_detach_and_explicit_exit(self):
        """Model orderOut by retaining the private pipe with zero UI requests."""
        from contextlib import closing
        from time import sleep, monotonic

        bootstrap = """
import sys,time
from pathlib import Path
from types import SimpleNamespace
sys.path[:0] = sys.argv[1:3]
import native_host
def offline(event,args):
    if event in ('socket.connect','socket.getaddrinfo','socket.sendto','smtplib.connect','subprocess.Popen'):
        raise PermissionError(event)
sys.addaudithook(offline)
root = Path(sys.argv[3])
serve = native_host.serve
def synthetic(*args):
    from app.db import create_db_and_tables,engine
    from app.config import get_settings
    from app.models import Company,Contact,SenderAccount,EmailDraft
    from app.services import queue
    from app import scheduler
    from sqlmodel import Session
    assert get_settings().dry_run_email
    queue.validate_contact_email = lambda *a,**k: SimpleNamespace(is_blocking=False)
    scheduler.sync_power_awake = lambda *a: None
    create_db_and_tables()
    with Session(engine) as db:
        db.add(Company(id='demo',name='Synthetic',domain='local.invalid'))
        db.flush()
        db.add(Contact(id=1,company_id='demo',email='test@local.invalid'))
        db.add(SenderAccount(id=1,name='Test',email='sender@example.test',smtp_host='smtp.invalid'))
        db.flush()
        draft=EmailDraft(id=1,company_id='demo',contact_id=1,subject='Demo',
                         body_html='<p>Synthetic</p>',body_text='Synthetic',template_snapshot='{}')
        db.add(draft)
        db.flush()
        queue.record_approval(db,draft)
        db.commit()
    original = scheduler.process_next_queue_handoff_batch
    def held(session):
        # Allow the driver to detach BEFORE a real scheduler intake is processed.
        (root/'waiting').touch()
        for _ in range(400):
            if (root/'detached').exists():
                return original(session)
            time.sleep(.025)
        raise RuntimeError('view did not detach')
    scheduler.process_next_queue_handoff_batch = held
    serve(*args)
native_host.serve=synthetic
native_host.run(root)
"""
        root, p = self.profile, self.payload
        database = root / "data/workbench.db"

        def state():
            with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
                return db.execute("""SELECT status,(SELECT sum(queued_count) FROM queue_handoff_runs),
                    (SELECT count(*) FROM activity_records) FROM email_drafts WHERE draft_id=1""").fetchone()

        def wait_for(check):
            until = monotonic() + 10
            while not check():
                if monotonic() >= until:
                    self.fail(f"Timed out, durable state {state()}")
                sleep(.05)

        with p.session(root, ["-c", bootstrap, p.program, p.resources / "packages", root]) as h:
            cookie = login(h)
            origin = "http://127.0.0.1:" + str(h["port"])
            status, headers, _ = request(h, "/send/start", cookie | {
                "Origin": origin, "Content-Type": "application/x-www-form-urlencoded",
            }, body="draft_ids=1&sender_ids=1")
            self.assertIn(status, (302, 303), headers)
            wait_for((root / "waiting").exists)
            self.assertEqual(state(), ("approved", 0, 0))
            (root / "detached").touch()
            wait_for(lambda: state() == ("queued", 1, 0))
            # Simulate Dock reopen with the same owner and cookie.
            self.assertEqual(request(h, "/inbox", cookie)[0], 200)
        # Explicit Quit closes the private control pipe and waits for clean shutdown.
        self.assertFalse((root / "agent.sock").exists())
        with self.assertRaises(OSError):
            request(h, "/health", cookie)
        self.assertEqual(state(), ("queued", 1, 0))
        with p.session(root) as restarted:
            self.assertEqual(request(restarted, "/inbox", login(restarted))[0], 200)
            self.assertEqual(request(restarted, "/inbox", cookie)[0], 403)
            self.assertEqual(state(), ("queued", 1, 0))

    def test_package_layout_and_interpreter_isolation(self):
        from scripts.build_native import stage
        p = self.payload
        self.assertEqual(p.info["CFBundleExecutable"], "Workbench")
        self.assertEqual(p.info["CFBundleShortVersionString"], "6.3.1")
        self.assertNotIn("NSAllowsArbitraryLoads", p.info["NSAppTransportSecurity"])
        self.assertFalse(any(f.name in {".env", "profile", "workbench.db", ".agent-token",
                                       "Workbench.command", "pip", "playwright"} for f in p.resources.rglob("*")))
        with self.assertRaises(ValueError):
            stage(self.bundle, resources_only=True)
        with self.assertRaises(ValueError):
            stage(self.profile.with_suffix(".app"), resources_only=True)

    def test_precompiled_inbox_survives_relocation_and_checks_source(self):
        p = self.payload
        check = """
import sys
from pathlib import Path
sys.path[:0] = ['program', 'packages']
from app.views import ui
env = ui().env
for name in ('inbox.html', '_mail.html', '_nav.html', '_inbox_live.html'):
    source, path, _ = env.loader.get_source(env, name)
    cache = env.bytecode_cache
    other = '/different/Workbench.app/' + name
    assert cache.get_bucket(env, name, other, source).code is not None
    assert cache.get_bucket(env, name, other, source + 'changed').code is None
"""
        subprocess.run(p.flags + ["-c", check], cwd=p.resources, check=True, timeout=15)

    def test_one_use_grant_host_origin_and_late_core(self):
        with self.payload.session(self.profile) as h:
            self.assertEqual(len(h["grant"]), 64)
            auth = {"X-Workbench-Launch": h["grant"]}
            for url, headers in [("/health",{}), ("/inbox",{}), ("/",auth),
                                 ("/inbox",auth | {"Host":"other.invalid"}),
                                 ("/inbox",auth | {"Origin":"https://other.invalid"})]:
                self.assertEqual(request(h, url, headers)[0], 403)
            cookie = login(h)
            self.assertEqual(request(h, "/inbox", auth)[0], 403)
            for extra in [{"Sec-Fetch-Site":"cross-site"}, {"Origin":"null"},
                          {"Host":"127.0.0.1:1"}, {"Cookie":"wb_native=invalid"}]:
                self.assertEqual(request(h, "/inbox", cookie | extra)[0], 403)
            self.assertEqual(request(h, "/queue/handoff/status", cookie)[0], 200)
            self.assertFalse((self.profile / "data/workbench.db").exists())
            for path in ("/inbox", "/address-book", "/crm", "/send-records",
                         "/static/mail.css", "/static/workbench.png"):
                self.assertEqual(request(h, path, cookie)[0], 200, path)
            self.assertFalse(json.loads(request(h, "/health", cookie)[2])["core"])
            origin = "http://127.0.0.1:" + str(h["port"])
            self.assertEqual(request(h, "/api/agent", cookie | {"Origin":origin}, body=b"{}")[0], 403)
            self.assertIn("后台收件默认关闭", request(h, "/inbox", cookie)[2].decode())
            self.assertEqual(request(h, "/templates", cookie)[0], 200)
            self.assertFalse(json.loads(request(h, "/health", cookie)[2])["core"])
        with self.payload.session(self.profile) as h:
            cookie = login(h)
            self.assertEqual(request(h, "/templates", cookie)[0], 200)
            self.assertFalse(json.loads(request(h, "/health", cookie)[2])["core"])
            self.assertEqual(request(h, "/queue/handoff/status", cookie)[0], 200)
            self.assertFalse(json.loads(request(h, "/health", cookie)[2])["core"])

            self.assertEqual(request(h, "/rules", cookie)[0], 200)
            self.assertFalse(json.loads(request(h, "/health", cookie)[2])["core"])
            self.assertEqual(request(h, "/api/sync/bd-database/status", cookie)[0], 200)
            self.assertTrue(json.loads(request(h, "/health", cookie)[2])["core"])

    def test_rules_read_is_lazy_but_configuration_still_requires_dispatch(self):
        with self.payload.session(self.profile) as h:
            cookie = login(h)
            html = request(h, "/rules", cookie)[2].decode()
            self.assertIn("Follow-up - No Reply", html)
            self.assertFalse(json.loads(request(h, "/health", cookie)[2])["core"])
            headers = cookie | {"Origin": "http://127.0.0.1:" + str(h["port"]),
                                "Content-Type": "application/x-www-form-urlencoded"}
            body = "enabled=true&template_id=2&priorities=A%2CC"
            self.assertEqual(request(h, "/followup-cadence", headers, body=body)[0], 303)
            self.assertTrue(json.loads(request(h, "/health", cookie)[2])["core"])
        with self.payload.session(self.profile) as h:
            cookie = login(h)
            self.assertTrue(json.loads(request(h, "/health", cookie)[2])["core"])
            html = request(h, "/rules", cookie)[2].decode()
            self.assertIn('value="true" checked', html)
            self.assertIn('value="A,C"', html)

    def test_fresh_catalog_is_canonical_under_racing_first_access(self):
        from contextlib import closing
        from concurrent.futures import ThreadPoolExecutor

        def snapshot(profile):
            with closing(sqlite3.connect(profile / "data/workbench.db")) as db:
                assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
                objects = list(db.execute("SELECT name,sql FROM sqlite_master ORDER BY name"))
                rows = {}
                for table, in db.execute("SELECT name FROM sqlite_master WHERE type='table'"):
                    fields = [r[1] for r in db.execute(f"PRAGMA table_info({table})")
                              if r[1] not in ("created_at", "updated_at")]
                    rows[table] = list(db.execute(f"SELECT {','.join(fields)} FROM {table} ORDER BY rowid"))
                return objects, rows

        with self.payload.session(self.profile) as h:
            cookie = login(h)
            with ThreadPoolExecutor(5) as pool:
                paths = ("/templates", "/settings", "/planner", "/senders", "/")
                self.assertEqual(list(pool.map(lambda path: request(h, path, cookie)[0], paths)), [200] * 5)
            self.assertFalse(json.loads(request(h, "/health", cookie)[2])["core"])
            seeded = snapshot(self.profile)
            self.assertEqual(len(seeded[1]["email_templates"]), 2)
            self.assertEqual(request(h, "/api/sync/bd-database/status", cookie)[0], 200)
            self.assertTrue(json.loads(request(h, "/health", cookie)[2])["core"])
            self.assertEqual(snapshot(self.profile), seeded)
        other = self.profile.parent / "orm"
        with self.payload.session(other) as h:
            cookie = login(h)
            self.assertEqual(request(h, "/api/sync/bd-database/status", cookie)[0], 200)
            self.assertEqual(snapshot(other), seeded)

    def test_catalog_rejects_foreign_schema_and_rolls_back_ddl(self):
        from app.first_catalog import _create, _mail_only
        from contextlib import closing
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE TABLE inbox_headers (id INTEGER)")
            db.execute("INSERT INTO inbox_headers VALUES (19)")
            db.commit()
            self.assertTrue(_mail_only(db))
            with self.assertRaises(sqlite3.OperationalError), db:
                db.execute("BEGIN IMMEDIATE")
                _create(db, ["CREATE TABLE app_settings (id INTEGER)", "not SQL"], {})
            self.assertTrue(_mail_only(db))
            self.assertEqual(db.execute("SELECT id FROM inbox_headers").fetchone(), (19,))
            db.execute("CREATE VIEW foreign_view AS SELECT * FROM inbox_headers")
            self.assertFalse(_mail_only(db))
            db.execute("DROP VIEW foreign_view")
            db.execute("PRAGMA user_version=11")
            self.assertFalse(_mail_only(db))
            db.execute("PRAGMA user_version=0")
            db.execute("CREATE TABLE app_settings (key TEXT)")
            self.assertFalse(_mail_only(db))

    def test_no_ui_concurrent_calls_reuse_one_owner_and_lease(self):
        from concurrent.futures import ThreadPoolExecutor
        from contextlib import closing
        from time import sleep, monotonic

        p, root = self.payload, self.profile
        path = root / "agent.sock"
        def read(_):
            reply = p.mcp(root, "tools/call", name="workbench_status")["result"]
            self.assertNotIn("isError", reply)
            self.assertTrue(json.loads(reply["content"][0]["text"])["dry_run"])
            return path.stat().st_ino

        self.assertIn("error", p.mcp(root, "tools/call", name="workbench_queue_approved"))
        self.assertFalse(root.exists())
        with ThreadPoolExecutor(max_workers=4) as pool:
            ids = set(pool.map(read, range(4)))
        self.assertEqual(len(ids), 1)
        self.assertEqual(path.stat().st_mode & 0o077, 0)
        self.assertEqual((root/"ui.sock").stat().st_mode & 0o077, 0)
        reply = p.mcp(root, "tools/call", name="workbench_contacts")["result"]
        self.assertEqual(json.loads(reply["content"][0]["text"]), [])
        self.assertFalse((root/"data/workbench.db").exists())
        with p.session(root) as hello:
            self.assertTrue(hello["welcome"])
            self.assertIn(read(0), ids)
            self.assertFalse(json.loads(request(hello, "/health", login(hello))[2])["core"])
            second = p.launch(root)
            self.assertFalse(second.communicate(input=b"", timeout=10)[0])
            self.assertNotEqual(second.returncode, 0)
        self.assertFalse(path.exists())
        # A stale, private socket can be recovered only by a new lock owner.
        with closing(socket.socket(socket.AF_UNIX)) as stale:
            stale.bind(str(path))
            path.chmod(0o600)
        # The simulated stale profile requires recovery on an interactive
        # launch. A status read must not start recovery or create tables.
        dbfile = root/"data/workbench.db"
        with closing(sqlite3.connect(dbfile)) as db, db:
            db.execute("CREATE TABLE email_drafts(status TEXT)")
            db.execute("INSERT INTO email_drafts VALUES ('sending')")
        before = dbfile.read_bytes()
        read(0)
        result = p.mcp(root, "tools/call", name="workbench_queue")["result"]
        self.assertEqual(json.loads(result["content"][0]["text"]), {"sending": 1})
        self.assertEqual(before, dbfile.read_bytes())
        deadline = monotonic() + 10
        while path.exists() and monotonic() < deadline:
            sleep(.05)
        self.assertFalse(path.exists())
        self.assertFalse((root/"ui.sock").exists())

    def test_no_ui_rejects_foreign_endpoint(self):
        p, root = self.payload, self.profile
        root.mkdir(mode=0o700)
        (root/"agent.sock").symlink_to(root/"foreign")
        reply = p.mcp(root, "tools/call", name="workbench_status")["result"]
        self.assertTrue(reply["isError"])
        self.assertFalse((root/"data").exists())

    def test_profile_lock_graceful_eof_restart_and_new_session(self):
        with self.payload.session(self.profile) as h:
            old = login(h)
            second = self.payload.launch(self.profile)
            out, _ = second.communicate(input=b"", timeout=10)
            self.assertNotEqual(second.returncode, 0)
            self.assertEqual(out, b"")
            self.assertEqual(request(h, "/health", old)[0], 200)
        self.assertFalse((self.profile / "agent.sock").exists())
        with socket.socket() as sock:
            self.assertNotEqual(sock.connect_ex(("127.0.0.1",h["port"])), 0)
        with self.payload.session(self.profile) as h2:
            self.assertNotEqual(h["grant"], h2["grant"])
            self.assertEqual(request(h2, "/inbox", old)[0], 403)
            login(h2)

    def test_foreign_profile_and_links_fail_closed(self):
        self.profile.mkdir()
        sentinel = self.profile / "untouched"
        sentinel.write_bytes(b"fixture")
        for path in (self.profile, self.profile.parent / "alias"):
            if path != self.profile:
                path.symlink_to(self.profile, target_is_directory=True)
            proc = self.payload.launch(path)
            out, _ = proc.communicate(input=b"", timeout=8)
            self.assertNotEqual(proc.returncode, 0)
            self.assertEqual(out, b"")
        self.assertEqual(list(self.profile.iterdir()), [sentinel])
        self.assertEqual(sentinel.read_bytes(), b"fixture")

    def test_contacts_stdio_and_hermes_read_only(self):
        p = self.payload
        tools = p.mcp(self.profile, "tools/list")["result"]["tools"]
        self.assertFalse(self.profile.exists())
        names = {x["name"] for x in tools}
        self.assertIn("workbench_status", names)
        self.assertTrue(all(x["annotations"]["readOnlyHint"] for x in tools))
        with p.session(self.profile) as h:
            cookie = login(h)
            headers = cookie | {"Content-Type":"application/x-www-form-urlencoded"}
            data = urlencode(dict(name="示例", email="reader@example.test", category="lab", sender=0))
            self.assertEqual(request(h, "/address-book", headers, body=data)[0], 403)
            headers["Origin"] = "http://127.0.0.1:" + str(h["port"])
            self.assertEqual(request(h, "/address-book", headers, body=data)[0], 303)
            status = p.mcp(self.profile, "tools/call", name="workbench_status")["result"]
            self.assertTrue(json.loads(status["content"][0]["text"])["dry_run"])
            self.assertIn("error", p.mcp(self.profile, "tools/call", name="workbench_sync"))
            from app.agent_client import native_connection
            conn = native_connection(self.profile)
            try:
                conn.request("POST", "/api/agent", json.dumps(dict(name="workbench_sync",
                             arguments={"account":"fixture"})))
                reply = conn.getresponse()
                self.assertEqual(reply.status, 409)
                reply.read()
                conn.request("GET", "/inbox")
                self.assertEqual(conn.getresponse().status, 403)
            finally:
                conn.close()
            init = p.resources / "integrations/workbench/__init__.py"
            spec = importlib.util.spec_from_file_location("native_fixture_plugin", init)
            plugin = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = plugin
            self.addCleanup(sys.modules.pop, spec.name, None)
            self.addCleanup(sys.modules.pop, spec.name + ".agent_client", None)
            spec.loader.exec_module(plugin)
            class SyntheticContext:
                entries = {}
                def register_tool(self, **kw):
                    self.entries[kw["name"]] = kw["handler"]
            ctx = SyntheticContext()
            with patch.dict(os.environ, WORKBENCH_NATIVE_PROFILE=str(self.profile),
                            WORKBENCH_AGENT_WRITE="true"):
                plugin.register(ctx)
                self.assertEqual(set(ctx.entries), names)
                self.assertIn("reader@example.test", ctx.entries["workbench_contacts"]({"query":"reader"}))
            self.assertFalse(json.loads(request(h, "/health", cookie)[2])["core"])
        with patch.dict(os.environ, WORKBENCH_NATIVE_PROFILE=str(self.profile)):
            self.assertIn("reader@example.test", ctx.entries["workbench_contacts"]({"query": "reader"}))
        inode = (self.profile/"agent.sock").stat().st_ino
        self.assertNotIn("isError", p.mcp(self.profile, "tools/call", name="workbench_status")["result"])
        with p.session(self.profile) as h:
            self.assertEqual((self.profile/"agent.sock").stat().st_ino, inode)
            self.assertIn(b"reader@example.test", request(h, "/address-book", login(h))[2])


if __name__ == "__main__":
    unittest.main()
