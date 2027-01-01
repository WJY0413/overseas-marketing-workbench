"""Offline, isolated tests. No credentials, mailbox or user profile required."""

import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from app.config import get_settings
from app.services import address_book, inbox
from scripts.build_hermes import build


class FakeIMAP:
    generation = 1
    size = 53
    partial = False

    def __init__(self):
        self.calls = []

    @contextmanager
    def open(self, account):
        yield self, {b"UIDVALIDITY": self.generation, b"EXISTS": self.size}

    def search(self, args):
        start = int(args[1].split(":")[0])
        return list(range(min(start, self.size), self.size + 1))

    def fetch(self, uids, selectors):
        self.calls.append(selectors)
        if isinstance(uids, str):
            first, last = map(int, uids.split(":"))
            return {u: {b"UID": u} for u in range(first, last + 1)}
        if selectors == ["UID"]:
            return {u: {b"SEQ": u} for u in uids}
        if selectors == ["FLAGS"]:
            return {u: {b"FLAGS": ()} for u in uids}
        if selectors == ["BODYSTRUCTURE"]:
            return {
                uids[0]: {
                    b"BODYSTRUCTURE": (
                        [
                            (b"TEXT", b"PLAIN", None, None, None, b"7BIT", 9, 1),
                            (
                                b"APPLICATION",
                                b"PDF",
                                None,
                                None,
                                None,
                                b"BASE64",
                                8,
                                None,
                                (b"ATTACHMENT", (b"FILENAME", b"fake.pdf")),
                            ),
                        ],
                        b"MIXED",
                    )
                }
            }
        if selectors[0].startswith("BODY.PEEK["):
            part = selectors[0][10]
            return {uids[0]: {b"BODY[]": b"<script>x" if part == "1" else b"SGVsbG8="}}
        assert "HEADER.FIELDS" in selectors[1] and "PEEK" in selectors[1]
        return {
            u: {
                b"BODY[HEADER.FIELDS]": f"From: Fixture <no@mail.test>\r\nSubject: Header {u}\r\nMessage-ID: <{u}@mail.test>\r\nReferences: <root@mail.test>\r\n\r\n".encode(),
                b"FLAGS": (),
            }
            for u in (uids[:-1] if self.partial else uids)
        }


