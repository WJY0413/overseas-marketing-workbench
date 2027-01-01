"""Fresh-process projections must match the migration-aware handlers."""

import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase


class ReadViews(TestCase):
    def probe(self, mode):
        with TemporaryDirectory() as home:
            env = dict(
                PATH=os.environ["PATH"],
                HOME=home,
                WORKBENCH_DATA_DIR=home,
                PYTHONPATH=str(Path(__file__).resolve().parents[1]),
                DRY_RUN_EMAIL="true",
            )
            if mode in ("seeded", "manual"):
                subprocess.run(
                    [sys.executable, __file__, "fixture"], cwd=home, env=env, check=True
                )
            subprocess.run(
                [sys.executable, __file__, mode], cwd=home, env=env, check=True
            )

    def test_readonly_equivalence_and_first_write(self):
        self.probe("seeded")

    def test_new_profile_and_cross_site_guard(self):
        self.probe("blank")

    def test_manual_entry_lock_replay_and_orm_defaults(self):
        if os.name != "posix":
            self.skipTest("POSIX only")
        self.probe("manual")

    def test_source_mismatch_recompiles_without_writing(self):
        from app.views import _Installed
        from jinja2 import DictLoader, Environment, FileSystemBytecodeCache

        with TemporaryDirectory() as home:
            cache = FileSystemBytecodeCache(home)
            source = {"a": "before"}
            assert (
                Environment(loader=DictLoader(source), bytecode_cache=cache)
                .get_template("a")
                .render()
                == "before"
            )
            prior = [x.read_bytes() for x in Path(home).iterdir()]
            source["a"] = "after {{ name }}"
            env = Environment(
                autoescape=True,
                loader=DictLoader(source),
                bytecode_cache=_Installed(home),
            )
            self.assertEqual(
                env.get_template("a").render(name="<x>"), "after &lt;x&gt;"
            )
            self.assertEqual(prior, [x.read_bytes() for x in Path(home).iterdir()])


def fixture():
    from sqlmodel import Session
    from app.models import Company, Contact, ContactRoute, SendRecord
    from app.db import engine, create_db_and_tables
    from app.seed import seed_defaults

    create_db_and_tables()
    seed_defaults()
    with Session(engine) as session:
        session.add_all([Company(name=f"Distributor {i}") for i in range(15)])
        session.add_all(
            [
                Company(id="X", name="Blocked <x>", status="\t NO_GO\n"),
                Company(id="Y", name="Blocked Y", is_blacklisted=True),
                Company(id="A", name="Alpha & Co", customer_library="terminal"),
                Contact(
                    id=1,
                    company_id="A",
                    full_name="Alex <b>",
                    email="straße@example.test",
                ),
                Contact(
                    id=2, company_id="A", full_name="Bob", email="fallback@example.test"
                ),
                ContactRoute(
                    contact_id=1,
                    route_value="strasse@example.test",
                    route_type="email",
                    is_primary=True,
                ),
                ContactRoute(
                    contact_id=1,
                    route_value="straße@example.test",
                    route_type="email",
                    is_primary=True,
                ),
                ContactRoute(contact_id=1, route_value="01234", route_type="phone"),
                SendRecord(
                    company_id="A",
                    contact_id=1,
                    sender_email="sender@example.test",
                    recipient_email="recipient@example.test",
                    subject="History <script>",
                    template_id=1,
                    signature_template_id=999,
                    attachment_paths='["sample.txt","sample.txt"]',
                    smtp_status=" Failed ",
                ),
            ]
        )
        session.commit()


