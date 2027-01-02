"""N2 native onboarding against relocated, isolated resources. No real credentials."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from scripts.test_native610 import Payload, request

# Run the real inbox connector through decryption, TLS options and read-only selection.
# Substitute only the provider. No real sockets may be opened by the child.
BOOT = """
import sys
program, packages, profile = sys.argv[1:]
sys.path[:0] = [program, packages]
import native_host
attempts, sessions = [], []
def audit(event, args):
    if event in ("socket.connect", "socket.getaddrinfo", "socket.gethostbyname"):
        attempts.append(event)
        raise PermissionError("offline only")
sys.addaudithook(audit)
import imapclient
class Fake:
    def __init__(self, host, *, port, ssl, ssl_context, timeout):
        assert host == 'imap.example.test' and port == 993 and ssl and ssl_context.check_hostname
        sessions.append(host)
    def __enter__(self):
        return self
    def __exit__(self, *exc):
        pass
    def login(self, name, secret):
        assert name == 'reader@example.test' and secret == 'synthetic-IMAP'
    def select_folder(self, folder, readonly):
        assert readonly and folder == 'INBOX'
        return {b'UIDVALIDITY':42, b'EXISTS':51}
    def fetch(self, ids, attrs):
        if isinstance(ids,str):
            assert ids == '2:51'
            return {n:{b'UID':n} for n in range(2,52)}
        return {n:{b'FLAGS':(),b'BODY[HEADER.FIELDS]':('Subject: Synthetic %d\\r\\n\\r\\n'%n).encode()}
                for n in ids}