class Mail(TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(
            patch.dict(
                os.environ,
                dict(
                    WORKBENCH_DATA_DIR=str(self.dir),
                    WORKBENCH_INBOXES=json.dumps({"sample": {"host": "invalid", "username": "a"}}),
                    DATABASE_URL="",
                ),
                clear=False,
            )
        )
        get_settings.cache_clear()
        self.addCleanup(get_settings.cache_clear)
        inbox.failures.clear()
        self.fake = FakeIMAP()
        self.enterContext(patch.object(inbox, "connect", self.fake.open))

    def test_incremental_atomic_uid_rollover_and_lazy_parts(self):
        self.assertEqual(inbox.sync("sample")["received"], 50)
        self.assertEqual(inbox.sync("sample")["received"], 0)
        self.assertEqual(inbox.sync("sample", True)["received"], 3)
        self.assertEqual(len(inbox.search("sample", before=4)), 3)
        item = inbox.search("sample")[0]["id"]
        self.assertEqual(len(inbox.thread("sample", item)), 50)
        self.assertNotIn(["BODYSTRUCTURE"], self.fake.calls)
        self.assertEqual(inbox.read("sample", item)["text"], "<script>x")
        self.assertFalse(any("PEEK[2]" in str(c) for c in self.fake.calls))
        self.assertEqual(inbox.read("sample", item, "2"), ("fake.pdf", b"Hello"))
        inbox.mark("sample", item, False)
        self.assertEqual(inbox.search("sample", unread=True)[0]["uid"], 52)
        self.fake.size += 2
        self.fake.partial = True
        with self.assertRaises(inbox.MailError):
            inbox.sync("sample")
        self.assertEqual(inbox.search("sample")[0]["uid"], 53)
        with self.assertRaisesRegex(inbox.MailError, "秒"):
            inbox.sync("sample")
        self.fake.partial = False
        inbox.failures.clear()
        self.assertEqual(inbox.sync("sample")["received"], 2)
        self.assertFalse(inbox.search("sample")[2]["unread"])
        self.fake.generation += 1
        with self.assertRaises(inbox.MailError):
            inbox.read("sample", item)
        inbox.sync("sample")
        with self.assertRaises(inbox.MailError):
            inbox.message("sample", item)
        self.assertNotEqual(item, inbox.search("sample")[2]["id"])

    def test_separate_sources_and_paging(self):
        self.assertTrue(address_book.save("Local", "local@example.test", "Partners"))
        self.assertFalse(address_book.save("New", "LOCAL@example.test"))
        self.assertEqual(address_book.search(category="Partners")[0]["name"], "Local")
        path = self.dir / "external%20#.db"
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE customer(label,addr)")
            db.executemany(
                "INSERT INTO customer VALUES (?,?)", [(f"A{i}", f"{i}@example.test") for i in range(51)]
            )
            db.commit()
        raw = path.read_bytes()
        get_settings().workbench_books["other"] = dict(
            path=str(path), table="customer", name="label", email="addr"
        )
        self.assertEqual(len(address_book.search("other", page=3)), 1)
        self.assertEqual(len(address_book.search("other", "@example")), 26)
        self.assertEqual(len(address_book.search("other", "' OR 1=1")), 0)
        self.assertEqual(path.read_bytes(), raw)
        self.assertEqual(len(address_book.search()), 1)
        with self.assertRaises(ValueError):
            address_book.search(str(path))

    def test_mail_ui_escapes_body_and_disables_cross_site(self):
        from starlette.testclient import TestClient

        from app.entry import app

        # test_queue_safety patches app.config at module discovery time.
        with patch("app.entry.get_settings", get_settings), TestClient(app) as client:
            self.assertEqual(client.get("/inbox").status_code, 200)
            self.assertEqual(self.fake.calls, [])
            self.assertEqual(
                client.post(
                    "/inbox",
                    data={"account": "sample", "action": "sync"},
                    headers={"origin": "https://external.invalid"},
                ).status_code,
                403,
            )
            self.assertEqual(self.fake.calls, [])
            response = client.post("/inbox", data={"account": "sample", "action": "sync"})
            self.assertIn("Header 53", response.text)
            item = inbox.search("sample")[0]["id"]
            self.assertIn("&lt;script&gt;x", client.get(f"/inbox?item={item}").text)
            self.assertEqual(
                client.get(f"/inbox/file?account=sample&item={item}&section=2").content, b"Hello"
            )
            self.assertFalse(client.get("/health").json()["core"])

    def test_hermes_and_stdio_schema(self):
        plugin = self.dir / "workbench"
        build(plugin)
        spec = importlib.util.spec_from_file_location("demo_plugin", plugin / "__init__.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)

        class Context:
            tools = {}

            def register_tool(self, **kw):
                self.tools[kw["name"]] = kw

        ctx = Context()
        with patch.dict(os.environ, WORKBENCH_AGENT_TOKEN="fixture" * 6, WORKBENCH_AGENT_WRITE="true"):
            module.register(ctx)
            command = [
                sys.executable,
                "-I",
                "-B",
                str(Path(__file__).resolve().parents[1] / "workbench_mcp.py"),
            ]
            request = json.dumps(dict(id=1, method="tools/list"))
            out = subprocess.check_output(command, input=request + "\n", text=True, cwd=self.dir)
            tools = json.loads(out)["result"]["tools"]
            self.assertEqual(set(ctx.tools), {t["name"] for t in tools})
            self.assertIn("workbench_queue_approved", ctx.tools)
            self.assertNotIn("workbench_approve", ctx.tools)
            self.assertNotIn("workbench_send", ctx.tools)
            self.assertIn(
                "error", json.loads(ctx.tools["workbench_search"]["handler"]({"path": "not allowed"}))
            )


class Configuration(TestCase):
    def test_priority_and_safe_booleans(self):
        from app.config import Settings

        with TemporaryDirectory() as root, patch.dict(os.environ, {}, clear=True):
            file = Path(root) / ".env"
            file.write_text('dry_run_email=no\nWORKBENCH_BOOKS=\'{"fixture":{"table":"team"}}\'')
            self.assertTrue(Settings(_env_file=None).dry_run_email)
            self.assertFalse(Settings(_env_file=file).dry_run_email)
            os.environ["DRY_RUN_EMAIL"] = "true"
            self.assertTrue(Settings(_env_file=file).dry_run_email)
            self.assertFalse(Settings(_env_file=file, dry_run_email=False).dry_run_email)
            self.assertEqual(Settings(_env_file=file).workbench_books["fixture"]["table"], "team")
            os.environ["DRY_RUN_EMAIL"] = "unexpected"
            with self.assertRaises(ValueError):
                Settings(_env_file=file)