def check(blank):
    from starlette.testclient import TestClient
    from app.entry import app
    from app.mail_store import database
    import sqlite3
    from contextlib import closing

    query = [
        "/crm",
        "/crm?library=dealer&page=2",
        "/crm?library=dealer&page=900",
        "/crm?no_go_query=Blocked&message=%3Cscript%3E",
        "/send-records",
    ]

    def dump():
        if not database().exists():
            return None
        with closing(sqlite3.connect(database().as_uri() + "?mode=ro", uri=True)) as db:
            return list(db.iterdump())

    with TestClient(app) as client:
        prior = dump()
        cold = [client.get(path) for path in query]
        assert all(
            r.status_code == 200 and r.headers["cache-control"] == "no-store"
            for r in cold
        )
        assert (
            client.get("/crm", headers={"sec-fetch-site": "cross-site"}).status_code
            == 403
        )
        assert (
            client.get("/send-records", headers={"host": "invalid.test"}).status_code
            == 403
        )
        assert not client.get("/health").json()["core"]
        assert not {"app.main", "sqlalchemy", "sqlmodel", "fastapi"} & set(sys.modules)
        assert dump() == prior
        if not blank:
            assert (
                "Alex &lt;b&gt;" in cold[0].text
                and "fallback@example.test" in cold[0].text
            )
            assert "Blocked &lt;x&gt;" in cold[3].text and "Blocked Y" in cold[3].text
            assert (
                "History &lt;script&gt;" in cold[-1].text
                and "sample.txt" in cold[-1].text
            )
        else:
            assert not database().exists()
        # A failed validation activates the same core as desktop. No second writer.
        assert (
            client.post("/crm/companies", data={"library": "dealer"}).status_code == 422
        )
        assert client.get("/health").json()["core"]
        for path, old in zip(query, cold):
            hot = client.get(path)
            assert old.content == hot.content, (
                path,
                len(old.content),
                len(hot.content),
            )
        assert client.get("/crm?page=bad").status_code == 422
        for _ in range(2):
            result = client.post(
                "/crm/companies",
                data={"library": "dealer", "company": "Inserted Fixture"},
            )
            assert result.status_code == 200
        with closing(sqlite3.connect(database().as_uri() + "?mode=ro", uri=True)) as db:
            assert db.execute(
                "SELECT count(*) FROM companies WHERE standard_company_name='Inserted Fixture'"
            ).fetchone() == (1,)
            assert db.execute("SELECT count(*) FROM email_drafts").fetchone() == (0,)


def manual():
    from app.entry import app, _requires_recovery
    from app.mail_store import transaction, database, dispatch_lock
    from app.services.company_entry import local_insert
    from starlette.datastructures import FormData
    from starlette.testclient import TestClient
    from concurrent.futures import ThreadPoolExecutor

    data = dict(
        company=" Cold & Co ",
        library="terminal",
        country=" CN ",
        priority=" A ",
        website="https://example.invalid",
        region=" West ",
        company_type=" Team ",
        notes=" <fixture> ",
    )
    form = FormData(data)
    with TestClient(app) as client:
        with dispatch_lock(database()):
            try:
                local_insert(form, _requires_recovery)
            except RuntimeError as exc:
                assert "owns this database" in str(exc)
            else:
                raise AssertionError("failed to enforce physical database lock")
        assert local_insert(form, lambda db: True) is None
        assert (
            client.post(
                "/crm/companies", data=data, headers={"origin": "http://other.invalid"}
            ).status_code
            == 403
        )
        with transaction() as db:
            assert not db.execute(
                "SELECT 1 FROM companies WHERE standard_company_name='Cold & Co'"
            ).fetchone()

        def add(i):
            return client.post("/crm/companies", data=data, follow_redirects=False)

        with ThreadPoolExecutor(max_workers=4) as pool:
            replies = list(pool.map(add, range(8)))
        assert all(r.status_code == 303 for r in replies)
        assert not client.get("/health").json()["core"]
        assert "app.main" not in sys.modules and "sqlalchemy" not in sys.modules
        blocked = client.post(
            "/crm/companies",
            data=dict(company="Blocked Y", library="terminal"),
            follow_redirects=False,
        )
        assert (
            blocked.status_code == 303
            and "/crm?library=dealer" in blocked.headers["location"]
        )
        with transaction() as db:
            assert (
                db.execute(
                    "SELECT count(*) FROM companies WHERE standard_company_name='Cold & Co'"
                ).fetchone()[0]
                == 1
            )
            assert (
                db.execute(
                    "SELECT is_blacklisted FROM companies WHERE standard_company_name='Blocked Y'"
                ).fetchone()[0]
                == 1
            )
            assert db.execute("SELECT count(*) FROM email_drafts").fetchone()[0] == 0
            db.execute(
                "CREATE TRIGGER test_custom AFTER INSERT ON companies BEGIN SELECT 1; END"
            )
        # Declining an unrecognised schema must preserve the original request, exactly once.
        resp = client.post(
            "/crm/companies",
            data=dict(data, company="ORM Fixture"),
            follow_redirects=False,
        )
        assert resp.status_code == 303 and client.get("/health").json()["core"]
        with transaction() as db:
            records = [
                dict(r)
                for r in db.execute(
                    "SELECT * FROM companies WHERE standard_company_name IN ('Cold & Co','ORM Fixture')"
                )
            ]
            assert len(records) == 2
            for record in records:
                assert record.pop("company_id").startswith("WB")
                assert record.pop("domain").endswith(".email-workbench-local.invalid")
                for k in ("standard_company_name", "created_at", "updated_at"):
                    assert record.pop(k)
            assert records[0] == records[1]
            assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


if __name__ == "__main__":

    def block(name, args):
        if name == "socket.connect":
            raise AssertionError("outbound connect")

    sys.addaudithook(block)
    if sys.argv[1] == "fixture":
        fixture()
    elif sys.argv[1] == "manual":
        manual()
    else:
        check(sys.argv[1] == "blank")
