"""5.05 regressions: temporary SQLite, synthetic contacts, fake SMTP only.
Run from the repository root:
    python -m unittest discover -s scripts -p test_queue_safety.py -v
No application startup, live scheduler, real mailbox, or production database is used.
"""
import json
import socket
import sqlite3
import subprocess
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.config import Settings

# Patch settings BEFORE importing app.db/main; never read a workspace .env.
_MODULE_TMP = tempfile.TemporaryDirectory(prefix="workbench-505-tests-")
_SETTINGS = Settings(
    _env_file=None, database_url="sqlite://",
    workbench_data_dir=_MODULE_TMP.name, dry_run_email=False,
    bd_database_sqlite_path=None, bd_database_json_path=None,
    linkedin_master_sqlite_path=str(Path(_MODULE_TMP.name) / "unused.sqlite"),
    bounce_scan_enabled=False, enable_open_tracking=False,
)
_SETTINGS_PATCH = patch("app.config.get_settings", return_value=_SETTINGS)
_SETTINGS_PATCH.start()
from sqlmodel import SQLModel, Session, create_engine, select
from app import main
from app.models import Company, Contact, EmailDraft, EmailEvent, SenderAccount, Suppression
from app.services import queue, mailer
from app.time_utils import utc_now


def tearDownModule():
    _SETTINGS_PATCH.stop()
    _MODULE_TMP.cleanup()


class FollowupCadenceTests(unittest.TestCase):
    def setUp(self):
        from app.models import EmailTemplate
        from sqlalchemy.pool import QueuePool
        dry_run = patch.object(_SETTINGS, "dry_run_email", True)
        dry_run.start()
        self.addCleanup(dry_run.stop)
        # Independent sessions can commit between selection and rendering.
        self.engine = create_engine(f"sqlite:///file:followup-{id(self)}?mode=memory&cache=shared&uri=true",
                                    poolclass=QueuePool)
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)
        with Session(self.engine) as session:
            template = EmailTemplate(name="Fixture", template_type="follow_up",
                                     subject="Review", body_html="<p>Follow up</p>")
            session.add(template)
            session.commit()
            self.template_id = template.id
            main.update_followup_cadence(True, template.id, "A,B,C", session)

    def add_due_company(self, session, key, *, status="contacted", blacklisted=False, priority="A"):
        from app.models import SendRecord
        company = Company(id=key, name=key, status=status, is_blacklisted=blacklisted, priority=priority)
        session.add(company)
        contact = Contact(company_id=key, email=f"person@{key}.example.test")
        session.add(contact)
        session.flush()
        session.add(SendRecord(company_id=key, contact_id=contact.id, recipient_email=contact.email,
                               sender_email="fixture@example.test", subject="Initial",
                               sent_at=utc_now() - timedelta(days=3)))

    def test_recent_history_scan_does_not_load_bodies_or_query_each_company(self):
        from sqlalchemy import event, update
        from app.models import SendRecord

        with Session(self.engine) as session:
            for i in range(20):
                self.add_due_company(session, f"recent-{i}")
            session.flush()
            session.exec(update(SendRecord).values(sent_at=utc_now(), body_html="Old body"))
            session.commit()
            reads = []

            def count_reads(conn, cursor, sql, *args):
                if sql.lstrip().upper().startswith("SELECT"):
                    reads.append(sql)

            event.listen(self.engine, "before_cursor_execute", count_reads)
            self.assertEqual(queue.scan_followups(session), {"followup_drafts": 0})
            self.assertLess(len(reads), 10)
            self.assertNotIn("activity_records.body_html", " ".join(reads))

    def test_priority_filter_and_order_ignore_case_without_rewriting_company(self):
        from app.services.followup_cadence import generate_dual_counter_followups
        with Session(self.engine) as session:
            self.add_due_company(session, "first", priority=" a ")
            self.add_due_company(session, "second", priority="B")
            self.add_due_company(session, "other", priority="C")
            session.commit()
            result = generate_dual_counter_followups(session, template_id=self.template_id,
                                                     priorities="b,a", limit=1)
            self.assertEqual(result["eligible"], 2)
            self.assertEqual(session.exec(select(EmailDraft.company_id)).one(), "first")
            self.assertEqual(session.get(Company, "first").priority, " a ")

    def test_scan_preserves_concurrent_reply_no_go_and_manual_followup(self):
        from app.services import followup_cadence as cadence
        with Session(self.engine) as session:
            self.add_due_company(session, "answered")
            self.add_due_company(session, "blocked")
            self.add_due_company(session, "manual", status="follow_up_due")
            self.add_due_company(session, "other", priority="B")
            contact_id = session.exec(select(Contact.id).where(Contact.company_id == "answered")).one()
            sent = EmailDraft(company_id="answered", contact_id=contact_id, subject="Initial",
                              body_html="<p>Initial</p>", status="sent")
            session.add(sent)
            session.commit()
            sent_id = sent.id

        original = cadence.signature_source
        changed = False

        def change_before_render(session):
            nonlocal changed
            if not changed:
                changed = True
                with Session(self.engine) as writer:
                    main.mark_replied(sent_id, writer)
                    main.import_no_go_companies(writer, ["blocked"], "synthetic.csv")
                    main.generate_followup_batch(self.template_id, 1, "A", writer)
            return original(session)

        with Session(self.engine) as scanner, patch.object(cadence, "signature_source", change_before_render):
            self.assertEqual(queue.scan_followups(scanner), {"followup_drafts": 1})
            self.assertEqual(scanner.get(Company, "answered").status, "replied")
            self.assertEqual(scanner.get(Company, "blocked").status, "blacklisted")
            pending = scanner.exec(select(EmailDraft.company_id).where(EmailDraft.status == "pending_review"))
            self.assertCountEqual(pending.all(), ["manual", "other"])
            self.assertCountEqual(scanner.exec(select(EmailEvent.event_type)).all(),
                                  ["manual_reply"] + ["followup_dual_counter_pending_review"] * 2)

    def test_selected_template_id_is_not_reused_after_delete(self):
        from urllib.parse import unquote
        from app.models import EmailTemplate
        with Session(self.engine) as session:
            self.add_due_company(session, "eligible")
            response = main.delete_template(self.template_id, session)
            self.assertIn("1 follow-up rule(s)", unquote(response.headers["location"]))
            self.assertFalse(session.get(EmailTemplate, self.template_id).is_active)
            other = EmailTemplate(name="Other", template_type="follow_up", subject="New",
                                  body_html="<p>Different</p>")
            session.add(other)
            session.commit()
            self.assertNotEqual(other.id, self.template_id)
            self.assertEqual(main.get_followup_cadence(session).template_id, self.template_id)
            self.assertEqual(queue.scan_followups(session), {"followup_drafts": 0})
            main.update_followup_cadence(True, other.id, "A", session)
            self.assertEqual(queue.scan_followups(session), {"followup_drafts": 1})
            self.assertEqual(session.exec(select(EmailDraft.template_id)).one(), other.id)

    def test_rule_can_be_disabled_if_the_selected_template_is_no_longer_available(self):
        def render(name, context):
            return main.templates.get_template(name).render(context)

        request = main.Request({"type": "http", "path": "/rules", "method": "GET", "headers": []})
        with Session(self.engine) as session, patch.object(main.templates, "TemplateResponse", side_effect=render):
            self.assertNotIn("所选跟进模板不可用", main.rules_page(request, session=session))
            main.delete_template(self.template_id, session)
            page = main.rules_page(request, session=session)
            self.assertNotRegex(page, r'<select name="template_id"[^>]*required')
            self.assertIn("所选跟进模板不可用", page)
            main.update_followup_cadence(False, None, "A", session)
            self.assertFalse(main.get_followup_cadence(session).enabled)
            for invalid in (None, self.template_id):
                main.update_followup_cadence(True, invalid, "B", session)
                cadence = main.get_followup_cadence(session)
                self.assertFalse(cadence.enabled)
                self.assertEqual(cadence.priorities, ("A",))

    def test_followups_preserve_no_go_and_skip_active_suppressions_before_limit(self):
        from app.services.followup_cadence import generate_dual_counter_followups
        with Session(self.engine) as session:
            self.add_due_company(session, "alias", status="NO-GO")
            self.add_due_company(session, "blocked", status="suppressed")
            self.add_due_company(session, "flag", blacklisted=True)
            self.add_due_company(session, "exact")
            self.add_due_company(session, "domain")
            self.add_due_company(session, "expired", priority="C")
            session.add(Suppression(email="@DOMAIN.example.test", expires_at=utc_now() + timedelta(days=1)))
            session.add(Suppression(email="person@expired.example.test", expires_at=utc_now() - timedelta(days=1)))
            main.add_suppression("PERSON@exact.example.test", "unsubscribe", session)
            before = {c.id: (c.status, c.next_follow_up_at) for c in session.exec(select(Company)).all()
                      if c.id != "expired"}
            result = generate_dual_counter_followups(session, template_id=self.template_id,
                                                     priorities="A,B,C", limit=1)
            self.assertEqual(result, {"eligible": 1, "followup_drafts": 1, "limit": 1})
        with Session(self.engine) as session:
            self.assertEqual(queue.scan_followups(session), {"followup_drafts": 0})
            draft = session.exec(select(EmailDraft)).one()
            self.assertEqual((draft.company_id, draft.status), ("expired", "pending_review"))
            self.assertEqual(before, {c.id: (c.status, c.next_follow_up_at)
                                      for c in session.exec(select(Company)).all() if c.id != "expired"})


class RecentThreadTests(unittest.TestCase):
    def test_exact_recipient_within_sender_and_elapsed_24_hours(self):
        from sqlalchemy import event
        from app.models import SendRecord

        now = datetime(2026, 10, 25, 1, 30, tzinfo=timezone.utc)
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        SQLModel.metadata.create_all(engine)
        with Session(engine) as session:
            def add(i, address, hours=1, *, sender=1, status="sent", subject="Same thread"):
                session.add(SendRecord(id=i, sender_account_id=sender, company_id="A", contact_id=1,
                                       sender_email="fixture@example.org", recipient_email=address,
                                       subject=subject, sent_at=now - timedelta(hours=hours),
                                       smtp_status=status, body_html=f"Body {i}"))

            email = "straße@team.example.org"
            add(1, email, 24)
            add(2, "strasse@team.example.org")
            add(3, "  STRAßE@team.example.org ")
            add(4, email, 25)
            add(5, email, sender=2)
            add(6, email, status="failed")
            add(7, email, subject="Other")
            add(8, "ZOE\u0308@xn--bcher-kva.example.org")
            session.commit()
        reads = []

        @event.listens_for(engine, "before_cursor_execute")
        def log_read(conn, cursor, sql, *args):
            reads.append(sql)

        with Session(engine) as session, patch.object(queue, "utc_now", return_value=now):
            matches = queue.recent_duplicate_thread_send_records(session, 1, email, " SAME  thread ")
            first_reads = list(reads)
            other = queue.recent_duplicate_thread_send_records(session, 1, "zoë@bücher.example.org", "Same thread")
        self.assertEqual([(r.id, r.body_html) for r in matches], [(3, "Body 3"), (1, "Body 1")])
        self.assertEqual([r.id for r in other], [8])
        self.assertLessEqual(len(first_reads), 2)
        self.assertNotIn("body_html", first_reads[0])


class SuppressionAuditTests(unittest.TestCase):
    def test_feedback_counts_distinct_trimmed_bounces_without_changing_addresses(self):
        from app.services import nogo_feedback

        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        SQLModel.metadata.create_all(engine)
        addresses = [
            "a@pair.example.org", "b@pair.example.org", " A@PAIR.example.org",
            "a@team.example.org", "b@team.example.org", "c@TEAM.example.org \t",
            "a@shared.example.org", "b@shared.example.org", "c@shared.example.org ",
        ]
        with Session(engine) as session, patch.object(nogo_feedback, "SHARED_EMAIL_DOMAINS", {"shared.example.org"}):
            session.add_all(Suppression(email=email, reason="hard_bounce") for email in addresses)
            session.add_all([
                Suppression(email="expired@pair.example.org", reason="soft_bounce", expires_at=utc_now() - timedelta(days=1)),
                Suppression(email="optout@pair.example.org", reason="unsubscribe"),
            ])
            session.commit()
            before = session.exec(select(Suppression.email)).all()
            feedback = nogo_feedback.build_nogo_feedback(session)
            self.assertEqual(feedback["schema"], "nogo-feedback-v1")
            rows = feedback["records"]
            self.assertCountEqual([r["email"] for r in rows if r["record_type"] == "email_suppression"], addresses)
            self.assertEqual([(r["domain"], r["suppressed_email_count"]) for r in rows
                              if r["record_type"] == "domain_nogo"], [("team.example.org", 3)])
            self.assertEqual(session.exec(select(Suppression.email)).all(), before)

    def test_offline_audit_matches_prep_rules_for_recipients_and_cc(self):
        from app.services.suppression import active_suppression_rules, email_matches_suppression_rules

        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        SQLModel.metadata.create_all(engine)
        now = datetime(2026, 10, 25, 1, 30, tzinfo=timezone.utc)
        addresses = [
            "ada@team.example.org", "lee@zone.example.org", "élise@team.example.org",
            "strasse@team.example.org", "pat@team.example.org", "lee@sub.zone.example.org",
            "expired@team.example.org", "info@bücher.example.org",
        ]
        with Session(engine) as session, patch("app.services.suppression.utc_now", return_value=now):
            session.add(Company(id="A", name="Fixture"))
            session.add_all(Contact(id=i, company_id="A", email=email) for i, email in enumerate(addresses, 1))
            session.add_all([
                Suppression(email="  ADA@team.example.org ", expires_at=now + timedelta(hours=1)),
                Suppression(email="\t@ZONE.example.org\n"),
                Suppression(email="ÉLISE@team.example.org"),
                Suppression(email="straße@team.example.org"),
                Suppression(email="expired@team.example.org", expires_at=now),
                Suppression(email="info@xn--bcher-kva.example.org"),
            ])
            session.commit()
            rules = active_suppression_rules(session.exec(select(Suppression)).all(), now)
            for i, email in enumerate(addresses, 1):
                with self.subTest(email=email):
                    draft = EmailDraft(company_id="A", contact_id=i, cc_emails=email,
                                       subject="Fixture", body_html="<p>Fixture</p>")
                    blocked = email_matches_suppression_rules(rules, email)
                    issues = queue.audit_draft(session, draft, check_deliverability=False)
                    self.assertEqual(issues, [
                        f"CC recipient is in suppression list: {email}",
                        f"Recipient is in suppression list: {email}",
                    ] if blocked else [])


class QueueSafetyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="queue-safety-")
        self.addCleanup(self.temp.cleanup)
        self.engine = create_engine(
            "sqlite:///" + str(Path(self.temp.name) / "synthetic.sqlite"),
            connect_args={"check_same_thread": False, "timeout": 5},
        )
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)
        self.sent_messages = []
        self.login_hook = lambda: None
        self.delivery_error = None
        self.window_check = queue._inside_sender_window
        owner = self

        class FakeSMTP:
            def __init__(self, *args, **kwargs):
                pass
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def starttls(self, **kwargs):
                pass
            def login(self, *args):
                owner.login_hook()
            def send_message(self, message):
                owner.sent_messages.append(message)
                if owner.delivery_error:
                    raise owner.delivery_error
                return {}

        for target, kwargs in (
            ("socket.socket.connect", {"side_effect": AssertionError("Network forbidden")}),
            ("subprocess.run", {"side_effect": AssertionError("External process forbidden")}),
            ("app.services.queue.validate_contact_email", {"return_value": SimpleNamespace(is_blocking=False)}),
            ("app.main.validate_contact_email", {"return_value": SimpleNamespace(is_blocking=False, normalized_email="changed@example.test")}),
            ("app.services.queue._inside_sender_window", {"return_value": True}),
            ("app.services.mailer.decrypt_secret", {"return_value": "synthetic-password"}),
            ("app.services.mailer.smtplib.SMTP", {"new": FakeSMTP}),
            ("app.services.mailer.smtplib.SMTP_SSL", {"new": FakeSMTP}),
            ("app.main.sync_power_awake", {"return_value": None}),
        ):
            p = patch(target, **kwargs)
            p.start()
            self.addCleanup(p.stop)
        with Session(self.engine) as session:
            company = Company(name="Synthetic Company", domain="example.test")
            session.add(company)
            session.flush()
            contact = Contact(company_id=company.id, email="to@example.test", full_name="Synthetic Contact")
            sender = SenderAccount(name="Synthetic Sender", email="sender@example.test",
                                   smtp_host="smtp.invalid", smtp_password_encrypted="fake")
            session.add(contact)
            session.add(sender)
            session.flush()
            draft = EmailDraft(company_id=company.id, contact_id=contact.id,
                               subject="Synthetic subject", body_html="<p>Synthetic body</p>",
                               body_text="Synthetic body", status="approved",
                               cc_emails="cc@example.test", template_snapshot="{}")
            session.add(draft)
            session.commit()
            self.draft_id, self.contact_id, self.sender_id = draft.id, contact.id, sender.id

    def test_handoff_roster_does_not_pin_approved_bodies(self):
        import gc
        with Session(self.engine) as session:
            ids, dropped = main._batch_roster_ids(session, [self.draft_id, self.draft_id, 999999])
            self.assertEqual((ids, dropped), ([self.draft_id], 1))
            gc.collect()
            self.assertFalse(any(isinstance(x, EmailDraft) for x in session.identity_map.values()))

    def test_due_selection_reads_ids_before_fresh_delivery_check(self):
        from sqlalchemy import event
        self.enqueue()
        queries = []

        @event.listens_for(self.engine, "before_cursor_execute")
        def observe(conn, cursor, statement, parameters, context, many):
            if "FROM email_drafts" in statement and "email_drafts.scheduled_at <=" in statement:
                queries.append(statement)

        self.assertEqual(self.process()["sent"], 1)
        self.assertTrue(queries)
        self.assertNotIn("body_html", queries[0])
        self.assertNotIn("body_text", queries[0])
        self.assertEqual(self.process()["sent"], 0)

    def test_batch_cost_render_cache_keeps_only_code_until_exit(self):
        from app.services import render_validation as validation
        from app.services.templates import env, text_env
        raw = "<p>{{ company }}</p>"
        with self.assertRaisesRegex(ValueError, "stop"):
            with validation.render_batch():
                first = validation.compiled(env, raw)
                self.assertIs(validation.compiled(env, raw), first)
                self.assertEqual(first.render(company="A & B"), "<p>A &amp; B</p>")
                self.assertEqual(first.render(company="C"), "<p>C</p>")
                self.assertEqual(validation.compiled(text_env, raw).render(company="A & B"), "<p>A & B</p>")
                obj = SimpleNamespace(body_html=raw)
                self.assertFalse(validation.template_references_field(obj, "region"))
                obj.body_html = "{{ region }}"
                self.assertTrue(validation.template_references_field(obj, "region"))
                cache = validation._programs.get()
                raise ValueError("stop")
        self.assertFalse(cache)
        self.assertIsNone(validation._programs.get())
        with validation.render_batch():
            self.assertIsNot(first, validation.compiled(env, raw))

    def test_batch_cost_review_preserves_roster_and_original_template(self):
        from app.models import EmailTemplate
        with Session(self.engine) as session:
            original = EmailTemplate(name="Initial", subject="Hi", body_html="<p>Initial</p>")
            override = EmailTemplate(name="Choice", subject="Hello", body_html="<p>Other</p>")
            other = SenderAccount(name="Other", email="other@example.test", smtp_host="smtp.invalid")
            session.add_all([original, override, other])
            session.flush()
            drafts = []
            contact = session.get(Contact, self.contact_id)
            for i in range(4):
                draft = EmailDraft(company_id=contact.company_id, contact_id=contact.id,
                                   subject=str(i), body_html="Initial", status="approved",
                                   template_id=original.id)
                session.add(draft)
                session.flush()
                mode = queue._delivery_mode()
                queue.store_inputs(draft, queue.approval_inputs(session, draft, contact, mode))
                drafts.append(draft)
            session.commit()
            a, b, c, d = (row.id for row in drafts)
            first, second = session.get(SenderAccount, self.sender_id), other
            ids = [d, b, 99999, c, a]
            expected = {}
            for draft, sender in [(drafts[3], first), (drafts[1], second), (drafts[0], first)]:
                approval = queue.approved_inputs(session, draft, contact, mode)
                expected[str(draft.id)] = queue.batch_inputs(session, draft, contact, approval, sender, override)
            with patch.object(queue, "QUEUE_HANDOFF_BATCH_SIZE", 3):
                run = queue.create_queue_handoff(session, ids, [first.id, second.id], override.id, "rotate")
            import json
            self.assertEqual(json.loads(run.draft_ids_json), ids)
            expected[str(c)] = queue.batch_inputs(session, drafts[2], contact,
                                                  queue.approved_inputs(session, drafts[2], contact, mode),
                                                  second, override)
            self.assertEqual(json.loads(run.approval_snapshot)["drafts"], expected)
            original.subject = "Edited after capture"
            session.commit()
        result = self.import_batch()
        self.assertEqual(result["queued"], 0)

    def test_batch_cost_domain_reserved_within_and_across_chunks(self):
        from app.models import EmailTemplate
        with Session(self.engine) as session:
            template = EmailTemplate(name="Intro", subject="Hello", body_html="<p>Hello {{ company }}</p>")
            session.add(template)
            ids = []
            for i, domain in enumerate(["one.test", "two.test", "two.test", "one.test", "three.test"]):
                company = Company(name=f"Firm {i}", domain=f"firm{i}.test")
                session.add(company)
                session.flush()
                contact = Contact(company_id=company.id, email=f"to{i}@{domain}")
                session.add(contact)
                session.flush()
                ids.append(contact.id)
            main._generate_drafts_for_contacts(session, template, ids)
            drafts = session.exec(select(EmailDraft).where(EmailDraft.contact_id.in_(ids))
                                  .order_by(EmailDraft.contact_id)).all()
            self.assertEqual(len(drafts), 5)
            run = queue.create_queue_handoff(session, [d.id for d in drafts], [self.sender_id], None, "single")
            run.batch_size = 3
            session.commit()
        with patch.object(queue, "_queued_domains", wraps=queue._queued_domains) as domains:
            self.assertEqual(self.import_batch()["queued"], 2)
            self.assertEqual(self.import_batch()["queued"], 1)
            self.assertEqual(domains.call_count, 2)
        with Session(self.engine) as session:
            states = session.exec(select(EmailDraft.status).where(EmailDraft.contact_id.in_(ids))
                                  .order_by(EmailDraft.contact_id)).all()
            self.assertEqual(states, ["queued", "queued", "pending_review", "pending_review", "queued"])

    def test_batch_cost_index_rechecks_late_unicode_block(self):
        from app.db import create_db_and_tables
        create_db_and_tables(self.engine, run_storage_migrations=False)
        self.approve()
        self.enqueue()
        self.login_hook = lambda: self.suppress("\u2002@EXAMPLE.TEST\t")
        self.process()
        self.assert_blocked()
        with Session(self.engine) as session:
            self.suppress("  STRAßE@EXAMPLE.TEST\t")
            self.assertIsNotNone(queue._active_suppression_for_email(session, "strasse@example.test"))

    def test_batch_cost_release_preserves_reader_and_ready_queue(self):
        from app import scheduler
        self.enqueue()
        with patch.object(scheduler, "engine", self.engine), patch.object(
            self.engine, "dispose", wraps=self.engine.dispose
        ) as dispose:
            with Session(self.engine) as session:
                session.get(EmailDraft, self.draft_id)
                scheduler._release_batch_memory()
                dispose.assert_not_called()
                self.assertEqual(session.get(EmailDraft, self.draft_id).status, "queued")
            scheduler._release_batch_memory()
            dispose.assert_called_once()
        self.assertEqual(self.process()["sent"], 1)
        self.assertEqual(self.process()["sent"], 0)

    def test_campaign_one_draw_survives_restart_and_transport_lag(self):
        from app.models import SendRecord
        now = datetime(2027, 1, 4, 10, tzinfo=timezone.utc)
        with Session(self.engine) as session, patch.object(queue, "utc_now", return_value=now):
            sender = session.get(SenderAccount, self.sender_id)
            sender.send_timezone = "UTC"
            session.add(SendRecord(company_id=self.draft().company_id, contact_id=self.contact_id,
                                   sender_account_id=self.sender_id, sender_email=sender.email,
                                   recipient_email="earlier@example.test", subject="Prior", sent_at=now))
            session.commit()
            with patch.object(queue.random, "randint", return_value=181) as draw:
                queue.queue_draft(session, self.draft_id, self.sender_id)
                self.assertEqual(draw.call_count, 1)
        self.engine.dispose()
        due = now + timedelta(seconds=181)
        self.assertEqual(queue._as_aware_utc(self.draft().scheduled_at), due)
        with Session(self.engine) as session:
            last = session.exec(select(SendRecord)).one()
            last.sent_at = now + timedelta(seconds=2)
            session.commit()
        with patch.object(queue, "utc_now", return_value=due) as clock, patch.object(
            queue, "sender_interval_seconds", side_effect=AssertionError("redraw")
        ):
            self.assertEqual(self.process()["sent"], 0)
            self.assertEqual(queue._as_aware_utc(self.draft().scheduled_at), due)
            from app import scheduler
            with Session(self.engine) as session, patch.object(scheduler, "utc_now", return_value=due), patch.object(
                scheduler, "get_settings", return_value=_SETTINGS
            ):
                self.assertEqual(scheduler._delay(session), 2)
            clock.return_value += timedelta(seconds=2)
            self.assertEqual(self.process()["sent"], 1)
        self.assertEqual(len(self.sent_messages), 1)

    def test_campaign_duplicate_inline_images_roundtrip(self):
        import base64
        from app.models import EmailTemplate
        blob = (Path(__file__).parents[1] / "app/static/workbench.png").read_bytes()
        uri = "data:image/png;base64," + base64.b64encode(blob).decode()
        with Session(self.engine) as session:
            template = EmailTemplate(name="Inline", subject="Image", body_html=f'<img src="{uri}">' * 2)
            session.add(template)
            session.flush()
            main._generate_drafts_for_contacts(session, template, [self.contact_id])
            draft = session.get(EmailDraft, self.draft_id)
            self.assertNotIn("base64,", draft.body_html)
            self.assertEqual(main.saved_draft_preview(draft.id, session).body.count(uri.encode()), 2)
            self.assertEqual(session.connection().exec_driver_sql("SELECT count(*) FROM draft_images").scalar(), 1)
        self.enqueue()
        self.assertEqual(self.process()["sent"], 1)
        images = [p for p in self.sent_messages[0].walk() if p.get_content_maintype() == "image"]
        self.assertEqual([p.get_payload(decode=True) for p in images], [blob])
        html = self.sent_messages[0].get_body(("html",)).get_content()
        self.assertEqual(html.count("cid:" + images[0]["Content-ID"].strip("<>")), 2)

        with Session(self.engine) as session:
            self.assertEqual(session.connection().exec_driver_sql("SELECT count(*) FROM draft_images").scalar(), 0)

    def test_campaign_corrupt_image_blocks_preview_and_dispatch(self):
        from benchmarks.campaign_dataset import sample
        with Session(self.engine) as session:
            draft = session.get(EmailDraft, self.draft_id)
            draft.body_html = sample(1, "multi").body_html
            queue.record_approval(session, draft)
            session.commit()
        self.enqueue()
        with Session(self.engine) as session:
            session.connection().exec_driver_sql("UPDATE draft_images SET payload=X'00'")
            session.commit()
            self.assertEqual(main.saved_draft_preview(self.draft_id, session).status_code, 409)
        self.process()
        self.assert_blocked()

    def test_campaign_invalid_base64_cannot_be_approved(self):
        from benchmarks.campaign_dataset import sample
        with Session(self.engine) as session:
            draft = session.get(EmailDraft, self.draft_id)
            draft.body_html = sample(1, "broken").body_html
            draft.status = "pending_review"
            with self.assertRaisesRegex(ValueError, "Invalid inline"):
                queue.record_approval(session, draft)
            self.assertEqual(draft.status, "pending_review")
            self.assertEqual(self.sent_messages, [])

    def test_campaign_large_image_through_queue(self):
        from benchmarks.campaign_dataset import sample
        item = sample(478)
        with Session(self.engine) as session:
            from app.models import EmailTemplate
            from app.services.template_editor import save_form
            save_form(session, name="Large", subject=item.subject, body_html=item.body_html)
            template = session.exec(select(EmailTemplate)).one()
            main._generate_drafts_for_contacts(session, template, [self.contact_id])
            draft = session.get(EmailDraft, self.draft_id)
            self.assertLess(len(draft.body_html), 2000)
        self.enqueue()
        self.assertEqual(self.process()["sent"], 1)
        images = [p.get_payload(decode=True) for p in self.sent_messages[0].walk()
                  if p.get_content_maintype() == "image"]
        self.assertTrue(tuple(images) == item.images)

    def enqueue(self):
        with Session(self.engine) as session:
            queue.queue_draft(session, self.draft_id, self.sender_id,
                              scheduled_at=utc_now() - timedelta(minutes=1))

    def process(self):
        with Session(self.engine) as session:
            return queue.process_due_queue(session)

    def draft(self):
        with Session(self.engine) as session:
            return session.get(EmailDraft, self.draft_id)

    def render_page(self, view):
        # Render the real page and route context without starting the ASGI
        # application, scheduler or LinkedIn library initialization.
        def render(name, context):
            return main.templates.get_template(name).render(context)

        request = main.Request({"type": "http", "path": "/", "method": "GET", "headers": []})
        with Session(self.engine) as session, patch.object(main.templates, "TemplateResponse", side_effect=render):
            return view(request, session=session)

    def suppress(self, email):
        with Session(self.engine) as session:
            session.add(Suppression(email=email, reason="synthetic test"))
            session.commit()

    def test_failed_excel_import_reports_previous_prep_is_unchanged(self):
        import asyncio
        from io import BytesIO
        from urllib.parse import unquote_plus

        with Session(self.engine) as session:
            main._set_draft_prep_contacts(session, [self.contact_id])
            upload = main.UploadFile(BytesIO(b"invalid workbook"), filename="contacts.xlsx")
            response = asyncio.run(main.import_file(upload, session=session))
            self.assertIn("Previous draft prep selections are unchanged", unquote_plus(response.headers["location"]))
            self.assertEqual(session.exec(select(main.DraftPrepItem.contact_id)).all(), [self.contact_id])

    def test_replayed_generation_cannot_restore_excluded_template_cc(self):
        from app.models import EmailTemplate

        cc = "sales@handoff.example.org"
        with Session(self.engine) as session:
            template = EmailTemplate(name="Fixed CC", subject="Hello", body_html="<p>Hi</p>",
                                     cc_enabled=True, cc_emails=cc)
            session.add(template)
            session.commit()
            template_id = template.id
            scope = main.PrepCC(contact_ids={self.contact_id})
            scope.exclude({cc})
            main._set_draft_prep_contacts(session, [self.contact_id], protected_cc=scope)
            result = main.generate_drafts_batch(template_id, [self.contact_id], session=session)
            self.assertEqual(result["stats"]["consumed_prep"], 1)
        approved = self.draft()
        self.assertEqual(approved.status, "approved")
        self.assertIsNone(approved.cc_emails)

        # The response may have been lost after commit. Both form endpoints
        # must leave the previously reviewed draft and snapshot intact.
        with Session(self.engine) as session:
            result = main.generate_drafts_batch(template_id, [self.contact_id], session=session)
            self.assertEqual(result["stats"]["skipped"], 1)
            self.assertEqual(result["stats"]["auto_approved"], 0)
            main.generate_drafts(template_id, [self.contact_id], session=session)
        self.assertEqual(self.draft().template_snapshot, approved.template_snapshot)
        self.assertIsNone(self.draft().cc_emails)

        with Session(self.engine) as session:
            main._add_draft_prep_contacts(session, [self.contact_id])
            main.generate_drafts(template_id, [self.contact_id], session=session)
        self.assertEqual(self.draft().cc_emails, cc)

    def test_generation_rechecks_preparation_inside_lock_and_keeps_remaining_rows(self):
        from contextlib import contextmanager
        from app.models import EmailTemplate

        with Session(self.engine) as session:
            contact = session.get(Contact, self.contact_id)
            peer = Contact(company_id=contact.company_id, email="peer@example.test", full_name="Peer")
            template = EmailTemplate(name="Retry", subject="Hello", body_html="<p>Hi</p>")
            session.add_all([peer, template])
            session.commit()
            ids = [self.contact_id, peer.id]
            main._set_draft_prep_contacts(session, ids)

            @contextmanager
            def after_other_request():
                # A previous request finished while this one waited for the lock.
                with queue.QUEUE_PROCESSING_LOCK:
                    with Session(self.engine) as previous:
                        main.remove_draft_prep_contact(self.contact_id, session=previous)
                    yield

            with patch.object(main, "QUEUE_PROCESSING_LOCK", after_other_request()):
                result = main.generate_drafts_batch(template.id, ids, session=session)
            self.assertEqual(result["stats"]["skipped"], 1)
            self.assertEqual(result["stats"]["consumed_prep"], 1)
            self.assertEqual(self.draft().contact_id, peer.id)

    def test_file_prep_preserves_sequence_across_batches_without_per_contact_reads(self):
        from sqlalchemy import event

        with Session(self.engine) as session:
            company_id = session.get(Contact, self.contact_id).company_id
            session.add_all([Contact(id=i, company_id=company_id, email=f"peer{i}@example.test")
                             for i in range(10, 520)])
            session.commit()
            ids = list(range(519, 9, -1))
            selects = []
            def record_read(conn, cursor, sql, params, context, many):
                if sql.lstrip().upper().startswith("SELECT"):
                    selects.append(sql)
            event.listen(self.engine, "before_cursor_execute", record_read)
            try:
                added = main._set_draft_prep_contacts(session, [*ids, 500, 9999, 10])
            finally:
                event.remove(self.engine, "before_cursor_execute", record_read)
            self.assertLess(len(selects), 10)
            self.assertEqual(added, len(ids))
            actual = session.exec(select(main.DraftPrepItem).order_by(main.DraftPrepItem.id)).all()
            self.assertEqual([item.contact_id for item in actual], ids)
            self.assertTrue(all(item.created_at for item in actual))

    def test_failed_prep_replacement_rolls_back_the_previous_selection(self):
        with Session(self.engine) as session:
            main._set_draft_prep_contacts(session, [self.contact_id])
            peer = Contact(company_id=session.get(Contact, self.contact_id).company_id, email="peer@example.test")
            session.add(peer)
            session.commit()
            with patch.object(session, "commit", side_effect=RuntimeError("commit failed")):
                with self.assertRaisesRegex(RuntimeError, "commit failed"):
                    main._set_draft_prep_contacts(session, [peer.id])
            session.rollback()
            self.assertEqual(session.exec(select(main.DraftPrepItem.contact_id)).all(), [self.contact_id])

    def test_file_prep_rechecks_exact_and_domain_suppressions_on_each_import(self):
        with Session(self.engine) as session:
            original = session.get(Contact, self.contact_id)
            peer, blocked, expired, paused = [
                Contact(company_id=original.company_id, email=email)
                for email in ("peer@example.test", "beta@blocked.test", "past@example.test", "held@example.test")
            ]
            paused.status = "paused"
            exact = Suppression(email=original.email.upper(), reason="synthetic")
            domain = Suppression(email="@BLOCKED.TEST", expires_at=utc_now() + timedelta(days=2))
            old = Suppression(email=expired.email, expires_at=utc_now() - timedelta(days=2))
            session.add_all([peer, blocked, expired, paused, exact, domain, old])
            session.commit()
            ids = [original.id, peer.id, blocked.id, expired.id, paused.id, peer.id]
            for _ in range(2):
                self.assertEqual(main._set_draft_prep_contacts(session, ids), 2)
                self.assertEqual(set(session.exec(select(main.DraftPrepItem.contact_id)).all()), {peer.id, expired.id})
                self.assertEqual(len(session.exec(select(Suppression)).all()), 3)
            session.delete(exact)
            domain.expires_at = utc_now() - timedelta(days=2)
            session.commit()
            self.assertEqual(main._set_draft_prep_contacts(session, ids), 4)
            self.assertEqual(set(session.exec(select(main.DraftPrepItem.contact_id)).all()),
                             {original.id, peer.id, blocked.id, expired.id})
            self.assertEqual(paused.status, "paused")

    def test_latest_time_queries_fetch_one_scalar_in_sql(self):
        from sqlalchemy import event

        observed = []

        def observe(conn, cursor, statement, parameters, context, executemany):
            if "ORDER BY" in statement and " DESC" in statement:
                observed.append((statement, parameters, len(cursor.description)))

        with Session(self.engine) as session:
            sender = session.get(SenderAccount, self.sender_id)
            draft = session.get(EmailDraft, self.draft_id)
            event.listen(self.engine, "after_cursor_execute", observe)
            self.addCleanup(event.remove, self.engine, "after_cursor_execute", observe)
            slot = queue._next_global_queue_slot(session, sender)
            self.assertIsNone(queue._last_sent_at(session, sender.id))
            self.assertIsNone(queue._last_native_reply_sent_at(session))
            self.assertEqual(queue._append_draft_to_sender_queue_tail(session, sender, draft, slot), slot)
        self.assertEqual(len(observed), 8)
        for statement, parameters, columns in observed:
            self.assertEqual(columns, 1, statement)
            self.assertIn("LIMIT ?", statement)
            self.assertEqual(parameters[-2:], (1, 0), statement)  # SQLite LIMIT and OFFSET

    def test_queue_tails_preserve_sender_scope_exclusions_and_day_limit(self):
        from datetime import datetime, timezone
        now = datetime(2026, 12, 11, 9, 30, tzinfo=timezone.utc)
        with Session(self.engine) as session, patch.object(queue, "utc_now", return_value=now):
            sender = session.get(SenderAccount, self.sender_id)
            sender.send_timezone = "UTC"
            sender.random_delay_min_seconds = sender.random_delay_max_seconds = 45
            other = SenderAccount(name="Other", email="other@example.test", smtp_host="smtp.invalid")
            session.add(other)
            session.flush()
            draft = session.get(EmailDraft, self.draft_id)
            draft.status = "queued"
            draft.sender_account_id = sender.id
            draft.scheduled_at = now + timedelta(minutes=3)
            for sender_id, minutes in [(sender.id, 2), (other.id, 5), (sender.id, None)]:
                session.add(EmailDraft(company_id=draft.company_id, contact_id=draft.contact_id,
                                       subject="Tail", body_html="<p>Body</p>", status="queued",
                                       sender_account_id=sender_id,
                                       scheduled_at=now + timedelta(minutes=minutes) if minutes else None))
            session.flush()
            self.assertEqual(queue._next_sender_queue_slot(session, sender), now + timedelta(minutes=3, seconds=45))
            self.assertEqual(queue._next_global_queue_slot(session, sender), now + timedelta(minutes=5, seconds=45))
            self.assertEqual(queue._append_draft_to_sender_queue_tail(session, sender, draft, now),
                             now + timedelta(minutes=2, seconds=45))
            sender.daily_limit = 2
            self.assertEqual(queue._next_global_queue_slot(session, sender), now + timedelta(days=1))

    def test_repeated_midnight_keeps_first_hour_sends_and_unresolved_attempts_in_quota(self):
        from app import time_utils
        from app.models import SendRecord

        start = datetime(2026, 11, 1, 4, tzinfo=timezone.utc)
        end = start + timedelta(hours=25)
        with Session(self.engine) as session:
            sender = session.get(SenderAccount, self.sender_id)
            sender.send_timezone = "America/Havana"
            sender.send_windows_json = queue.parse_sender_windows_text("00:01-23:59")
            sender.daily_limit = 2
            draft = session.get(EmailDraft, self.draft_id)
            draft.status = "send_unknown"
            draft.sender_account_id = sender.id
            session.add(SendRecord(company_id=draft.company_id, contact_id=draft.contact_id,
                                   sender_account_id=sender.id, sender_email=sender.email,
                                   recipient_email="prior@example.test", subject="Prior", sent_at=start))
            session.add(EmailEvent(draft_id=draft.id, event_type="send_attempt_started",
                                   occurred_at=start + timedelta(minutes=10)))
            session.commit()
            repeated = start + timedelta(hours=1, minutes=20)
            with patch.object(time_utils, "get_settings", return_value=SimpleNamespace(app_timezone=sender.send_timezone)):
                for now in (start + timedelta(minutes=20), repeated, end - timedelta(microseconds=1)):
                    self.assertEqual(queue._sender_day_bounds(sender, now), (start, end))
                    self.assertEqual(time_utils.local_day_bounds_utc(now), (start, end))
                    self.assertEqual(queue.daily_sender_counts(session, sender, now=now), (1, 1))
            self.assertEqual(queue.daily_sender_counts(session, sender, now=start - timedelta(microseconds=1)), (0, 0))
            self.assertEqual(queue.daily_sender_counts(session, sender, now=end), (0, 0))
            self.assertEqual(queue.reserve_sender_day_slot(session, sender, repeated), end + timedelta(minutes=1))

    def test_dst_windows_use_the_first_real_opening_without_moving_backwards(self):
        spring = datetime(2026, 3, 29, 0, 50, tzinfo=timezone.utc)
        autumn = datetime(2026, 10, 25, 0, 50, tzinfo=timezone.utc)
        with Session(self.engine) as session:
            sender = session.get(SenderAccount, self.sender_id)
            sender.send_timezone = "Europe/London"
            for now, windows, expected in (
                # The missing hour may remove part of a window or the whole window.
                (spring, "01:30-02:15", spring.replace(hour=1, minute=0)),
                (spring, "01:30-01:45,09:30-11:30", spring.replace(hour=8, minute=30)),
                (spring, "01:30-01:45", spring.replace(day=30, minute=30)),
                # The second 01:30 is still ahead on both sides of the rollback.
                (autumn, "01:30-01:45", autumn.replace(hour=1, minute=30)),
                (autumn.replace(hour=1, minute=10), "01:30-01:45", autumn.replace(hour=1, minute=30)),
            ):
                with self.subTest(now=now, windows=windows), patch.object(queue, "utc_now", return_value=now):
                    sender.send_windows_json = queue.parse_sender_windows_text(windows)
                    self.assertEqual(queue.next_window_start(sender), expected)
                    self.assertTrue(self.window_check(sender, expected))
                    self.assertEqual(queue._next_global_queue_slot(session, sender), expected)

    def test_dst_daily_window_respects_a_missing_opening_after_quota_reset(self):
        from app.models import SendRecord

        now = datetime(2026, 3, 28, 11, tzinfo=timezone.utc)
        with Session(self.engine) as session, patch.object(queue, "utc_now", return_value=now):
            sender = session.get(SenderAccount, self.sender_id)
            sender.send_timezone = "Europe/London"
            sender.send_windows_json = queue.parse_sender_windows_text("01:30-02:15,09:30-11:30")
            sender.daily_limit = 1
            draft = session.get(EmailDraft, self.draft_id)
            session.add(SendRecord(company_id=draft.company_id, contact_id=draft.contact_id,
                                   sender_account_id=sender.id, sender_email=sender.email,
                                   recipient_email="prior@example.test", subject="Prior", sent_at=now))
            session.flush()
            expected = datetime(2026, 3, 29, 1, tzinfo=timezone.utc)
            self.assertEqual(queue.next_daily_window_start(sender, now), expected)
            self.assertEqual(queue._next_global_queue_slot(session, sender), expected)
            self.assertTrue(self.window_check(sender, expected))

    def test_newer_unresolved_attempt_still_controls_last_global_and_native_times(self):
        from app.models import SendRecord
        now = utc_now()
        with Session(self.engine) as session:
            draft = session.get(EmailDraft, self.draft_id)
            draft.status = "send_unknown"
            draft.sender_account_id = self.sender_id
            draft.template_snapshot = '{"delivery_mode":"feishu_native_reply"}'
            for minutes in (1, 3):
                session.add(SendRecord(company_id=draft.company_id, contact_id=draft.contact_id,
                                       sender_account_id=self.sender_id, sender_email="sender@example.test",
                                       recipient_email="to@example.test", subject="Past delivery",
                                       sent_at=now - timedelta(minutes=minutes)))
            session.add(EmailEvent(draft_id=draft.id, event_type="send_attempt_started", occurred_at=now))
            session.flush()
            self.assertEqual(queue._last_sent_at(session, self.sender_id), now - timedelta(minutes=1))
            self.assertEqual(queue._last_global_sent_at(session), now)
            self.assertEqual(queue._last_native_reply_sent_at(session), now)

    def test_normal_frozen_queue_sends_once(self):
        self.enqueue()
        self.assertEqual(self.process()["sent"], 1)
        self.assertEqual(self.process()["processed"], 0)
        self.assertEqual(len(self.sent_messages), 1)
        self.assertEqual(self.sent_messages[0]["To"], "to@example.test")

    def test_empty_explicit_selection_never_processes_unrelated_queue(self):
        self.enqueue()
        with Session(self.engine) as session:
            self.assertEqual(queue.process_due_queue(session, draft_ids=[])["processed"], 0)
            self.assertEqual(self.sent_messages, [])
            self.assertEqual(queue.process_due_queue(session, draft_ids=[self.draft_id])["sent"], 1)

    def test_offset_schedule_survives_restart_as_utc(self):
        due = datetime(2026, 2, 16, 10, tzinfo=timezone(timedelta(hours=-5)))
        with Session(self.engine) as session:
            queue.queue_draft(session, self.draft_id, self.sender_id, scheduled_at=due)
        self.engine.dispose()
        with patch.object(queue, "utc_now", return_value=due.astimezone(timezone.utc) - timedelta(seconds=1)) as clock:
            self.assertEqual(self.process()["processed"], 0)
            clock.return_value += timedelta(seconds=1)
            self.assertEqual(self.process()["sent"], 1)
        self.assertEqual(len(self.sent_messages), 1)

    def test_unscheduled_queue_does_not_stay_running_forever_after_restart(self):
        self.enqueue()
        self.change(scheduled_at=None)
        self.engine.dispose()
        with Session(self.engine) as session:
            main._clear_startup_workspace(session)
            session.commit()
            self.assertFalse(main.reconcile_queue_state(session)["has_queue"])
        self.assertEqual(self.process()["processed"], 0)
        self.assert_blocked()

    def test_future_reschedule_during_an_earlier_send_is_respected(self):
        second_id = self.two_chunk_handoff()
        self.import_batch()
        self.import_batch()
        now = datetime(2026, 3, 10, 11, tzinfo=timezone.utc)
        new_time = now + timedelta(days=7)
        with Session(self.engine) as session:
            session.get(EmailDraft, self.draft_id).scheduled_at = now - timedelta(minutes=2)
            session.get(EmailDraft, second_id).scheduled_at = now - timedelta(minutes=1)
            session.commit()

        def reschedule_other():
            with Session(self.engine) as session:
                session.get(EmailDraft, second_id).scheduled_at = new_time
                session.commit()

        self.login_hook = reschedule_other
        with patch.object(queue, "utc_now", return_value=now):
            result = self.process()
            self.assertEqual((result["sent"], result["processed"]), (1, 1))
        with Session(self.engine) as session:
            second = session.get(EmailDraft, second_id)
            self.assertEqual(second.status, "queued")
            self.assertEqual(queue._as_aware_utc(second.scheduled_at), new_time)

    def test_daily_limit_deferral_never_advances_future_schedules(self):
        from app.models import SendRecord
        second_id = self.two_chunk_handoff()
        self.import_batch()
        self.import_batch()
        now = datetime(2026, 3, 10, 11, tzinfo=timezone.utc)
        next_week = now + timedelta(days=7)
        with Session(self.engine) as session:
            sender = session.get(SenderAccount, self.sender_id)
            sender.send_timezone = "UTC"
            sender.daily_limit = 1
            first = session.get(EmailDraft, self.draft_id)
            first.scheduled_at = now
            session.get(EmailDraft, second_id).scheduled_at = next_week
            session.add(SendRecord(company_id=first.company_id, contact_id=self.contact_id,
                                   sender_account_id=sender.id, sender_email=sender.email,
                                   recipient_email="prior@example.test", subject="Prior",
                                   sent_at=now - timedelta(hours=1)))
            session.commit()
        with patch.object(queue, "utc_now", return_value=now):
            result = self.process()
        with Session(self.engine) as session:
            self.assertEqual(queue._as_aware_utc(session.get(EmailDraft, second_id).scheduled_at), next_week)
            self.assertEqual(result["deferred"], 1)
            self.assertEqual(self.sent_messages, [])

    def test_inactive_sender_between_chunks_leaves_review_reason(self):
        second_id = self.two_chunk_handoff()
        self.assertEqual(self.import_batch()["queued"], 1)
        with Session(self.engine) as session:
            session.get(SenderAccount, self.sender_id).is_active = False
            session.commit()
        self.engine.dispose()
        self.assertEqual(self.import_batch()["excluded"], 1)
        with Session(self.engine) as session:
            second = session.get(EmailDraft, second_id)
            self.assertEqual(second.status, "pending_review")
            self.assertIn("sender", second.error_message.lower())

    def test_window_closing_during_login_defers_until_next_window(self):
        start = datetime(2026, 2, 16, 17, 29, 59, tzinfo=timezone.utc)
        with Session(self.engine) as session:
            sender = session.get(SenderAccount, self.sender_id)
            sender.send_timezone = "UTC"
            sender.daily_limit = 1
            session.commit()
            queue.queue_draft(session, self.draft_id, self.sender_id, scheduled_at=start)
        with patch.object(queue, "utc_now", return_value=start) as clock, \
                patch.object(queue, "_inside_sender_window", self.window_check):
            self.login_hook = lambda: setattr(clock, "return_value", start + timedelta(seconds=2))
            self.assertEqual(self.process()["deferred"], 1)
            self.assertEqual(self.sent_messages, [])
            tomorrow = datetime(2026, 2, 17, 9, 30, tzinfo=timezone.utc)
            self.assertEqual(self.draft().status, "queued")
            self.assertEqual(queue._as_aware_utc(self.draft().scheduled_at), tomorrow)
            self.login_hook = lambda: None
            clock.return_value = tomorrow
            self.assertEqual(self.process()["sent"], 1)
            self.assertEqual(len(self.sent_messages), 1)

    def test_reduced_daily_limit_during_login_stops_delivery(self):
        from app.models import SendRecord
        now = datetime(2026, 2, 16, 12, tzinfo=timezone.utc)
        with Session(self.engine) as session:
            sender = session.get(SenderAccount, self.sender_id)
            sender.send_timezone = "UTC"
            sender.daily_limit = 2
            session.add(SendRecord(company_id=self.draft().company_id, contact_id=self.contact_id,
                                   sender_account_id=sender.id, sender_email=sender.email,
                                   recipient_email="other@example.test", subject="Earlier",
                                   sent_at=now - timedelta(hours=1)))
            session.commit()
            queue.queue_draft(session, self.draft_id, self.sender_id, scheduled_at=now)

        def reduce_limit():
            with Session(self.engine) as session:
                main.update_sender_daily_limit(self.sender_id, 1, session=session)

        with patch.object(queue, "utc_now", return_value=now):
            self.login_hook = reduce_limit
            self.assertEqual(self.process()["deferred"], 1)
            self.assertEqual(self.sent_messages, [])
            self.assertEqual(self.draft().status, "queued")
            self.assertEqual(self.draft().scheduled_at, datetime(2026, 2, 17, 9, 30))

    def test_previously_blocked_attempt_does_not_charge_an_unresolved_draft_twice(self):
        self.enqueue()
        self.login_hook = lambda: self.change(body_html="<p>Changed at login</p>")
        self.assertEqual(self.process()["failed"], 1)
        self.assert_blocked()
        self.approve()
        self.enqueue()
        self.login_hook = lambda: None
        self.delivery_error = TimeoutError("synthetic outcome unknown")
        self.process()
        self.assertEqual(self.draft().status, "send_unknown")
        with Session(self.engine) as session:
            self.assertEqual(queue.daily_capacity_count(session, session.get(SenderAccount, self.sender_id)), 1)

    def test_delayed_resume_does_not_clear_a_newer_pause(self):
        from sqlalchemy import event
        from urllib.parse import unquote

        self.enqueue()
        with Session(self.engine) as session:
            main.pause_queue(session)
        inspect = main.reconcile_queue_state

        def pause_again(*_):
            # Same independent SQLite write as pause_queue_safely.py.
            with closing(sqlite3.connect(self.engine.url.database, timeout=0)) as writer:
                writer.execute("UPDATE app_settings SET value='true', updated_at=datetime('now') WHERE key='queue_paused'")
                writer.commit()

        def inspect_then_pause(session):
            state = inspect(session)
            try:
                pause_again()
            except sqlite3.OperationalError as exc:
                if exc.sqlite_errorcode != sqlite3.SQLITE_BUSY:
                    raise
                # Let the waiting pause commit as soon as the resume releases its write lock.
                event.listen(session, "after_commit", pause_again, once=True)
            return state

        with Session(self.engine) as session, patch.object(main, "reconcile_queue_state", side_effect=inspect_then_pause):
            response = main.resume_queue(session)
        self.assertEqual(self.sent_messages, [])
        self.assertEqual(self.draft().status, "queued")
        self.assertIn("发送队列已暂停", unquote(response.headers["location"]))
        with Session(self.engine) as session:
            self.assertTrue(main.is_queue_paused(session))
            main.resume_queue(session)
        self.assertEqual(len(self.sent_messages), 1)

    def check_pause_after_last_attempt(self, expected_status):
        from contextlib import contextmanager
        from urllib.parse import unquote

        self.enqueue()

        @contextmanager
        def after_worker():
            # The worker finished the only queued draft before releasing the gate.
            self.process()
            with queue.QUEUE_PROCESSING_LOCK:
                yield

        with Session(self.engine) as session, patch.object(main, "QUEUE_PROCESSING_LOCK", after_worker()):
            response = main.pause_queue(session)
        self.assertEqual(self.draft().status, expected_status)
        self.assertIn("当前没有待发送队列", unquote(response.headers["location"]))
        with Session(self.engine) as session:
            self.assertFalse(main.is_queue_paused(session))

    def test_pause_waiting_for_final_delivery_does_not_pause_future_work(self):
        self.check_pause_after_last_attempt("sent")

    def test_pause_waiting_for_uncertain_delivery_leaves_only_verification(self):
        self.delivery_error = TimeoutError("synthetic outcome unknown")
        self.check_pause_after_last_attempt("send_unknown")

    def test_cancel_before_processing_prevents_delivery(self):
        self.enqueue()
        with Session(self.engine) as session:
            main.cancel_queue_items(draft_ids=[self.draft_id], session=session)
        self.assertEqual(self.process()["processed"], 0)
        self.assertEqual(self.draft().status, "approved")
        self.assertEqual(self.sent_messages, [])

    def test_cancel_waits_for_active_send_and_does_not_claim_success(self):
        self.enqueue()
        in_login = threading.Event()
        release_login = threading.Event()
        cancel_attempted = threading.Event()
        real_lock = threading.Lock()

        class ObservedLock:
            def acquire(self, *args, **kwargs):
                if threading.current_thread().name == "synthetic-cancel":
                    cancel_attempted.set()
                return real_lock.acquire(*args, **kwargs)
            def release(self):
                real_lock.release()
            def __enter__(self):
                self.acquire()
                return self
            def __exit__(self, *args):
                self.release()

        gate = ObservedLock()
        def login():
            in_login.set()
            if not release_login.wait(5):
                raise AssertionError("Test synchronization timed out")
        self.login_hook = login
        def cancel():
            threading.current_thread().name = "synthetic-cancel"
            with Session(self.engine) as session:
                return main.cancel_queue_items(draft_ids=[self.draft_id], session=session)

        with patch.object(queue, "QUEUE_PROCESSING_LOCK", gate), patch.object(main, "QUEUE_PROCESSING_LOCK", gate):
            with ThreadPoolExecutor(max_workers=2) as executor:
                sending = executor.submit(self.process)
                try:
                    self.assertTrue(in_login.wait(5))
                    cancelling = executor.submit(cancel)
                    self.assertTrue(cancel_attempted.wait(5))
                    self.assertFalse(cancelling.done())
                finally:
                    release_login.set()
                self.assertEqual(sending.result(timeout=5)["sent"], 1)
                response = cancelling.result(timeout=5)
                self.assertIn("Skipped:%201", response.headers["location"])
        self.assertEqual(self.draft().status, "sent")
        self.assertEqual(len(self.sent_messages), 1)

    def test_contact_edit_rejected_while_queued(self):
        self.enqueue()
        with Session(self.engine) as session:
            main.update_draft_prep_contact(
                contact_id=self.contact_id, company="Synthetic Company",
                full_name="Changed", email="changed@example.test", position="",
                country="", region="", priority="B", session=session,
            )
        with Session(self.engine) as session:
            self.assertEqual(session.get(Contact, self.contact_id).email, "to@example.test")
        self.assertEqual(self.draft().status, "queued")

    def test_import_like_recipient_change_blocks_send(self):
        self.enqueue()
        with Session(self.engine) as session:
            contact = session.get(Contact, self.contact_id)
            contact.email = "changed@example.test"
            session.add(contact)
            session.commit()
        self.process()
        self.assertEqual(self.draft().status, "pending_review")
        self.assertEqual(self.sent_messages, [])

    def test_legacy_queue_without_frozen_address_needs_review(self):
        self.enqueue()
        with Session(self.engine) as session:
            draft = session.get(EmailDraft, self.draft_id)
            draft.template_snapshot = "{}"
            session.add(draft)
            session.commit()
        self.process()
        self.assertEqual(self.draft().status, "pending_review")
        self.assertEqual(self.sent_messages, [])

    def test_cc_suppressed_after_enqueue_blocks_without_mutating_cc(self):
        self.enqueue()
        self.suppress("cc@example.test")
        self.process()
        self.assertEqual(self.draft().status, "pending_review")
        self.assertEqual(self.draft().cc_emails, "cc@example.test")
        self.assertEqual(self.sent_messages, [])

    def test_domain_suppression_during_smtp_login_blocks_delivery(self):
        self.enqueue()
        self.login_hook = lambda: self.suppress("@example.test")
        self.process()
        self.assertEqual(self.draft().status, "pending_review")
        self.assertIsNone(self.draft().approved_at)
        self.assertEqual(self.sent_messages, [])

    def test_recipient_change_during_smtp_login_blocks_delivery(self):
        self.enqueue()
        def mutate():
            with Session(self.engine) as session:
                contact = session.get(Contact, self.contact_id)
                contact.email = "changed@example.test"
                session.add(contact)
                session.commit()
        self.login_hook = mutate
        self.process()
        self.assertEqual(self.draft().status, "pending_review")
        self.assertEqual(self.sent_messages, [])

    def test_queued_attachment_change_rejected(self):
        self.enqueue()
        attachment = Path(self.temp.name) / "synthetic.txt"
        attachment.write_text("synthetic attachment", encoding="utf-8")
        with Session(self.engine) as session:
            main.update_draft_attachments(self.draft_id, attachment_paths=str(attachment), session=session)
        self.assertIsNone(self.draft().attachment_paths)
        self.assertEqual(self.draft().status, "queued")

    def test_unknown_delivery_is_not_automatically_retried(self):
        self.enqueue()
        self.delivery_error = TimeoutError("synthetic outcome unknown")
        self.process()
        self.assertEqual(self.draft().status, "send_unknown")
        self.assertEqual(self.process()["processed"], 0)
        self.assertEqual(len(self.sent_messages), 1)

    def test_unknown_delivery_reduces_visible_remaining_capacity(self):
        with Session(self.engine) as session:
            session.get(SenderAccount, self.sender_id).daily_limit = 1
            session.commit()
        self.enqueue()
        self.delivery_error = TimeoutError("synthetic outcome unknown")
        self.process()
        with Session(self.engine) as session:
            usage = main._sender_usage(session)[0]
            self.assertEqual(usage["sent_today"], 0)
            self.assertEqual(usage["remaining"], 0)
        page = self.render_page(main.settings_page)
        self.assertIn("剩余 0", page)
        self.assertIn("待核验占用 1", page)

    def test_review_page_shows_cc_before_approval(self):
        self.change(status="pending_review", error_message="Review this draft")
        section = self.render_page(main.index).split('<form id="approve-batch-form"', 1)[1].split("</section>", 1)[0]
        self.assertIn("cc@example.test", section)

    def test_verification_uses_attempt_addresses_after_account_and_contact_change(self):
        self.enqueue()
        self.delivery_error = TimeoutError("synthetic outcome unknown")
        self.process()
        with Session(self.engine) as session:
            session.get(SenderAccount, self.sender_id).email = "later-sender@example.test"
            session.get(Contact, self.contact_id).email = "later-contact@example.test"
            session.commit()
        section = self.render_page(main.index).split("<h2>发送结果待核验</h2>", 1)[1].split("</section>", 1)[0]
        self.assertIn("sender@example.test", section)
        self.assertIn("to@example.test", section)
        self.assertIn("cc@example.test", section)
        self.assertNotIn("later-sender@example.test", section)
        self.assertNotIn("later-contact@example.test", section)

    def test_incomplete_attempt_evidence_does_not_show_current_route_as_original(self):
        self.change(status="send_unknown")
        with Session(self.engine) as session:
            session.add(EmailEvent(draft_id=self.draft_id, event_type="send_attempt_started", metadata_json="[]"))
            session.commit()
        section = self.render_page(main.index).split("<h2>发送结果待核验</h2>", 1)[1].split("</section>", 1)[0]
        self.assertIn("未记录", section)
        self.assertNotIn("to@example.test", section)

    def test_interrupted_send_becomes_verification_required_on_restart(self):
        self.enqueue()
        original = self.draft()
        self.delivery_error = SystemExit("synthetic stop before receipt")
        with self.assertRaises(SystemExit):
            self.process()
        self.assertEqual(self.draft().status, "sending")
        self.delivery_error = None
        for _ in range(2):
            self.engine.dispose()
            with Session(self.engine) as session:
                main._clear_startup_workspace(session)
                session.commit()
                self.assertEqual(main.reconcile_queue_state(session)["status"], "verification_required")
                self.assertEqual(queue.daily_capacity_count(session, session.get(SenderAccount, self.sender_id)), 1)
            self.assertEqual(self.process()["processed"], 0)
        with Session(self.engine) as session:
            event = session.exec(select(EmailEvent).where(EmailEvent.event_type == "delivery_requires_verification")).one()
            self.assertEqual(event.draft_id, self.draft_id)
        draft = self.draft()
        self.assertEqual(draft.status, "send_unknown")
        self.assertEqual((draft.template_snapshot, draft.body_html), (original.template_snapshot, original.body_html))
        self.assertEqual(len(self.sent_messages), 1)

    def test_local_record_write_failure_after_smtp_acceptance_retains_evidence(self):
        from app.models import SendRecord
        self.enqueue()
        original = self.draft()
        with self.engine.begin() as connection:
            connection.exec_driver_sql("""
                CREATE TRIGGER fail_local_record BEFORE INSERT ON activity_records
                BEGIN SELECT RAISE(ABORT, 'synthetic failed record'); END
            """)
        self.assertEqual(self.process()["failed"], 1)
        self.engine.dispose()
        self.assertEqual(self.process()["processed"], 0)
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(SendRecord)).all(), [])
            self.assertIsNone(session.get(Company, original.company_id).last_contact_at)
            event = session.exec(select(EmailEvent).where(EmailEvent.event_type == "delivery_requires_verification")).one()
            self.assertTrue(json.loads(event.metadata_json)["external_accepted"])
            self.assertEqual(queue.daily_capacity_count(session, session.get(SenderAccount, self.sender_id)), 1)
        draft = self.draft()
        self.assertEqual(draft.status, "send_unknown")
        self.assertEqual((draft.template_snapshot, draft.body_html), (original.template_snapshot, original.body_html))
        self.assertEqual(len(self.sent_messages), 1)

    def test_lost_final_commit_ack_preserves_sent_record(self):
        from app.models import SendRecord
        self.enqueue()
        with Session(self.engine) as session:
            commit = session.commit

            def lose_final_ack():
                commit()
                if self.sent_messages:
                    raise ConnectionError("synthetic loss after receipt committed")

            with patch.object(session, "commit", side_effect=lose_final_ack):
                self.assertEqual(queue.process_due_queue(session)["sent"], 1)
        self.engine.dispose()
        self.assertEqual(self.process()["processed"], 0)
        self.assertEqual(self.draft().status, "sent")
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(SendRecord)).one().draft_id, self.draft_id)
            self.assertEqual(session.exec(select(EmailEvent).where(
                EmailEvent.event_type == "delivery_requires_verification")).all(), [])
        self.assertEqual(len(self.sent_messages), 1)

    def change(self, **values):
        with Session(self.engine) as session:
            draft = session.get(EmailDraft, self.draft_id)
            for key, value in values.items():
                setattr(draft, key, value)
            session.commit()

    def assert_blocked(self):
        self.assertEqual(self.sent_messages, [])
        draft = self.draft()
        self.assertEqual(draft.status, "pending_review")
        self.assertIsNone(draft.approved_at)
        self.assertIsNone(draft.scheduled_at)
        self.assertIsNone(draft.sender_account_id)
        self.assertTrue(draft.error_message)

    def approve(self):
        with Session(self.engine) as session:
            queue.approve_draft(session, self.draft_id)

    def handoff(self):
        with Session(self.engine) as session:
            return queue.create_queue_handoff(
                session, [self.draft_id], [self.sender_id], None, "rotate"
            ).id

    def import_batch(self):
        with Session(self.engine) as session:
            return queue.process_next_queue_handoff_batch(session)

    def test_dry_scheduler_restart_live_requires_fresh_approval(self):
        from app import scheduler
        with patch.object(scheduler, "engine", self.engine), patch.object(scheduler, "sync_power_awake"):
            with patch.object(_SETTINGS, "dry_run_email", True):
                self.approve()
                self.enqueue()
                scheduler._process_queue_job()
                self.assertEqual(self.draft().status, "queued")
            self.engine.dispose()
            with Session(self.engine) as session:
                main._clear_startup_workspace(session)
                session.commit()
            scheduler._process_queue_job()
            scheduler._process_queue_job()
            self.assert_blocked()
            with self.assertRaises(ValueError):
                self.enqueue()
            self.approve()
            self.enqueue()
            scheduler._process_queue_job()
            scheduler._process_queue_job()
            self.assertEqual(len(self.sent_messages), 1)
            self.assertEqual(self.draft().status, "sent")

    def test_dry_run_manual_processing_never_calls_transport(self):
        with patch.object(_SETTINGS, "dry_run_email", True):
            self.enqueue()
            self.process()
        self.assertEqual(self.draft().status, "simulated")
        self.process()
        self.assertEqual(self.sent_messages, [])

    def test_cancelled_dry_approval_cannot_requeue_as_live(self):
        with patch.object(_SETTINGS, "dry_run_email", True):
            self.enqueue()
            with Session(self.engine) as session:
                main.cancel_queue_items(draft_ids=[self.draft_id], session=session)
        with self.assertRaises(ValueError):
            self.enqueue()
        self.assert_blocked()

    def test_cancel_does_not_approve_template_changed_while_queued(self):
        from app.models import EmailTemplate
        template_id = self.prepare_template()
        self.enqueue()
        with Session(self.engine) as session:
            session.get(EmailTemplate, template_id).body_html = "<p>Unreviewed edit</p>"
            session.commit()
            main.cancel_queue_items(draft_ids=[self.draft_id], session=session)
        self.assert_blocked()
        with self.assertRaises(ValueError):
            self.enqueue()

    def test_cancel_all_does_not_approve_changed_signature(self):
        from app.services.signatures import save_signature_config
        self.prepare_template()
        self.handoff()
        self.assertEqual(self.import_batch()["queued"], 1)
        with Session(self.engine) as session:
            save_signature_config(session, {"sender_name": "Unreviewed Name"})
            main.cancel_all_queue(session=session)
        self.assert_blocked()

    def test_cancel_retains_unchanged_selected_batch_template(self):
        from app.models import EmailTemplate
        self.prepare_template()
        with Session(self.engine) as session:
            selected = EmailTemplate(name="Selected", subject="Selection", body_html="<p>Selection</p>")
            session.add(selected)
            session.commit()
            selected_id = selected.id
            queue.create_queue_handoff(session, [self.draft_id], [self.sender_id], selected_id, "single")
        self.assertEqual(self.import_batch()["queued"], 1)
        approved_at = self.draft().approved_at
        with Session(self.engine) as session:
            main.cancel_all_queue(session=session)
        self.assertEqual(self.draft().status, "approved")
        self.assertEqual(self.draft().approved_at, approved_at)
        self.assertEqual(self.draft().template_id, selected_id)
        self.enqueue()
        self.assertEqual(self.process()["sent"], 1)
        self.assertEqual(self.sent_messages[0]["Subject"], "Selection")

    def queue_without_cancel_digest(self):
        self.prepare_template()
        self.enqueue()
        with Session(self.engine) as session:
            draft = session.get(EmailDraft, self.draft_id)
            previous = queue.delivery_inputs(draft, session.get(Contact, self.contact_id), "live",
                                             session.get(SenderAccount, self.sender_id))
            queue.store_inputs(draft, previous)
            session.commit()

    def test_existing_bound_queue_can_still_send_its_frozen_body(self):
        self.queue_without_cancel_digest()
        self.assertEqual(self.process()["sent"], 1)

    def test_existing_bound_queue_needs_review_to_restore_template_approval(self):
        self.queue_without_cancel_digest()
        with Session(self.engine) as session:
            main.cancel_all_queue(session=session)
        self.assert_blocked()

    def test_attachment_swap_during_cancel_needs_review(self):
        attachment = Path(self.temp.name) / "synthetic.txt"
        attachment.write_bytes(b"approved")
        self.change(attachment_paths=str(attachment))
        self.approve()
        self.enqueue()
        original = queue.check_queued

        def swap_after_check(*args):
            frozen = original(*args)
            attachment.write_bytes(b"new content")
            return frozen

        with Session(self.engine) as session, patch.object(queue, "check_queued", side_effect=swap_after_check):
            main.cancel_queue_items(draft_ids=[self.draft_id], session=session)
        self.assert_blocked()

    def test_mode_change_during_smtp_login_blocks_delivery(self):
        with patch.object(_SETTINGS, "dry_run_email", False):
            self.enqueue()
            self.login_hook = lambda: setattr(_SETTINGS, "dry_run_email", True)
            self.process()
            self.assert_blocked()

    def test_batch_queued_in_dry_run_cannot_import_live(self):
        with patch.object(_SETTINGS, "dry_run_email", True):
            self.handoff()
        self.engine.dispose()
        self.assertEqual(self.import_batch()["excluded"], 1)
        self.process()
        self.assert_blocked()

    def test_legacy_batch_approval_cannot_import(self):
        from app.models import QueueHandoffRun
        handoff_id = self.handoff()
        with Session(self.engine) as session:
            handoff = session.get(QueueHandoffRun, handoff_id)
            handoff.approval_snapshot = None
            session.commit()
        self.assertEqual(self.import_batch()["excluded"], 1)
        self.assert_blocked()

    def test_valid_batch_imports_and_sends_once(self):
        self.approve()
        self.handoff()
        self.assertEqual(self.import_batch()["queued"], 1)
        self.assertTrue(self.import_batch()["idle"])
        self.change(scheduled_at=utc_now() - timedelta(seconds=1))
        self.assertEqual(self.process()["sent"], 1)
        self.assertEqual(self.process()["processed"], 0)
        self.assertEqual(len(self.sent_messages), 1)

    def test_batch_cannot_follow_edited_contact(self):
        self.handoff()
        with Session(self.engine) as session:
            session.get(Contact, self.contact_id).email = "changed@example.test"
            session.commit()
        self.assertEqual(self.import_batch()["excluded"], 1)
        self.assert_blocked()

    def test_approval_cannot_follow_edited_contact(self):
        self.approve()
        with Session(self.engine) as session:
            session.get(Contact, self.contact_id).email = "changed@example.test"
            session.commit()
        with self.assertRaises(ValueError):
            self.enqueue()
        self.assert_blocked()

    def test_changed_cc_after_intake(self):
        self.enqueue()
        self.change(cc_emails="changed@example.test")
        self.process()
        self.assert_blocked()

    def test_changed_body_during_smtp_login(self):
        self.enqueue()
        self.login_hook = lambda: self.change(body_html="<p>unapproved</p>")
        self.process()
        self.assert_blocked()

    def test_shared_attachment_is_read_once_per_batch_stage(self):
        path = Path(self.temp.name) / "catalog.pdf"
        path.write_bytes(b"synthetic catalog")
        self.change(status="pending_review", attachment_paths=str(path))
        with Session(self.engine) as session:
            second = Company(name="Second", domain="second.test")
            session.add(second)
            session.flush()
            contact = Contact(company_id=second.id, email="contact@second.test")
            session.add(contact)
            session.flush()
            draft = EmailDraft(company_id=second.id, contact_id=contact.id,
                               subject="Subject", body_html="<p>Body</p>", attachment_paths=str(path))
            session.add(draft)
            session.commit()
            ids = [self.draft_id, draft.id]

        reads = []
        original = Path.open

        def counted_open(file, *args, **kwargs):
            if file == path:
                reads.append(file)
            return original(file, *args, **kwargs)

        with patch.object(Path, "open", counted_open), Session(self.engine) as session:
            self.assertEqual(queue.approve_drafts(session, ids), 2)
            self.assertEqual(len(reads), 1)
            queue.create_queue_handoff(session, ids, [self.sender_id], None, "single")
            self.assertEqual(len(reads), 2)
            self.assertEqual(self.import_batch()["queued"], 2)
            self.assertEqual(len(reads), 4)  # recheck approval, then freeze final payload
        self.assertEqual(self.sent_messages, [])

    def test_replaced_attachment_invalidates_batch_digest(self):
        import os
        from app.services.delivery_guard import _attachment_hashes

        path = Path(self.temp.name) / "catalog.pdf"
        path.write_bytes(b"old")
        before = path.stat()
        cache = {}
        old = _attachment_hashes(str(path), cache)
        replacement = path.with_suffix(".tmp")
        replacement.write_bytes(b"new")
        os.utime(replacement, ns=(before.st_atime_ns, before.st_mtime_ns))
        replacement.replace(path)
        self.assertNotEqual(_attachment_hashes(str(path), cache), old)

    def test_same_name_same_size_attachment_swap(self):
        attachment = Path(self.temp.name) / "synthetic.txt"
        attachment.write_bytes(b"old")
        self.change(attachment_paths=str(attachment))
        self.enqueue()
        attachment.write_bytes(b"new")
        self.process()
        self.assert_blocked()

    def test_attachment_swap_only_during_message_build(self):
        attachment = Path(self.temp.name) / "synthetic.txt"
        attachment.write_bytes(b"old")
        self.change(attachment_paths=str(attachment))
        self.enqueue()
        with patch.object(Path, "read_bytes", return_value=b"new"):
            self.process()
        self.assert_blocked()

    def test_native_final_check_after_source_read(self):
        from app.services import feishu_native_reply as native
        self.change(template_snapshot=json.dumps({
            "delivery_mode": native.NATIVE_REPLY_MODE, "source_message_id": "source",
        }))
        if hasattr(native, "NATIVE_REPLY_RETIRED"):
            with self.assertRaisesRegex(ValueError, "retired"):
                self.enqueue()
            self.process()
            self.assertNotEqual(self.draft().status, "queued")
            self.assertEqual(self.sent_messages, [])
            return
        self.enqueue()

        def read_source(*args):
            self.suppress("@example.test")
            return {"head_from": {"mail_address": "to@example.test"},
                    "folder_id": "INBOX", "thread_id": "thread"}

        with patch.object(native, "get_feishu_message", side_effect=read_source) as read, \
                patch.object(native, "_run_lark") as send:
            self.process()
            read.assert_called_once()
            send.assert_not_called()
        self.assert_blocked()

    def two_chunk_handoff(self, sender_ids=None, send_mode="single"):
        with Session(self.engine) as session:
            company = Company(name="Second company", domain="second.test")
            session.add(company)
            session.flush()
            contact = Contact(company_id=company.id, email="to@second.test")
            session.add(contact)
            session.flush()
            second = EmailDraft(company_id=company.id, contact_id=contact.id,
                                subject="Second", body_html="<p>Body</p>", status="approved")
            session.add(second)
            session.commit()
            second_id = second.id
            batch = queue.create_queue_handoff(session, [self.draft_id, second_id],
                                               sender_ids or [self.sender_id], None, send_mode)
            batch.batch_size = 1
            session.commit()
            return second_id

    def check_handoff_senders(self, send_mode):
        with Session(self.engine) as session:
            other = SenderAccount(name="Other", email="other@example.test", smtp_host="smtp.invalid")
            session.add(other)
            session.commit()
            other_id = other.id
        second_id = self.two_chunk_handoff([self.sender_id, other_id], send_mode)
        self.assertEqual(self.import_batch()["queued"], 1)
        self.engine.dispose()
        self.assertEqual(self.import_batch()["queued"], 1)
        with Session(self.engine) as session:
            self.assertEqual(session.get(EmailDraft, self.draft_id).sender_account_id, self.sender_id)
            self.assertEqual(session.get(EmailDraft, second_id).sender_account_id,
                             other_id if send_mode == "rotate" else self.sender_id)

    def test_direct_single_handoff_only_uses_first_sender(self):
        self.check_handoff_senders("single")

    def test_direct_rotate_handoff_resumes_with_next_sender(self):
        self.check_handoff_senders("rotate")

    def test_single_cancel_survives_restart_before_older_batch_imports_the_same_draft(self):
        from app.models import QueueHandoffRun
        with patch.object(_SETTINGS, "dry_run_email", True):
            with Session(self.engine) as session:
                main.approve(self.draft_id, session=session)
            second_id = self.two_chunk_handoff()
            with Session(self.engine) as session:
                original = json.loads(session.exec(select(QueueHandoffRun)).one().approval_snapshot)
                main.queue(self.draft_id, self.sender_id, session=session)
                self.assertEqual(self.draft().status, "queued")
                main.cancel_queue_items(draft_ids=[self.draft_id], session=session)
            self.assertEqual(self.draft().status, "approved")
            self.engine.dispose()
            with Session(self.engine) as session:
                main._clear_startup_workspace(session)
                session.commit()
            self.assertEqual(self.import_batch()["excluded"], 1)
            self.assertEqual(self.import_batch()["queued"], 1)
            with Session(self.engine) as session:
                previous = session.exec(select(QueueHandoffRun)).one()
                self.assertEqual((previous.cursor, previous.status), (2, "completed_with_exclusions"))
                self.assertEqual(json.loads(previous.approval_snapshot)["drafts"], original["drafts"])
                self.assertEqual(session.get(EmailDraft, second_id).status, "queued")
                self.assertEqual(session.get(EmailDraft, self.draft_id).status, "approved")
                queue.create_queue_handoff(session, [self.draft_id], [self.sender_id], None, "single")
            self.assertEqual(self.import_batch()["queued"], 1)
            self.assertFalse(self.sent_messages)

    def test_handoff_commit_ack_lost_resumes_at_durable_cursor(self):
        from app.models import QueueHandoffRun
        second_id = self.two_chunk_handoff()
        for cursor, expected in ((1, "running"), (2, "completed")):
            with Session(self.engine) as session:
                commit = session.commit

                def lose_commit_ack():
                    commit()
                    raise ConnectionError("synthetic loss after commit")

                with patch.object(session, "commit", side_effect=lose_commit_ack), self.assertRaises(ConnectionError):
                    queue.process_next_queue_handoff_batch(session)
            self.engine.dispose()
            with Session(self.engine) as session:
                batch = session.exec(select(QueueHandoffRun)).one()
                self.assertEqual((batch.cursor, batch.queued_count, batch.status), (cursor, cursor, expected))
        self.assertTrue(self.import_batch()["idle"])
        with Session(self.engine) as session:
            queued = session.exec(select(EmailEvent.draft_id).where(EmailEvent.event_type == "queued")).all()
            self.assertCountEqual(queued, [self.draft_id, second_id])

    def test_busy_handoff_write_retries_only_rolled_back_chunk(self):
        from app.models import QueueHandoffRun
        from sqlalchemy import event
        from sqlalchemy.exc import OperationalError

        second_id = self.two_chunk_handoff()
        self.assertEqual(self.import_batch()["queued"], 1)
        with self.engine.connect() as blocker, Session(self.engine) as session:
            blocker.exec_driver_sql("BEGIN IMMEDIATE")
            session.connection().exec_driver_sql("PRAGMA busy_timeout=1")
            event.listen(session, "after_rollback", lambda _: blocker.rollback(), once=True)
            with self.assertRaisesRegex(OperationalError, "locked"):
                queue.process_next_queue_handoff_batch(session)
        self.engine.dispose()
        with Session(self.engine) as session:
            batch = session.exec(select(QueueHandoffRun)).one()
            self.assertEqual((batch.cursor, batch.queued_count, batch.status), (1, 1, "running"))
            self.assertEqual(session.get(EmailDraft, second_id).status, "approved")
        self.assertEqual(self.import_batch()["queued"], 1)
        self.assertTrue(self.import_batch()["idle"])
        with Session(self.engine) as session:
            queued = session.exec(select(EmailEvent.draft_id).where(EmailEvent.event_type == "queued")).all()
            self.assertCountEqual(queued, [self.draft_id, second_id])

    def test_malformed_handoff_fails_without_replaying(self):
        from app.models import QueueHandoffRun
        handoff_id = self.handoff()
        with Session(self.engine) as session:
            session.get(QueueHandoffRun, handoff_id).draft_ids_json = "["
            session.commit()
        with self.assertRaises(json.JSONDecodeError):
            self.import_batch()
        self.assertTrue(self.import_batch()["idle"])
        with Session(self.engine) as session:
            batch = session.get(QueueHandoffRun, handoff_id)
            self.assertEqual((batch.cursor, batch.queued_count, batch.status), (0, 0, "failed"))
            self.assertTrue(batch.last_error)

    def test_switch_between_batch_chunks_holds_both_rows(self):
        from app.models import QueueHandoffRun
        with patch.object(_SETTINGS, "dry_run_email", True):
            second_id = self.two_chunk_handoff()
            self.assertEqual(self.import_batch()["queued"], 1)
        self.engine.dispose()
        self.assertEqual(self.import_batch()["excluded"], 1)
        self.change(scheduled_at=utc_now() - timedelta(seconds=1))
        self.process()
        self.assert_blocked()
        with Session(self.engine) as session:
            self.assertEqual(session.get(EmailDraft, second_id).status, "pending_review")
            self.assertEqual(session.exec(select(QueueHandoffRun)).one().cursor, 2)

    def test_native_route_never_falls_back_to_smtp(self):
        from app.services import feishu_native_reply as native
        self.change(template_snapshot=json.dumps({
            "delivery_mode": native.NATIVE_REPLY_MODE, "source_message_id": "source",
        }))
        if hasattr(native, "NATIVE_REPLY_RETIRED"):
            self.handoff()
            self.assertEqual(self.import_batch()["excluded"], 1)
            self.assert_blocked()
            return
        import base64
        source = {"head_from": {"mail_address": "to@example.test"},
                  "folder_id": "INBOX", "thread_id": "thread"}
        sent = {"folder_id": "SENT", "thread_id": "thread",
                "body_html": base64.urlsafe_b64encode(b"history-quote-wrapper").decode()}
        response = {"data": {"message_id": "out", "thread_id": "thread"}}
        self.enqueue()
        with patch.object(native, "get_feishu_message", side_effect=[source, sent]), \
                patch.object(native, "_run_lark", return_value=response) as send:
            self.assertEqual(self.process()["sent"], 1)
            self.assertEqual(self.process()["processed"], 0)
            send.assert_called_once()
        self.assertEqual(self.sent_messages, [])

    def native_attempt(self, response, readback=None, *, expected_status="send_unknown"):
        from app.services import feishu_native_reply as native
        if hasattr(native, "NATIVE_REPLY_RETIRED"):
            self.skipTest("Native reply transport is retired on this platform")
        self.change(template_snapshot=json.dumps({
            "delivery_mode": native.NATIVE_REPLY_MODE, "source_message_id": "synthetic-source",
        }))
        self.enqueue()
        source = {"head_from": {"mail_address": "to@example.test"}, "folder_id": "INBOX", "thread_id": "thread"}
        with patch.object(native, "get_feishu_message", return_value=source), \
                patch.object(native, "_run_lark", return_value=response) as send, \
                patch.object(native, "_read_back_message", return_value=readback):
            self.assertEqual(self.process()["failed"], 1)
            self.assertEqual(self.process()["processed"], 0)
            send.assert_called_once()
        self.assertEqual(self.sent_messages, [])
        draft = self.draft()
        self.assertEqual(draft.status, expected_status)
        return json.loads(draft.template_snapshot).get("delivery_result")

    def test_native_explicit_refusal_remains_a_failure(self):
        self.assertIsNone(self.native_attempt({"data": {"automation_send_disable_reason": "blocked"}},
                                             expected_status="failed"))
        self.assertIn("blocked", self.draft().error_message)

    def test_native_missing_response_data_is_uncertain(self):
        receipt = self.native_attempt({"data": None})
        self.assertEqual(receipt["source_message_id"], "synthetic-source")

    def test_native_malformed_readback_keeps_accepted_receipt(self):
        receipt = self.native_attempt({"data": {"message_id": "out", "thread_id": "thread"}},
                                      {"folder_id": "SENT", "thread_id": "thread", "body_html": {"bad": True}})
        self.assertTrue(receipt["external_accepted"])
        self.assertEqual(receipt["feishu_message_id"], "out")

    def test_native_cleanup_error_after_submission_is_uncertain(self):
        original = tempfile.TemporaryDirectory.__exit__

        def cleanup_error(directory, *args):
            original(directory, *args)
            raise OSError("synthetic cleanup error")

        with patch.object(tempfile.TemporaryDirectory, "__exit__", cleanup_error):
            receipt = self.native_attempt({"data": {"message_id": "out", "thread_id": "thread"}})
        self.assertEqual(receipt["feishu_message_id"], "out")

    def test_batch_template_edit_requires_review(self):
        from app.models import EmailTemplate
        with Session(self.engine) as session:
            template = EmailTemplate(name="Template", subject="Subject", body_html="<p>Text</p>")
            session.add(template)
            session.commit()
            queue.create_queue_handoff(session, [self.draft_id], [self.sender_id], template.id, "single")
            template.body_html = "<p>Edited after submission</p>"
            session.commit()
        self.assertEqual(self.import_batch()["excluded"], 1)
        self.assert_blocked()

    def test_missing_dispatch_after_manual_approval(self):
        self.approve()
        self.change(template_snapshot="{}")
        with self.assertRaises(ValueError):
            self.enqueue()
        self.assert_blocked()

    def test_simulation_mode_field_cannot_be_relabelled(self):
        with patch.object(_SETTINGS, "dry_run_email", True):
            self.enqueue()
        data = json.loads(self.draft().template_snapshot)
        data["dispatch"]["mode"] = "live"
        self.change(template_snapshot=json.dumps(data))
        self.process()
        self.assert_blocked()

    def test_valid_attachment_reaches_fake_smtp(self):
        attachment = Path(self.temp.name) / "synthetic.txt"
        attachment.write_bytes(b"approved payload")
        self.change(attachment_paths=str(attachment))
        self.approve()
        self.enqueue()
        self.assertEqual(self.process()["sent"], 1)
        parts = list(self.sent_messages[0].iter_attachments())
        self.assertEqual(len(parts), 1)
        self.assertEqual(parts[0].get_payload(decode=True), b"approved payload")

    def test_startup_reopens_database_under_literal_percent_and_hash_paths(self):
        from app.db import create_db_and_tables
        root = Path(self.temp.name)
        for folder in ("operator%20files", "operator#1"):
            with self.subTest(folder=folder):
                database = root / folder / "workbench.db"
                database.parent.mkdir()
                engine = create_engine(f"sqlite:///{database.as_posix()}")
                self.addCleanup(engine.dispose)
                create_db_and_tables(engine)
                before = set(root.iterdir())
                create_db_and_tables(engine)
                self.assertEqual(set(root.iterdir()), before)

    def test_bd_sync_reads_only_the_literal_source_database(self):
        from app.services import bd_master_sync

        root = Path(self.temp.name)
        for name, identity in (("BD list.sqlite", "neighbor"), ("BD%20list.sqlite", "literal"),
                               ("BD#1.sqlite", "hash")):
            source = create_engine(f"sqlite:///{(root / name).as_posix()}")
            self.addCleanup(source.dispose)
            SQLModel.metadata.create_all(source)
            with Session(source) as session:
                session.add(Company(id=identity, name=identity))
                session.commit()

        before = set(root.iterdir())
        for name, expected in (("BD%20list.sqlite", "literal"), ("BD#1.sqlite", "hash")):
            with self.subTest(name=name):
                with patch.object(bd_master_sync.sqlite3, "connect", wraps=sqlite3.connect) as opened:
                    data, _, _ = bd_master_sync._load_source(root / name)
                self.assertEqual([row["company_id"] for row in data["companies"].values()], [expected])
                self.assertEqual(set(root.iterdir()), before)
                with closing(sqlite3.connect(*opened.call_args.args, **opened.call_args.kwargs)) as db:
                    with self.assertRaisesRegex(sqlite3.OperationalError, "readonly"):
                        db.execute("UPDATE companies SET rating=rating WHERE 0")

    def test_nogo_seed_does_not_import_from_a_neighboring_directory(self):
        from app.services.nogo_seed_library import import_internal_nogo_seed

        root = Path(self.temp.name)
        for directory, email in (("seed dir", "neighbor@example.test"), ("seed%20dir", "literal@example.test")):
            path = root / directory / "nogo_seed_library.sqlite"
            path.parent.mkdir()
            with closing(sqlite3.connect(path)) as db:
                db.executescript("CREATE TABLE nogo_suppressions(email,reason); CREATE TABLE nogo_domains(domain,reason);")
                db.execute("INSERT INTO nogo_suppressions VALUES (?, 'fixture')", (email,))
                db.commit()
        with Session(self.engine) as session:
            import_internal_nogo_seed(session, root / "seed%20dir/nogo_seed_library.sqlite")
            self.assertEqual(session.exec(select(Suppression.email)).all(), ["literal@example.test"])

    def test_linkedin_seed_opens_literal_hash_filename(self):
        from app.services import linkedin_master_seed

        root = Path(self.temp.name)
        source = root / "source#1.sqlite"
        with closing(sqlite3.connect(source)) as db:
            db.execute("CREATE TABLE person_source_records(source_record_id, raw_name, raw_identity, "
                       "raw_location, raw_linkedin_profile, raw_json)")
            data = json.dumps({"outreach_status": linkedin_master_seed.CONNECTED_STATUS, "company_name": "Synthetic"})
            db.execute("INSERT INTO person_source_records VALUES (1, 'Fixture', '', '', '', ?)", (data,))
            db.commit()
        with patch.object(linkedin_master_seed, "_linkedin_profile", return_value="synthetic-profile"):
            result = linkedin_master_seed.build_linkedin_master_seed(source, root / "master.sqlite", company_limit=1)
        self.assertEqual(result["record_count"], 1)
        self.assertFalse((root / "source").exists())

    def test_upgrade_keeps_old_queue_and_handoff_unapproved(self):
        from app.db import create_db_and_tables
        from sqlalchemy import text
        self.handoff()
        with self.engine.begin() as conn:
            conn.execute(text("ALTER TABLE queue_handoff_runs DROP COLUMN approval_snapshot"))
        create_db_and_tables(self.engine, run_storage_migrations=False)
        self.assert_blocked()
        self.approve()
        create_db_and_tables(self.engine, run_storage_migrations=False)
        self.assertEqual(self.draft().status, "approved")
        self.assertEqual(self.import_batch()["excluded"], 1)
        self.assert_blocked()

    def test_unified_upgrade_without_handoff_table_blocks_unbound_approval(self):
        from app.db import create_db_and_tables
        from sqlalchemy import text
        with self.engine.begin() as conn:
            conn.execute(text("DROP TABLE queue_handoff_runs"))
        create_db_and_tables(self.engine, run_storage_migrations=False)
        self.assert_blocked()
        with self.assertRaises(ValueError):
            self.enqueue()
        self.approve()
        create_db_and_tables(self.engine, run_storage_migrations=False)
        self.enqueue()
        self.assertEqual(self.process()["sent"], 1)

    def test_unbound_row_imported_after_migration_requires_approval(self):
        from app.db import create_db_and_tables
        create_db_and_tables(self.engine, run_storage_migrations=False)
        self.change(status="approved", template_snapshot="{}", approved_at=None, error_message=None)
        with self.assertRaisesRegex(ValueError, "Missing approval"):
            self.enqueue()
        self.assert_blocked()

    def test_audit_pending_uses_latest_error(self):
        self.change(status="pending_review")
        with Session(self.engine) as session:
            stale = session.get(EmailDraft, self.draft_id)
            self.change(error_message="Requires manual review")
            main.audit_pending_drafts(session)
            self.assertEqual(stale.error_message, "Requires manual review")
        self.assert_blocked()

    def test_pending_audit_owns_queue_gate_during_approval(self):
        self.change(status="pending_review")
        original = queue.apply_audit_result

        def observe(session, draft):
            self.assertTrue(queue.QUEUE_PROCESSING_LOCK.locked())
            return original(session, draft)

        with Session(self.engine) as session, patch.object(queue, "apply_audit_result", side_effect=observe):
            main.audit_pending_drafts(session)
        self.assertEqual(self.draft().status, "approved")

    def test_stale_delete_cannot_remove_queued_draft(self):
        with Session(self.engine) as session:
            stale = session.get(EmailDraft, self.draft_id)
            self.assertEqual(stale.status, "approved")
            self.enqueue()
            main.bulk_delete_drafts(draft_ids=[self.draft_id], session=session)
        self.assertEqual(self.draft().status, "queued")

    def test_start_batch_locks_deduplication_and_accepts_each_id_once(self):
        original = main._dedupe_batch_drafts

        def observe(session, drafts):
            self.assertTrue(queue.QUEUE_PROCESSING_LOCK.locked())
            self.assertEqual(len(drafts), 1)
            return original(session, drafts)

        with Session(self.engine) as session, patch.object(main, "_dedupe_batch_drafts", side_effect=observe):
            main.start_send_batch(sender_ids=[self.sender_id], send_template_id="", send_mode="single",
                                  draft_ids=[self.draft_id] * 2, session=session)
        self.assertEqual(self.import_batch()["queued"], 1)

    def prepare_template(self, cc=None):
        from app.models import EmailTemplate
        with Session(self.engine) as session:
            template = EmailTemplate(name="Template", subject="Subject", body_html="<p>Text</p>",
                                     cc_enabled=bool(cc), cc_emails=cc)
            session.add(template)
            session.commit()
            template_id = template.id
        self.change(template_id=template_id)
        self.approve()
        return template_id

    def test_failed_regeneration_keeps_the_original_recipient_with_the_saved_message(self):
        from app.models import DraftPrepItem, EmailTemplate

        with patch.object(_SETTINGS, "dry_run_email", True), Session(self.engine) as session:
            self.prepare_template("cc@example.test")
            original = self.draft()
            peer = Contact(company_id=original.company_id, full_name="New Contact", email="peer@example.test")
            template = EmailTemplate(name="New", subject="For {{ contact_name }}",
                                     body_html="<p>{{ email }} - {{ position }}</p>",
                                     cc_enabled=True, cc_emails="newcc@example.test")
            session.add_all([peer, template])
            session.commit()
            main._set_draft_prep_contacts(session, [peer.id])
            stats = main.generate_drafts_batch(template.id, [peer.id], session=session)["stats"]
            self.assertEqual((stats["exceptions"], stats["consumed_prep"]), (1, 0))
            main.audit_pending_drafts(session=session)
            self.assert_blocked()
            failed = self.draft()
            self.assertIn("position", failed.error_message)
            for field in ("contact_id", "template_id", "signature_template_id", "subject", "body_html",
                          "body_text", "cc_emails", "template_snapshot"):
                self.assertEqual(getattr(failed, field), getattr(original, field), field)
            self.assertIn("Previous recipient", failed.error_message)
            preview = main.saved_draft_preview(failed.id, session=session)
            self.assertEqual(preview.body.decode(), original.body_html)
            self.assertEqual(session.exec(select(DraftPrepItem.contact_id)).all(), [peer.id])

            peer.position = "Director"
            session.commit()
            stats = main.generate_drafts_batch(template.id, [peer.id], session=session)["stats"]
            self.assertEqual((stats["auto_approved"], stats["consumed_prep"]), (1, 1))
            refreshed = self.draft()
            self.assertEqual((refreshed.contact_id, refreshed.template_id), (peer.id, template.id))
            self.assertIn(peer.email, refreshed.body_html)
            approval = json.loads(refreshed.template_snapshot)["dispatch"]
            self.assertEqual((approval["recipient"], approval["cc"]), (peer.email, [template.cc_emails]))

    def test_template_refresh_cannot_add_unapproved_cc(self):
        self.prepare_template("extra@example.test")
        with self.assertRaisesRegex(ValueError, "unapproved CC"):
            self.enqueue()
        self.assert_blocked()

    def generate_with_company_cc(self):
        from app.models import EmailTemplate
        with Session(self.engine) as session:
            company_id = session.get(Contact, self.contact_id).company_id
            session.add(Contact(company_id=company_id, full_name="General inbox", email="info@example.test"))
            template = EmailTemplate(name="Company CC", subject="Company", body_html="<p>Hello</p>", cc_enabled=True)
            session.add(template)
            session.commit()
            stats = main._generate_drafts_for_contacts(session, template, [self.contact_id])
            self.assertEqual(stats["auto_approved"], 1)
        self.assertEqual(self.draft().cc_emails, "info@example.test")

    def test_direct_refresh_keeps_approved_company_cc(self):
        self.generate_with_company_cc()
        self.enqueue()
        self.assertEqual(self.process()["sent"], 1)
        self.assertEqual(self.sent_messages[0]["Cc"], "info@example.test")

    def test_batch_refresh_keeps_approved_company_cc(self):
        self.generate_with_company_cc()
        self.handoff()
        self.assertEqual(self.import_batch()["queued"], 1)
        self.change(scheduled_at=utc_now() - timedelta(seconds=1))
        self.assertEqual(self.process()["sent"], 1)
        self.assertEqual(self.sent_messages[0]["Cc"], "info@example.test")

    def test_direct_cc_list_reaches_smtp_once_per_approved_address(self):
        self.change(cc_emails="first@example.test; second@example.test; FIRST@example.test; to@example.test")
        self.approve()
        self.enqueue()
        self.assertEqual(self.process()["sent"], 1)
        self.assertEqual([address.addr_spec for address in self.sent_messages[0]["Cc"].addresses],
                         ["first@example.test", "second@example.test"])

    def test_direct_cc_suppression_still_blocks_at_intake(self):
        self.approve()
        self.suppress("cc@example.test")
        with self.assertRaisesRegex(ValueError, "suppression"):
            self.enqueue()
        self.assert_blocked()

    def sender_specific_subject_history(self, *, matches_final):
        from app.models import EmailTemplate, SendRecord
        with Session(self.engine) as session:
            sender = session.get(SenderAccount, self.sender_id)
            contact = session.get(Contact, self.contact_id)
            template = EmailTemplate(name="Sender subject", subject="Discussion {{ sender_email }}",
                                     body_html="<p>Body</p>", template_type="follow_up")
            session.add(template)
            session.commit()
            main._generate_drafts_for_contacts(session, template, [self.contact_id])
            preview = self.draft().subject
            final = f"Discussion {sender.email}"
            self.assertNotEqual(preview, final)
            session.add(SendRecord(company_id=contact.company_id, contact_id=contact.id,
                                   sender_account_id=sender.id, sender_email=sender.email,
                                   recipient_email=contact.email, subject=final if matches_final else preview,
                                   sent_at=utc_now() - timedelta(hours=1)))
            session.commit()
            return final

    def test_direct_duplicate_check_uses_rendered_sender_subject(self):
        final = self.sender_specific_subject_history(matches_final=True)
        approved = self.draft().template_snapshot
        with self.assertRaisesRegex(ValueError, "same-thread"):
            self.enqueue()
        self.assertEqual(self.draft().status, "approved")
        self.assertEqual(self.draft().template_snapshot, approved)
        with Session(self.engine) as session:
            queued = queue.queue_draft(session, self.draft_id, self.sender_id, allow_recent_duplicate=True)
            self.assertEqual(queued.subject, final)

    def test_matching_preview_alone_is_not_a_duplicate_thread(self):
        final = self.sender_specific_subject_history(matches_final=False)
        self.enqueue()
        self.assertEqual(self.draft().subject, final)

    def test_direct_template_change_after_approval(self):
        from app.models import EmailTemplate
        template_id = self.prepare_template()
        with Session(self.engine) as session:
            session.get(EmailTemplate, template_id).body_html = "<p>Unapproved edit</p>"
            session.commit()
        with self.assertRaises(ValueError):
            self.enqueue()
        self.assert_blocked()

    def test_unchanged_template_can_render_for_sender(self):
        self.prepare_template()
        self.enqueue()
        self.assertEqual(self.process()["sent"], 1)

    def test_settings_preview_respects_disabled_signature(self):
        from app.services.signatures import save_signature_config
        with Session(self.engine) as session:
            main.save_signature_template(name="Test", body_html="<p>Preview fixture</p>",
                                         body_text="Preview fixture", session=session)
        self.assertIn("Preview fixture", self.render_page(main.settings_page))
        with Session(self.engine) as session:
            save_signature_config(session, {"enabled": False})
            preview = main.signature_preview(self.contact_id, self.sender_id, session)
            self.assertFalse(preview["enabled"])
            self.assertEqual(preview["html"], "")
        with patch.object(main, "render_signature_html", wraps=main.render_signature_html) as render:
            page = self.render_page(main.settings_page)
            render.assert_not_called()
        self.assertNotIn("Preview fixture", page)
        self.assertIn("当前签名模块未启用", page)

    def test_signature_config_read_once_per_snapshot_or_render(self):
        from sqlalchemy import event
        from app.models import EmailTemplate
        from app.services.signatures import SIGNATURE_SETTING_KEY, save_signature_config, upsert_signature_template
        template_id = self.prepare_template()
        reads = []

        def count_config(conn, cursor, statement, parameters, context, executemany):
            if statement.startswith("SELECT") and SIGNATURE_SETTING_KEY in parameters:
                reads.append(statement)

        with Session(self.engine) as session:
            save_signature_config(session, {"sender_name": "Review Sender"})
            signature = upsert_signature_template(session, "<p>{{ sender_name }}</p>")
            session.commit()
            signature_id = signature.id
            event.listen(self.engine, "before_cursor_execute", count_config)
            self.addCleanup(event.remove, self.engine, "before_cursor_execute", count_config)
            draft = queue.approve_draft(session, self.draft_id)
            self.assertEqual(len(reads), 1)
            template = session.get(EmailTemplate, template_id)
            queue.refresh_draft_from_template(session, draft, template)
            self.assertEqual(len(reads), 2)
            self.assertIn("Review Sender", draft.body_html)
            self.assertEqual(draft.signature_template_id, signature_id)
            self.assertEqual(json.loads(draft.template_snapshot)["signature_template_id"], signature_id)

    def test_roster_preserves_first_selected_company_despite_database_order(self):
        with Session(self.engine) as session:
            first = session.get(EmailDraft, self.draft_id)
            later = EmailDraft(company_id=first.company_id, contact_id=first.contact_id,
                               subject="Higher ID", body_html="<p>Body</p>", status="approved")
            session.add(later)
            session.commit()
            chosen_id = later.id
            main.start_send_batch(sender_ids=[self.sender_id], send_template_id="", send_mode="single",
                                  draft_ids=[-1, chosen_id, self.draft_id], session=session)
        self.assertEqual(self.import_batch()["queued"], 1)
        self.assert_blocked()
        self.assertIn("duplicate company", self.draft().error_message)
        with Session(self.engine) as session:
            self.assertEqual(session.get(EmailDraft, chosen_id).status, "queued")

    def test_signature_change_during_handoff_blocks_refresh(self):
        from app.services.signatures import save_signature_config
        self.prepare_template()
        self.handoff()
        with Session(self.engine) as session:
            save_signature_config(session, {"sender_name": "Another sender"})
        self.assertEqual(self.import_batch()["excluded"], 1)
        self.assert_blocked()

    def test_signature_change_between_approval_check_and_render_cannot_be_sent(self):
        from app.services.signatures import save_signature_config
        with Session(self.engine) as session:
            save_signature_config(session, {"sender_name": "Approved Name"})
        self.prepare_template()
        original = queue.render_template

        def changed_during_intake(*args, **kwargs):
            with Session(self.engine) as session:
                save_signature_config(session, {"sender_name": "Unreviewed Sender"})
            return original(*args, **kwargs)

        with patch.object(queue, "render_template", side_effect=changed_during_intake):
            self.enqueue()
        self.assertEqual(self.process()["sent"], 1)
        self.assertIn("Approved Name", self.sent_messages[0].get_body().get_content())
        self.assertNotIn("Unreviewed Sender", self.sent_messages[0].get_body().get_content())

    def test_generated_approval_cannot_cover_a_later_signature(self):
        from app.models import EmailTemplate
        from app.services.signatures import upsert_signature_template
        original = main.render_template

        def change_after_generation(*args, **kwargs):
            rendered = original(*args, **kwargs)
            with Session(self.engine) as writer:
                upsert_signature_template(writer, "<p>Later signature</p>")
                writer.commit()
            return rendered

        with Session(self.engine) as session:
            session.delete(session.get(EmailDraft, self.draft_id))
            template = EmailTemplate(name="Example", subject="Example", body_html="<p>Text</p>")
            session.add(template)
            upsert_signature_template(session, "<p>Initial signature</p>")
            session.commit()
            with patch.object(main, "render_template", side_effect=change_after_generation):
                stats = main._generate_drafts_for_contacts(session, template, [self.contact_id])
            self.assertEqual(stats["created"], 1)
            self.draft_id = session.exec(select(EmailDraft.id)).one()
        self.assertIn("Initial signature", self.draft().body_html)
        with self.assertRaises(ValueError):
            self.enqueue()
        self.assert_blocked()

    def test_followup_signature_id_matches_its_generated_body(self):
        from app.models import EmailTemplate, SendRecord
        from app.services import followup_cadence as cadence
        from app.services.signatures import upsert_signature_template
        original = cadence.render_template

        def change_before_render(*args, **kwargs):
            with Session(self.engine) as writer:
                upsert_signature_template(writer, "<p>Later signature</p>")
                writer.commit()
            return original(*args, **kwargs)

        with Session(self.engine) as session:
            draft = session.get(EmailDraft, self.draft_id)
            session.add(SendRecord(company_id=draft.company_id, contact_id=self.contact_id,
                                   sender_account_id=self.sender_id, sender_email="sender@example.test",
                                   recipient_email="to@example.test", subject="Initial",
                                   sent_at=utc_now() - timedelta(days=3)))
            session.delete(draft)
            template = EmailTemplate(name="Followup", subject="Followup", body_html="<p>Text</p>",
                                     template_type="follow_up")
            session.add(template)
            upsert_signature_template(session, "<p>Initial signature</p>")
            session.commit()
            with patch.object(cadence, "render_template", side_effect=change_before_render):
                cadence.generate_dual_counter_followups(session, template_id=template.id, priorities="B")
            followup = session.exec(select(EmailDraft)).one()
            self.assertEqual(followup.signature_template_id, json.loads(followup.template_snapshot)["signature_template_id"])
            self.assertIn(session.get(EmailTemplate, followup.signature_template_id).body_html, followup.body_html)

    def test_batch_renders_both_formats_from_verified_signature_version(self):
        from app.models import EmailTemplate, SendRecord
        from app.services.signatures import upsert_signature_template
        template_id = self.prepare_template()
        with Session(self.engine) as session:
            session.get(EmailTemplate, template_id).body_text = "Original text"
            signature = upsert_signature_template(session, "<p>Approved HTML</p>", "Approved text")
            session.commit()
            signature_id = signature.id
        self.approve()
        self.handoff()
        original = queue.render_template

        def replace_signature(*args, **kwargs):
            with Session(self.engine) as session:
                upsert_signature_template(session, "<p>Later HTML</p>", "Later text")
                session.commit()
            return original(*args, **kwargs)

        with patch.object(queue, "render_template", side_effect=replace_signature):
            self.assertEqual(self.import_batch()["queued"], 1)
        self.change(scheduled_at=utc_now() - timedelta(seconds=1))
        self.assertEqual(self.process()["sent"], 1)
        message = self.sent_messages[0]
        self.assertIn("Approved HTML", message.get_body().get_content())
        self.assertIn("Approved text", message.get_body(preferencelist=("plain",)).get_content())
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(SendRecord)).one().signature_template_id, signature_id)

    def test_queued_body_keeps_original_signature_after_settings_change(self):
        from app.services.signatures import save_signature_config
        self.prepare_template()
        self.enqueue()
        frozen = self.draft().body_html
        with Session(self.engine) as session:
            save_signature_config(session, {"sender_name": "Later Name"})
        self.assertEqual(self.process()["sent"], 1)
        self.assertEqual(self.sent_messages[0].get_body().get_content().strip(), frozen.strip())
        self.assertNotIn("发送前刷新都会使用最新签名", self.render_page(main.templates_page))


if __name__ == "__main__":
    unittest.main()
