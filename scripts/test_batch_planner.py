"""Offline checks of the integrated, read-only batch planner."""
from datetime import datetime, timedelta, timezone
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from sqlalchemy import event
from sqlmodel import Session, SQLModel, create_engine

from app.config import Settings
from app.models import Company, Contact, EmailDraft, EmailTemplate, SendRecord, Suppression, TemplateRotationPolicy


NOW = datetime(2026, 9, 20, 12, tzinfo=timezone.utc)


class PlannerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        settings = Settings(_env_file=None, database_url="sqlite://", workbench_data_dir=folder.name, dry_run_email=True)
        with patch("app.config.get_settings", return_value=settings):
            from app.services import batch_planner, queue
        cls.planner = batch_planner
        cls.queue = queue

    def setUp(self):
        self.engine = create_engine("sqlite://")
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)
        self.session = Session(self.engine)
        self.addCleanup(self.session.close)
        self.session.add_all([
            EmailTemplate(id=1, name="General", subject="Subject", body_html="<p>Test</p>"),
            TemplateRotationPolicy(template_id=1),
        ])

    def plan(self, library="dealer", limit=None):
        with patch.object(self.planner, "utc_now", return_value=NOW):
            return self.planner.build_batch_plan(self.session, customer_library=library, limit=limit)

    def test_history_skips_message_bodies_and_preserves_latest_success(self):
        for status, hours, template in [("Accepted", 24, 1), ("sent", 72, 2), ("failed", 1, 3)]:
            self.session.add(SendRecord(company_id="C", contact_id=1, sender_email="s@example.org",
                                        recipient_email=" Pat@Example.org ", smtp_status=status, template_id=template,
                                        subject="Test", body_html="<p>Offline</p>", body_text="Offline",
                                        sent_at=NOW - timedelta(hours=hours)))
        self.session.commit()

        @event.listens_for(self.engine, "before_cursor_execute")
        def record(conn, cursor, sql, params, context, many):
            for column in ("body_html", "body_text", "raw_json"):
                self.assertNotIn(column, sql.lower())

        company, recipient, templates = self.planner._latest_successes(self.session)
        self.assertEqual(company, {"C": NOW - timedelta(hours=24)})
        self.assertEqual(recipient, {"pat@example.org": company["C"]})
        self.assertEqual(templates, {"C": {1, 2}})

    def test_history_cutoffs_never_forget_used_templates(self):
        for i, hours in enumerate((1, 48, 49, 168, 169)):
            self.session.add(SendRecord(company_id=str(i), contact_id=1, sender_email="s@example.org",
                                        recipient_email=f"  Person{i}@EXAMPLE.org ", smtp_status="accepted",
                                        template_id=10 + i, subject="Old", sent_at=NOW - timedelta(hours=hours)))
        self.session.commit()
        company, recipient, used = self.planner._latest_successes(
            self.session, company_since=NOW - timedelta(hours=48), recipient_since=NOW - timedelta(days=7))
        self.assertEqual(set(company), {"0", "1"})
        self.assertEqual(set(recipient), {f"person{i}@example.org" for i in range(4)})
        self.assertEqual(used, {str(i): {10 + i} for i in range(5)})

    def test_warm_plan_skips_inline_template_and_history_bodies(self):
        self.session.commit()
        self.session.expunge_all()
        queries = []

        @event.listens_for(self.engine, "before_cursor_execute")
        def record(conn, cursor, sql, params, context, many):
            queries.append(sql.lower())

        self.plan()
        self.assertTrue(any("from email_templates" in sql for sql in queries))
        self.assertFalse(any("body_html" in sql or "body_text" in sql for sql in queries))

    def test_read_only_batches_keep_same_rank_contact_and_template_identity(self):
        self.session.add_all([
            EmailTemplate(id=2, name="Specific", subject="Subject", body_html="<p>Test</p>",
                          target_countries="UK", target_types="代理", product_tags="划线机"),
            TemplateRotationPolicy(template_id=2, scope="sports_line_marking", match_keywords="stadium", priority=1),
        ])
        for i in range(252):
            company_id = f"C{i:03}"
            self.session.add(Company(id=company_id, name=f"Twin {i // 2:03}", country="UK", company_type="dealer",
                                     customer_library=" Terminal " if i == 251 else "dealer", source="Stadium", notes="划线机"))
            for j, local in enumerate(("sales", "pat", "lee", "paused")):
                self.session.add(Contact(id=4 * i + j + 1, company_id=company_id, email=f"{local}@c{i}.handoff.example.org",
                                         is_primary=(j == 0 and i % 2 == 0), priority_contact_rank=1 if j < 3 else 0,
                                         status="active" if j < 3 else "paused"))
        self.session.commit()
        self.session.expunge_all()
        queries = []

        @event.listens_for(self.engine, "before_cursor_execute")
        def record(conn, cursor, sql, params, context, many):
            self.assertTrue(sql.lstrip().upper().startswith("SELECT"))
            queries.append(sql)

        result = self.plan()
        contacts = [sql for sql in queries if "FROM contacts" in sql]
        self.assertTrue(result["read_only"])
        self.assertEqual(len(result["planned"]), 251)
        for row in result["planned"]:
            i = int(row["company_id"][1:])
            self.assertEqual(row["contact_id"], 4 * i + 1 + i % 2)
            self.assertEqual(row["available_template_ids"], [2, 1])
        self.assertLessEqual(len(contacts), 3)
        self.assertFalse(any(".raw_json" in sql for sql in contacts))
        for i in (0, 1, 249, 250):
            key = f"C{i:03}"
            chosen = self.queue.resolve_primary_contact(self.session, key)
            self.assertEqual(chosen.id, next(row["contact_id"] for row in result["planned"] if row["company_id"] == key))
        self.assertEqual([r["company_id"] for r in self.plan("terminal")["planned"]], ["C251"])
        short = self.plan(limit=2)
        self.assertEqual(short["planned"], result["planned"][:2])
        self.assertEqual(short["summary"]["total_newly_queueable"], 251)

    def test_existing_drafts_and_cooldown_boundaries_keep_exclusion_order(self):
        for i in range(1, 9):
            self.session.add(Company(id=str(i), name=f"C{i}", is_blacklisted=i in (1, 2)))
            self.session.add(Contact(id=i, company_id=str(i), email=f"p{i}@handoff.example.org",
                                     email_send_status="exclude" if i == 5 else None,
                                     priority_roll_status="success_locked" if i == 6 else None,
                                     status="paused" if i == 7 else "active"))
        self.session.add(EmailDraft(company_id="1", contact_id=1, status="approved", subject="Test", body_html="Body"))
        for i, age in [(2, 1), (3, 48), (4, 168), (8, 169)]:
            self.session.add(SendRecord(company_id=str(i), contact_id=i, sender_email="sender@handoff.example.org",
                                        recipient_email=f"P{i}@handoff.example.org", subject="History",
                                        sent_at=NOW - timedelta(hours=age)))
        self.session.commit()
        result = self.plan()
        self.assertEqual(result["generated_at"], NOW.isoformat())
        self.assertEqual([r["company_id"] for r in result["already_arranged"]], ["1"])
        self.assertEqual([r["company_id"] for r in result["planned"]], ["8"])
        self.assertEqual([r["reason"] for r in result["excluded"]], [
            "no_go_company", "company_48h_cooldown", "recipient_7d_cooldown", "contact_not_included",
            "source_success_locked", "no_active_contact",
        ])

    def test_recipient_cooldown_uses_exact_mailboxes_across_address_spellings(self):
        for i, (key, stored, current, hours) in enumerate((
            ("A", "  ZOE\u0308@team.example.org ", "zoë@team.example.org", 72),
            ("B", "info@xn--bcher-kva.example.org", "info@bücher.example.org", 168),
            ("C", "strasse@team.example.org", "straße@team.example.org", 72),
            ("D", "pat@xn--bcher-kva.example.org", "pat@bücher.example.org", 169),
        ), 1):
            self.session.add(Company(id=key, name=key))
            self.session.add(Contact(id=i, company_id=key, email=current))
            self.session.add(SendRecord(company_id=key, contact_id=i, sender_email="sender@example.org",
                                        recipient_email=stored, subject="History", sent_at=NOW - timedelta(hours=hours)))
        self.session.commit()
        result = self.plan()
        self.assertEqual([r["company_id"] for r in result["planned"]], ["C", "D"])
        self.assertEqual([(r["company_id"], r["reason"]) for r in result["excluded"]],
                         [("A", "recipient_7d_cooldown"), ("B", "recipient_7d_cooldown")])

    def test_only_matching_rules_are_checked_without_caching_their_expiry(self):
        emails = [
            "pat@handoff.example.org", "lee@zone.example.org", "lee@sub.zone.example.org",
            "expiry@handoff.example.org", "legacy@handoff.example.org", "strasse@handoff.example.org",
        ]
        for i, address in enumerate(emails, 1):
            self.session.add(Company(id=str(i), name=f"C{i}"))
            self.session.add(Contact(company_id=str(i), email=address))
        self.session.add_all([
            Suppression(email=emails[0], expires_at=NOW - timedelta(days=1)),
            Suppression(email=f" {emails[0].upper()} ", expires_at=NOW + timedelta(hours=1)),
            Suppression(email=" @ZONE.EXAMPLE.ORG "),
            Suppression(email=emails[1], expires_at=NOW - timedelta(days=1)),
            Suppression(email=emails[3], expires_at=NOW),
            Suppression(email=emails[4], expires_at=NOW.replace(tzinfo=None) - timedelta(hours=1)),
            Suppression(email="straße@handoff.example.org"),
            Suppression(email=" "),
            Suppression(email="unrelated@handoff.example.org"),
        ])
        self.session.commit()
        with (
            patch("app.time_utils.get_settings") as settings,
            patch("app.services.suppression.utc_now", return_value=NOW) as clock,
            patch.object(self.planner, "suppression_matches_email", wraps=self.planner.suppression_matches_email) as checked,
        ):
            settings.return_value.app_timezone = "America/New_York"
            result = self.plan()
            self.assertEqual([r["company_id"] for r in result["planned"]], ["3", "4"])
            self.assertEqual([r["reason"] for r in result["excluded"]], ["primary_recipient_suppressed"] * 4)
            clock.return_value = NOW + timedelta(days=1)
            later = self.plan()
            self.assertEqual([r["company_id"] for r in later["planned"]], ["1", "3", "4", "5"])
            rules = {call.args[0].email for call in checked.call_args_list}
            self.assertIn(" @ZONE.EXAMPLE.ORG ", rules)
            self.assertNotIn(emails[1], rules)  # An earlier domain match short-circuits this exact rule.
            self.assertNotIn("unrelated@handoff.example.org", rules)
            self.assertNotIn(" ", rules)
