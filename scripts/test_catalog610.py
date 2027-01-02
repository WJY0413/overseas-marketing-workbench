"""True cold processes. Compare display, authorization and writes to full dispatch."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]


class Catalog(TestCase):
    def probe(self, test):
        with TemporaryDirectory() as home:
            env = dict(
                PATH=os.environ["PATH"],
                HOME=home,
                WORKBENCH_DATA_DIR=home,
                PYTHONPATH=str(ROOT),
                DRY_RUN_EMAIL="true",
            )

            def run(mode):
                return subprocess.check_output(
                    [sys.executable, __file__, mode],
                    env=env,
                    cwd=home,
                    text=True,
                    timeout=90,
                )

            run("seed")
            return run(test)

    def test_actual_plan_matches_dispatch_without_sending_or_writing(self):
        self.probe("plan")

    def test_latest_progress_preview_and_recovery_gate(self):
        self.probe("progress")

    def test_cold_views_equal_full_without_side_effects(self):
        self.probe("read")

    @skipUnless(os.name == "posix", "POSIX dispatch lock")
    def test_both_paths_use_same_immutable_writer(self):
        self.assertEqual(json.loads(self.probe("write")), json.loads(self.probe("hot")))

    @skipUnless(os.name == "posix", "POSIX dispatch lock")
    def test_stale_concurrent_edit_commits_once(self):
        self.probe("concurrent")

    def test_trigger_and_invalid_form_fall_back(self):
        self.probe("fallback")

    @skipUnless(os.name == "posix", "POSIX dispatch lock")
    def test_error_after_commit_is_not_replayed(self):
        self.probe("uncertain")


def seed():
    from app.db import create_db_and_tables, engine
    from app.models import (
        AppSetting,
        Company,
        Contact,
        Suppression,
        EmailTemplate,
        SenderAccount,
        SendRecord,
        TemplateRotationPolicy,
    )
    from app.seed import seed_defaults
    from sqlmodel import Session

    create_db_and_tables()
    seed_defaults()
    with Session(engine) as s:
        s.add_all(
            [
                Company(id="ok", name="Stadium", country="UK", company_type="dealer"),
                Company(id="stop", name="Blocked", is_blacklisted=True),
                Company(
                    id="optout", name="Sports", country="UK", company_type="dealer"
                ),
                Contact(id=10, company_id="ok", email="info@local.example.org"),
                Contact(id=11, company_id="ok", email="person@local.example.org"),
                Contact(id=12, company_id="optout", email="unsub@local.example.org"),
                Suppression(email="unsub@local.example.org"),
                SenderAccount(
                    id=1,
                    name="A & B",
                    email="sender@example.test",
                    smtp_host="smtp.invalid",
                    smtp_password_encrypted="do-not-serialize",
                    send_timezone="America/New_York",
                    send_windows_json='[{"start":"11:10","end":"17:30"}]',
                ),
                SendRecord(
                    company_id="dummy",
                    contact_id=2,
                    sender_account_id=1,
                    sender_email="sender@example.test",
                    recipient_email="recipient@example.test",
                    subject="sample",
                ),
                AppSetting(key="queue_paused", value="TRUE"),
                AppSetting(
                    key="email_signature_config", value='{"sender_name":"Q & A"}'
                ),
                EmailTemplate(
                    id=3,
                    name="Private",
                    template_type="signature",
                    subject="signature",
                    body_html="<p>{{ sender_name }}</p>",
                ),
                EmailTemplate(
                    id=4,
                    name="Hidden",
                    is_active=False,
                    subject="old",
                    body_html="inactive",
                ),
                EmailTemplate(
                    id=5, name="Restricted", subject="Hi", body_html="{{ region }}"
                ),
                EmailTemplate(
                    id=6,
                    name="Paintmaster Dealer",
                    subject="Hi",
                    body_html="{{ company }}",
                ),
                TemplateRotationPolicy(
                    template_id=1, priority=8, scope="manual_only", is_enabled=False
                ),
                TemplateRotationPolicy(
                    template_id=5, priority=7, scope="general", is_enabled=True
                ),
            ]
        )
        s.commit()


def check(mode):
    from starlette.testclient import TestClient
    from app.entry import app, core
    from app.mail_store import database, dispatch_lock
    from unittest.mock import patch

    data = dict(
        name="New",
        subject="Hi {{ first_name }}",
        body_html="My <b>text</b>",
        cc_enabled="true",
        cc_emails="c@example.test",
        target_types="A, A, B",
    )
    with TestClient(app) as client, closing(sqlite3.connect(database())) as db:

        def active():
            return client.get("/health").json()["core"]

        def activate():
            client.portal.call(core.activate)
            assert active()

        def post(path, form):
            r = client.post(path, data=form, follow_redirects=False)
            assert r.status_code == 303, r.text
            return unquote(r.headers["location"])

        def version(key):
            stamp = db.execute(
                "SELECT created_at FROM email_templates WHERE template_id=?", (key,)
            ).fetchone()[0]
            return datetime.fromisoformat(stamp).isoformat()

        assert not active()
        if mode == "progress":
            from app.models import EmailDraft, QueueHandoffRun
            from app.db import engine
            from sqlmodel import Session
            stamp = datetime(2026, 1, 4, 9, 35, 0, 54321)
            with Session(engine) as session:
                session.add(EmailDraft(company_id="ok", contact_id=11, subject="safe",
                                       body_html="<p>Sample</p>", status="pending_review"))
                for ident in ("b", "a"):
                    session.add(QueueHandoffRun(id=ident, status="failed", created_at=stamp,
                        updated_at=stamp, total_count=12, queued_count=4, excluded_count=1,
                        cursor=5, batch_size=5, approval_snapshot="private" * 10000,
                        last_error="暂停核实"))
                session.commit()
            url = "/queue/handoff/status"
            progress = client.get(url)
            assert progress.json() == dict(id="b", status="failed", total=12, cursor=5, queued=4,
                excluded=1, batch_size=5, last_error="暂停核实", updated_at=stamp.isoformat())
            preview = client.get("/drafts/1/preview")
            assert preview.text == "<p>Sample</p>"
            assert "sandbox" in preview.headers["content-security-policy"]
            assert not active()
            # Simulate a newly detected interrupted attempt. Never expose a
            # stale idle result or re-submit an unknown delivery.
            db.execute("UPDATE email_drafts SET status='sending' WHERE draft_id=1")
            db.commit()
            assert client.get(url).content == progress.content and active()
            assert db.execute("SELECT status FROM email_drafts WHERE draft_id=1").fetchone() == ("send_unknown",)
            db.execute("UPDATE queue_handoff_runs SET cursor=7, queued_count=6 WHERE handoff_id='b'")
            db.commit()
            changed = client.get(url)
            assert changed.json() == dict(progress.json(), cursor=7, queued=6)
            assert "no-store" in changed.headers["cache-control"]
            full = client.get("/drafts/1/preview")
            assert (full.content, full.headers["content-security-policy"]) == (
                preview.content, preview.headers["content-security-policy"])
            return
        if mode == "plan":
            endpoint = "/api/planner/run"

            def preview():
                outputs = []
                for kwargs in (
                    {"data": {"customer_library": "dealer", "limit": "1"}},
                    {"files": {"customer_library": (None, "dealer")}},
                    {"data": {"customer_library": "terminal"}},
                    {"data": {"customer_library": "wrong"}},
                ):
                    response = client.post(endpoint, **kwargs)
                    data = response.json()
                    data.pop("generated_at", None)
                    outputs.append([response.status_code, data])
                return outputs

            before = list(db.iterdump())
            cold = preview()
            assert [s[0] for s in cold] == [200, 200, 200, 422]
            assert cold[0][1]["planned"][0]["contact_id"] == 11, cold
            assert {r["reason"] for r in cold[0][1]["excluded"]} == {
                "no_go_company",
                "primary_recipient_suppressed",
            }
            assert not active()
            assert list(db.iterdump()) == before
            assert not set(sys.modules) & {
                "sqlalchemy", "sqlmodel", "app.models",
                "fastapi",
                "app.main",
                "app.scheduler",
                "app.services.queue",
                "app.services.mailer",
                "app.services.importer",
            }
            activate()
            assert preview() == cold
            return
        if mode == "read":
            paths = ["/templates?message=%3Cunsafe%3E", "/settings", "/planner"] + [
                f"/templates/{k}/preview" for k in (1, 3, 4, 999)
            ]
            paths.extend(("/compliance?message=%3Cunsafe%3E", "/rules?message=%3Cunsafe%3E", "/senders?message=%3Cunsafe%3E", "/queue/handoff/status", "/drafts/0/preview"))
            prior = list(db.iterdump())
            responses = [client.get(p) for p in paths]
            assert [r.status_code for r in responses] == [
                200,
                200,
                200,
                200,
                404,
                404,
                404,
                200,
                200,
                200,
                200,
                404,
            ]
            assert "do-not-serialize" not in responses[-3].text
            assert all(r.headers["cache-control"] == "no-store" for r in responses)
            assert "do-not-serialize" not in responses[1].text
            assert "发送记录占用 1/30" in responses[1].text
            assert "&lt;unsafe&gt;" in responses[0].text
            assert "Q &amp; A" in responses[1].text
            assert not active() and list(db.iterdump()) == prior
            assert not set(sys.modules) & {
                "sqlalchemy",
                "app.main",
                "fastapi",
                "app.scheduler",
                "app.services.queue",
                "app.services.batch_planner",
                "app.services.mailer",
            }
            activate()
            for p, r in zip(paths, responses):
                full = client.get(p)
                assert (r.status_code, r.content) == (full.status_code, full.content), p
            return
        if mode == "fallback":
            db.execute(
                "CREATE TRIGGER custom AFTER INSERT ON email_templates BEGIN SELECT 1; END"
            )
            db.commit()
            assert "saved" in post("/templates", data) and active()
            assert client.post("/templates", data={"name": "bad"}).status_code == 422
            assert db.execute(
                "SELECT count(*) FROM email_templates WHERE name='New'"
            ).fetchone() == (1,)
            return
        if mode == "uncertain":
            from sqlmodel import Session

            original = Session.commit

            def fail_after_commit(self):
                original(self)
                raise RuntimeError("simulated interruption")

            with patch.object(Session, "commit", fail_after_commit):
                try:
                    post("/templates", data)
                except RuntimeError as e:
                    assert "simulated interruption" in str(e)
                else:
                    raise AssertionError("commit failure swallowed")
            assert db.execute(
                "SELECT count(*) FROM email_templates WHERE name='New'"
            ).fetchone() == (1,)
            assert not active()
            return
        edit = dict(data, source_created_at=version(1), is_active="true")
        path = "/templates/1/settings"
        if mode == "concurrent":
            with dispatch_lock(database()):
                try:
                    post(path, edit)
                except RuntimeError as e:
                    assert "owns this database" in str(e)
                else:
                    raise AssertionError("owner lock ignored")
            with ThreadPoolExecutor(max_workers=5) as pool:
                replies = list(pool.map(lambda _: post(path, edit), range(5)))
            assert sum("Previous ID=1" in r for r in replies) == 1, replies
            assert sum("changed or unavailable" in r for r in replies) == 4
            assert not active()
            return
        if mode == "hot":
            activate()
        assert (
            client.post(
                "/templates", data=data, headers={"origin": "https://invalid.test"}
            ).status_code
            == 403
        )
        messages = [
            post("/templates", dict(data, template_type="signature")),
            post("/templates", dict(data, subject="{{ unknown_field }}")),
            post(path, edit),
            post(path, edit),
            post("/templates", data),
        ]
        assert "Previous ID=1" in messages[2] and "unavailable" in messages[3]
        assert active() == (mode == "hot")
        if mode == "write":
            assert not set(sys.modules) & {
                "app.main",
                "fastapi",
                "app.scheduler",
                "app.services.queue",
                "app.services.batch_planner",
                "app.services.mailer",
            }
        rows = list(
            db.execute("""SELECT template_id,name,subject,body_html,body_text,cc_enabled,cc_emails,
            target_types,is_active FROM email_templates ORDER BY template_id""")
        )
        # Saving a version must not write unrelated policies. Dispatch performs
        # the global backfill on its own first activation in both processes.
        if mode == "write":
            assert not db.execute(
                "SELECT 1 FROM template_rotation_policies WHERE template_id=6"
            ).fetchone()
            assert db.execute(
                "SELECT scope,is_enabled,priority FROM template_rotation_policies WHERE template_id=8"
            ).fetchone() == ("manual_only", 0, 8)
        activate()
        policies = list(
            db.execute("""SELECT template_id,scope,match_keywords,is_enabled,priority
            FROM template_rotation_policies ORDER BY template_id""")
        )
        assert len(rows) == 8 and policies[-1] == (8, "manual_only", None, 0, 8)
        assert not db.execute("SELECT 1 FROM email_drafts").fetchone()
        print(json.dumps([messages, rows, policies]))


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Assertions required")
    if sys.argv[1] == "seed":
        seed()
    else:
        check(sys.argv[1])