imapclient.IMAPClient = Fake
native_host.run(native_host.Path(profile))
assert not attempts and len(sessions)==1
"""
IN = dict(action="receive", email="reader@example.test", host="imap.example.test",
          port=993, password="synthetic-IMAP")
OUT = dict(action="send", email="reader@example.test", name="Sample", host="smtp.example.test",
           port=465, password="synthetic-SMTP", daily=24, zone="other", custom_zone="Europe/London",
           mode="random", low=3, high=10, start=["14:00", "09:30"], end=["16:30", "11:30"])


@unittest.skipUnless(os.name == "posix", "macOS / Linux payload")
class Setup(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = os.environ.get("WB_TEST_NATIVE_PAYLOAD")
        if root:
            cls.payload = Payload(Path(root))
        else:
            from scripts.build_native import stage
            temporary = TemporaryDirectory()
            cls.addClassCleanup(temporary.cleanup)
            path = Path(temporary.name) / "Staged setup"
            stage(path, resources_only=True, isolated_check=True)
            cls.payload = Payload(path)

    def setUp(self):
        tmp = TemporaryDirectory(dir="/tmp")
        self.addCleanup(tmp.cleanup)
        self.profile = Path(tmp.name) / "private"
        self.data = self.profile / "data"
        self.setup_file = self.data / "native-setup.json"

    def open(self, h, welcome=True):
        self.assertIs(h["welcome"], welcome)
        auth = {"X-Workbench-Launch": h["grant"]}
        path = "/welcome" if welcome else "/inbox"
        status, headers, page = request(h, path, auth)
        self.assertEqual(status, 200)
        self.assertEqual(headers["cache-control"], "no-store")
        self.assertNotIn(h["grant"].encode(), page)
        self.assertEqual(request(h, path, auth)[0], 403)
        self.cookie = {"Cookie": headers["set-cookie"].split(";")[0]}
        self.h = h
        self.headers = self.cookie | {"Origin": f"http://127.0.0.1:{h['port']}",
                                     "Content-Type": "application/x-www-form-urlencoded"}
        return page.decode()

    def post(self, form, expected=303):
        status, headers, page = request(self.h, "/welcome", self.headers, body=urlencode(form, doseq=True))
        self.assertEqual(status, expected)
        for marker in (b"synthetic-IMAP", b"synthetic-SMTP"):
            self.assertNotIn(marker, page)
            self.assertNotIn(marker, headers.get("location", "").encode())
        return headers.get("location") if expected == 303 else page.decode()

    def test_skip_reopen_and_private_entry(self):
        with self.payload.session(self.profile) as h:
            self.assertEqual(request(h, "/welcome")[0], 403)
            self.assertIn("欢迎使用 Workbench", self.open(h))
            for extra in ({}, {"Origin": "null"}, {"Origin": "https://example.test"}):
                self.assertEqual(request(h, "/welcome", self.cookie | extra, body=urlencode(IN))[0], 403)
            for bad in ("action=finish&action=send", "action=send&start=12:00", "z"*16385):
                self.assertEqual(request(h, "/welcome", self.headers, body=bad)[0], 400)
            self.post(dict(action="finish", dest="//example.test"), 422)
            self.assertFalse(self.setup_file.exists())
            self.assertEqual(self.post(dict(action="finish")), "/inbox")
            self.assertFalse((self.data / ".secret_key").exists())
            self.assertFalse((self.data / "workbench.db").exists())
        with self.payload.session(self.profile) as h:
            self.assertIn("/welcome?step=receive", self.open(h, False))
            self.assertIn("欢迎使用 Workbench", request(h, "/welcome", self.cookie)[2].decode())
            self.assertEqual(json.loads(self.setup_file.read_bytes())["accounts"], {})

    def test_local_save_resume_manual_refresh_and_remove(self):
        p = self.payload
        with p.session(self.profile) as h:
            self.open(h)
            for bad in (dict(host="https://example.test"), dict(password=""), dict(port=0), dict(email="bad")):
                self.post(IN | bad, 422)
            self.assertFalse(self.setup_file.exists())
            self.assertIn("step=send", self.post(IN))
            self.post(IN | dict(email="Reader@example.test"), 422)
            for f in [self.setup_file, self.data / ".secret_key"]:
                self.assertEqual(f.stat().st_mode & 0o777, 0o600)
                self.assertNotIn(b"synthetic-IMAP", f.read_bytes())
            self.assertFalse(json.loads(request(h, "/health", self.cookie)[2])["core"])
            self.assertFalse((self.data / "workbench.db").exists())
            self.assertFalse((self.profile / ".env").exists())
        override = ["-c", BOOT, p.program, p.resources / "packages", self.profile]
        with p.session(self.profile, override) as h:
            self.assertIn("设置发信时段", self.open(h))
            self.assertEqual(self.post(dict(action="finish")), "/inbox")
            self.assertIn(IN["email"], request(h, "/inbox", self.cookie)[2].decode())
            response = request(h, "/inbox", self.headers, body=urlencode(dict(action="sync",account=IN["email"])))
            self.assertEqual(response[0], 303)
            page = request(h, "/inbox", self.cookie)[2].decode()
            self.assertEqual(page.count("Synthetic "), 50)
            self.assertNotIn("synthetic-IMAP", page)
            remove = dict(action="forget", account=IN["email"])
            self.post(remove, 422)
            self.post(remove | dict(confirm="yes"))
            self.assertNotIn(IN["email"], request(h, "/inbox", self.cookie)[2].decode())
            self.assertEqual(json.loads(self.setup_file.read_bytes())["accounts"], {})
            with closing(sqlite3.connect(self.data / "workbench.db")) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM inbox_headers").fetchone()[0], 50)

    def test_legacy_is_untouched_even_on_duplicate_or_removal(self):
        with self.payload.session(self.profile):
            pass
        legacy = {IN["email"]: dict(host=IN["host"], username=IN["email"], password_env="IMAP_PASSWORD_TEST")}
        text = "WORKBENCH_INBOXES='" + json.dumps(legacy) + "'\n"
        dotfile = self.profile / ".env"
        dotfile.write_text(text)
        with self.payload.session(self.profile) as h:
            self.assertIn(IN["email"], self.open(h, False))
            self.post(IN, 422)
            self.post(dict(action="forget", account=IN["email"], confirm="yes"), 422)
            self.post(IN | dict(email="second@example.test"))
            self.assertEqual(dotfile.read_text(), text)
        with self.payload.session(self.profile) as h:
            inbox = self.open(h, False)
            self.assertIn("second@example.test", inbox)
            self.assertIn(IN["email"], inbox)
            self.assertIn("刷新 · " + IN["email"], inbox)

    def test_sender_validation_duplicate_and_real_scheduler_readback(self):
        from cryptography.fernet import Fernet
        from datetime import datetime, timezone
        from types import SimpleNamespace
        from app.services.queue import next_window_start

        with self.payload.session(self.profile) as h:
            self.open(h)
            for bad in (dict(daily=0), dict(daily=10001), dict(zone="Invalid/Zone"), dict(port=25),
                        dict(low=4, high=3), dict(start=["14:00","11:30"], end=["16:00","14:00"]),
                        dict(start=["23:00"], end=["01:00"]), dict(start=["10:00"]*9,end=["11:00"]*9)):
                self.post(OUT | bad, 422)
            self.assertFalse((self.data / "workbench.db").exists())
            self.assertFalse(json.loads(request(h, "/health", self.cookie)[2])["core"])
            with ThreadPoolExecutor(2) as pool:
                results = list(pool.map(lambda _: request(h,"/welcome",self.headers,
                                    body=urlencode(OUT, doseq=True))[0], range(2)))
            self.assertEqual(sorted(results), [303, 422])
            self.post(OUT | dict(daily=72), 422)
            self.assertIn("09:30-11:30, 14:00-16:30", request(h, "/senders", self.cookie)[2].decode())
            self.assertFalse(json.loads(request(h, "/health", self.cookie)[2])["core"])
            self.assertEqual(request(h, "/api/sync/bd-database/status", self.cookie)[0], 200)
            self.assertTrue(json.loads(request(h, "/health", self.cookie)[2])["core"])
            self.assertIn("09:30-11:30, 14:00-16:30", request(h, "/senders", self.cookie)[2].decode())
            with closing(sqlite3.connect(self.data / "workbench.db")) as db:
                db.row_factory = sqlite3.Row
                for table in ("activity_records", "email_drafts"):
                    self.assertEqual(db.execute("SELECT count(*) FROM " + table).fetchone()[0], 0)
                rows = db.execute("SELECT * FROM sender_accounts WHERE email=?", (OUT["email"],)).fetchall()
                self.assertEqual(len(rows), 1)
                sender = SimpleNamespace(**dict(rows[0]))
            self.assertFalse(sender.enable_open_tracking)
            self.assertEqual((sender.daily_limit, sender.random_delay_min_seconds,
                              sender.random_delay_max_seconds), (24,180,600))
            key = (self.data / ".secret_key").read_bytes()
            self.assertEqual(Fernet(key).decrypt(sender.smtp_password_encrypted.encode()), b"synthetic-SMTP")
            self.assertNotIn(b"synthetic-SMTP", self.setup_file.read_bytes())
            for month,hour in [(1,9),(7,8)]:
                now = datetime(2026,month,12,6,tzinfo=timezone.utc)
                self.assertEqual(next_window_start(sender,now), now.replace(hour=hour,minute=30))
        with self.payload.session(self.profile) as h:
            self.assertIn("快速入门", self.open(h))
            self.post(dict(action="finish",dest="address-book"))
        with self.payload.session(self.profile) as h:
            self.open(h, False)

    def test_old_business_profile_skips_and_existing_sender_form_still_works(self):
        with self.payload.session(self.profile) as h:
            self.open(h)
            fields = dict(email="old@example.test", name="Original", smtp_host="smtp.example.test",
                          daily_limit=17, send_timezone="Asia/Tokyo", send_windows="09:00-12:00")
            self.assertEqual(request(h, "/senders", self.headers, body=urlencode(fields))[0], 303)
            self.assertFalse(self.setup_file.exists())
        with self.payload.session(self.profile) as h:
            self.open(h, False)
            self.post(OUT | dict(email=fields["email"]), 422)
            self.assertIn("09:00-12:00", request(h, "/senders", self.cookie)[2].decode())

    def test_sender_insert_matches_full_writer_and_defers_custom_schema(self):
        def save(profile, mode):
            with self.payload.session(profile) as h:
                self.open(h)
                db_path = profile / "data/workbench.db"
                if mode == "active":
                    self.assertEqual(request(h, "/api/sync/bd-database/status", self.cookie)[0], 200)
                if mode == "trigger":
                    self.assertEqual(request(h, "/templates", self.cookie)[0], 200)
                    with closing(sqlite3.connect(db_path)) as db:
                        db.execute("CREATE TRIGGER before_sender BEFORE INSERT ON sender_accounts BEGIN SELECT 1; END")
                self.post(OUT | dict(password=""))
                self.assertEqual(json.loads(request(h, "/health", self.cookie)[2])["core"], mode != "cold")
                with closing(sqlite3.connect(db_path)) as db:
                    db.row_factory = sqlite3.Row
                    rows = db.execute("SELECT * FROM sender_accounts WHERE email=?", (OUT["email"],)).fetchall()
                    self.assertEqual(len(rows), 1)
                    return {k: rows[0][k] for k in rows[0].keys() if k not in ("created_at", "updated_at")}

        original = save(self.profile, "active")
        for mode in ("cold", "trigger"):
            with self.subTest(mode=mode):
                self.assertEqual(save(self.profile.parent / mode, mode), original)

    def test_sender_after_commit_progress_failure_is_not_replayed(self):
        override = ["-c", """
