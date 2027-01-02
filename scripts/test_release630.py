"""Private AppKit handoff to normal delivery code. Synthetic identities and a memory SMTP sink only."""

import json
import os
import sqlite3
import subprocess
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep

from scripts.test_native610 import Payload, login, request

BOOT = """
import sys, smtplib
from pathlib import Path
from types import SimpleNamespace
sys.path[:0] = sys.argv[1:3]
import native_host
root = Path(sys.argv[3])
def deny(event,args):
    if event in ('socket.connect','socket.getaddrinfo','socket.sendto','smtplib.connect','subprocess.Popen'):
        raise PermissionError(event)
sys.addaudithook(deny)
class Sink:
    def __init__(self,host,port,**kw):
        import ssl
        ctx = kw["context"]
        assert ctx.check_hostname and ctx.verify_mode == ssl.CERT_REQUIRED
        assert ctx.cert_store_stats()["x509_ca"] > 0
        assert host=='smtp.invalid' and port==465
    def __enter__(self): return self
    def __exit__(self,*args): return False
    def login(self,user,password):
        assert user=='sender@example.test' and password=='dummy'
    def send_message(self,msg):
        assert msg['To']=='recipient@example.test'
        with (root/'sink').open('a') as out: print(msg['Subject'],file=out)
        return {}
smtplib.SMTP_SSL=Sink
serve=native_host.serve
def fixture(*args):
    from app.db import create_db_and_tables, engine
    from app.config import get_settings
    from app.models import Company,Contact,SenderAccount,EmailDraft
    from app.services.secrets import encrypt_secret
    from app.services import queue,power_awake
    from sqlmodel import Session
    from datetime import time
    assert get_settings().dry_run_email and not get_settings().workbench_agent_write
    power_awake._is_supported=lambda:False
    queue.validate_contact_email=lambda *a,**k: SimpleNamespace(is_blocking=False)
    create_db_and_tables()
    with Session(engine) as db:
        if not db.get(Contact,1):
            db.add(Company(id='A',name='Fixture',domain='example.test'))
            db.flush()
            db.add(Contact(id=1,company_id='A',email='recipient@example.test'))
            db.add(SenderAccount(id=1,name='Sample',email='sender@example.test',smtp_host='smtp.invalid',
                smtp_port=465,smtp_password_encrypted=encrypt_secret('dummy'),
                window_start=time.min,window_end=time.max,random_delay_min_seconds=0,random_delay_max_seconds=0))
            db.flush()
            db.add(EmailDraft(id=1,contact_id=1,company_id='A',subject='Synthetic',body_text='Hello',body_html='<p>Hello</p>'))
            db.commit()
    serve(*args)
native_host.serve=fixture
native_host.run(root)
"""