import sys
program, packages, profile = sys.argv[1:]
sys.path[:0] = [program, packages]
import native_host
from app import onboarding
def fail(*args):
    raise OSError("progress unavailable")
onboarding._save = fail
native_host.run(native_host.Path(profile))
""", self.payload.program, self.payload.resources / "packages", self.profile]
        with self.payload.session(self.profile, override) as h:
            self.open(h)
            self.assertIn("发件邮箱已保存", self.post(OUT, 422))
            self.assertIn("已存在", self.post(OUT, 422))
            with closing(sqlite3.connect(self.data / "workbench.db")) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM sender_accounts WHERE email=?",
                                            (OUT["email"],)).fetchone(), (1,))
            self.assertFalse(json.loads(request(h, "/health", self.cookie)[2])["core"])

    def test_failed_replace_preserves_state_and_rejects_links(self):
        from app.onboarding import _save, read_state

        self.data.mkdir(parents=True)
        _save(self.data, read_state(self.data), "send")
        old = self.setup_file.read_bytes()
        with patch("app.onboarding.os.replace", side_effect=OSError("synthetic interrupted write")):
            with self.assertRaises(OSError):
                _save(self.data, read_state(self.data), "done")
        self.assertEqual(self.setup_file.read_bytes(), old)
        self.assertEqual(list(self.data.iterdir()), [self.setup_file])
        kept = self.data / "previous"
        self.setup_file.rename(kept)
        self.setup_file.symlink_to(kept)
        with self.assertRaises(ValueError):
            read_state(self.data)
        self.assertEqual(kept.read_bytes(), old)