class NativeRelease(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from scripts.build_native import stage

        td = TemporaryDirectory(dir="/tmp")
        cls.addClassCleanup(td.cleanup)
        root = Path(td.name)
        cls.bundles = {}
        for check in (False, True):
            key = "WB_TEST_ISOLATED_PAYLOAD" if check else "WB_TEST_RELEASE_PAYLOAD"
            dest = Path(os.environ[key]) if key in os.environ else root / str(check)
            if key not in os.environ:
                stage(dest, resources_only=True, isolated_check=check)
            cls.bundles[check] = Payload(dest)

    def setUp(self):
        td = self.enterContext(TemporaryDirectory(dir="/tmp"))
        self.root = Path(td) / "profile"

    def start(self, check=False):
        p = self.bundles[check]
        return p.session(
            self.root, ["-c", BOOT, p.program, p.resources / "packages", self.root]
        )

    def state(self):
        file = self.root / "data/workbench.db"
        with closing(sqlite3.connect(file.as_uri() + "?mode=ro", uri=True)) as db:
            return db.execute("""SELECT status,(SELECT count(*) FROM activity_records),
                (SELECT value FROM app_settings WHERE key='queue_paused')
                FROM email_drafts WHERE draft_id=1""").fetchone()

    def connect(self, h):
        origin = "http://127.0.0.1:" + str(h["port"])
        self.auth = login(h)
        self.ui = self.auth | {
            "Origin": origin,
            "Content-Type": "application/x-www-form-urlencoded",
        }
        self.control = {
            "Origin": origin,
            "X-Workbench-Control": h.get("control", "bogus"),
        }

    def post(self, h, path, body=""):
        status, headers, _ = request(h, path, self.ui, body=body)
        self.assertEqual(status, 303, headers)

    def test_release_live_is_explicit_reversible_and_does_not_survive_restart(self):
        with self.start() as h:
            self.assertIn("control", h)
            self.connect(h)
            page = request(h, "/settings", self.auth)[2].decode()
            self.assertIn("演练模式", page)
            self.assertNotIn(h["control"], page)
            self.assertNotIn('action="/settings/send-mode"', page)
            self.assertNotIn('库来源<select name="mode" disabled', page)
            for headers in (
                self.ui,
                self.ui | self.control,
                self.control | {"Origin": "https://foreign.invalid"},
                self.control | {"X-Workbench-Control": h["grant"]},
            ):
                self.assertEqual(
                    request(h, "/native/mode/live", headers, body="")[0], 403
                )
            for val in ("true", "false"):
                self.assertEqual(request(h, "/settings/send-mode", self.ui, body="dry_run_email="+val)[0], 403)
            self.assertFalse((self.root / ".env").exists())
            self.assertIn("演练模式", request(h, "/settings", self.auth)[2].decode())
            self.assertEqual(
                request(h, "/native/mode/live", self.control, body="")[2], b"live"
            )
            self.assertIn(
                "真实发送模式", request(h, "/settings", self.auth)[2].decode()
            )
            self.assertFalse((self.root / "sink").exists())
            self.post(h, "/drafts/1/approve")
            self.post(h, "/drafts/1/queue", "sender_id=1")
            until = monotonic() + 12
            while self.state()[0] != "sent" and monotonic() < until:
                sleep(0.05)
            self.assertEqual(self.state()[:2], ("sent", 1))
            self.assertEqual(
                request(h, "/native/mode/practice", self.control, body="")[2],
                b"practice",
            )
            self.assertIn("演练模式", request(h, "/settings", self.auth)[2].decode())
            self.assertEqual(
                request(h, "/native/mode/live", self.control, body="")[2], b"live"
            )
        with self.start() as h:
            old = self.control["X-Workbench-Control"]
            self.connect(h)
            self.assertEqual(
                request(
                    h,
                    "/native/mode/live",
                    self.control | {"X-Workbench-Control": old},
                    body="",
                )[0],
                403,
            )
            self.assertIn("演练模式", request(h, "/settings", self.auth)[2].decode())
        self.assertEqual((self.root / "sink").read_text().splitlines(), ["Synthetic"])

    def test_practice_queue_is_not_promoted(self):
        with self.start() as h:
            self.connect(h)
            self.post(h, "/drafts/1/approve")
            self.post(h, "/drafts/1/queue", "sender_id=1")
            self.assertEqual(self.state()[0], "queued")
            self.assertEqual(
                request(h, "/native/mode/live", self.control, body="")[2], b"live"
            )
            self.assertEqual(self.state(), ("queued", 0, "true"))
            self.post(h, "/queue/resume")
            self.assertNotEqual(self.state()[0], "sent")
        self.assertFalse((self.root / "sink").exists())

    def test_session_config_cannot_enable_live_or_agent_writes(self):
        with self.start() as h:
            self.connect(h)
            self.post(h, "/settings/linkedin-library", "mode=native")
        env = self.root / ".env"
        self.assertIn("LINKEDIN_MASTER_SQLITE_PATH", env.read_text())
        self.assertTrue((self.root / "data/linkedin_people_master.sqlite").is_file())
        with env.open("a") as f:
            f.write("\nDRY_RUN_EMAIL=false\nWORKBENCH_AGENT_WRITE=true\n")
        with self.start() as h:
            self.connect(h)
            self.assertIn("演练模式", request(h, "/settings", self.auth)[2].decode())
        self.assertFalse((self.root / "sink").exists())

    def test_offline_backup_refuses_running_or_linked_profile(self):
        p = self.bundles[False]
        def backup():
            return subprocess.run(p.flags + [p.host, "--backup", self.root],
                                  capture_output=True, text=True, timeout=15)
        with self.start() as h:
            self.connect(h)
            self.assertNotEqual(backup().returncode, 0)
        saved = backup()
        self.assertEqual(saved.returncode, 0, saved.stderr)
        dest = Path(saved.stdout.strip())
        self.assertEqual(dest.parent, self.root.parent)
        self.assertFalse((dest/"data/desktop.lock").exists())
        with closing(sqlite3.connect((dest/"data/workbench.db").as_uri()+"?mode=ro", uri=True)) as db:
            self.assertEqual(db.execute("select count(*) from email_drafts").fetchone(), (1,))
        (self.root/"link").symlink_to(dest)
        self.assertNotEqual(backup().returncode, 0)
        self.assertEqual(list(dest.parent.glob("profile-backup-*")), [dest])

    def test_check_identity_cannot_authorize(self):
        with self.start(check=True) as h:
            self.assertNotIn("control", h)
            self.connect(h)
            self.assertEqual(
                request(h, "/native/mode/live", self.control, body="")[0], 403
            )
            self.assertIn("隔离验收版", request(h, "/settings", self.auth)[2].decode())
        self.assertFalse((self.root / "sink").exists())
