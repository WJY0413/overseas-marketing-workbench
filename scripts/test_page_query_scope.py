"""Check the data loaded by the dashboard and history views with synthetic rows."""
from datetime import datetime, timezone
from unittest.mock import patch

from fastapi import Request
from sqlalchemy import inspect
from sqlmodel import Session

from app.models import Company, Contact, EmailTemplate, SendRecord, SenderAccount
from scripts.workbench_case import WorkbenchCase


class PageQueryScopeTests(WorkbenchCase):
    def request(self, path):
        return Request({"type": "http", "method": "GET", "path": path, "headers": [], "query_string": b""})

    def test_dashboard_keeps_filtered_pages_without_loading_source_json(self):
        with Session(self.engine) as setup:
            for number in range(1, 14):
                setup.add(Company(id=str(number), name=f"Fixture {number}", country="FR" if number != 12 else "GB",
                                  is_blacklisted=number == 13, raw_json='{"note":"internal"}'))
                setup.add(Contact(id=number, company_id=str(number), email=f"item{number}@example.invalid",
                                  created_at=datetime(2026, 1, number), raw_json='{"note":"internal"}'))
            setup.commit()

        with patch.object(self.main, "_crm_candidate_contacts", side_effect=AssertionError("CRM loaded at startup")):
            initial = self.main.index(self.request("/"), session=self.session)
        self.assertFalse(initial.context["contact_by_id"])
        self.assertFalse(initial.context["company_by_id"])
        response = self.main.index(self.request("/"), session=self.session, crm_country="FR", crm_page=2)
        context = response.context
        self.assertEqual((context["crm_candidate_total"], context["crm_page_count"]), (11, 2))
        self.assertEqual([row.id for row in context["crm_candidate_contacts"]], [1])
        self.assertIn(b"item1@example.invalid", response.body)
        for key in ("company_by_id", "contact_by_id"):
            self.assertEqual(len(context[key]), 1)  # only the current page is materialized
            for row in context[key].values():
                self.assertIn("raw_json", inspect(row).unloaded)

    def test_failed_history_stays_visible_without_inflating_dashboard_sends(self):
        now = datetime(2026, 1, 1, 10, tzinfo=timezone.utc)
        self.enterContext(patch("app.time_utils.utc_now", return_value=now))
        self.enterContext(patch("app.services.queue.utc_now", return_value=now))
        self.enterContext(patch.object(self.main, "library_info", return_value={}))
        self.session.add(SenderAccount(id=1, name="Fixture", email="sender@example.invalid",
                                       smtp_host="invalid", send_timezone="UTC", daily_limit=20))
        for statuses, total, failed in [(("sent", "bounced"), 2, 0), (("failed", " FAILED "), 4, 2)]:
            with self.subTest(statuses=statuses):
                for status in statuses:
                    self.session.add(SendRecord(company_id="c", contact_id=1, sender_account_id=1,
                                                sender_email="sender@example.invalid", recipient_email="to@example.invalid",
                                                subject="Fixture", sent_at=now, smtp_status=status))
                self.session.commit()
                self.assertEqual(self.main._dashboard_stats(self.session)["sent_today"], 2)
                history = self.main.send_records_page(self.request("/send-records"), session=self.session)
                self.assertEqual(history.context["send_record_count"], total)
                self.assertEqual(history.context["failed_record_count"], failed)
                self.assertEqual(len(history.context["send_records"]), total)
                if failed:
                    self.assertIn("其中 2 条标记为失败", history.body.decode())
                    self.assertIn(b">failed<", history.body)
                for path, view in (("/senders", self.main.senders_page), ("/settings", self.main.settings_page)):
                    html = view(self.request(path), session=self.session).body.decode()
                    self.assertIn(f"发送记录占用 {total}/20，剩余 {20 - total}", html)
                    self.assertIn("旧版失败记录也可能占用额度", html)

    def test_history_displays_routes_and_template_names_without_loading_bodies(self):
        with Session(self.engine) as setup:
            setup.add_all([
                Company(id="c", name="Synthetic"),
                Contact(id=1, company_id="c", full_name="Current name", email="current@example.invalid"),
                EmailTemplate(id=2, name="Old template", subject="Subject", body_html="<b>Body</b>", body_text="Body"),
                SendRecord(company_id="c", contact_id=1, template_id=2, smtp_status="bounced", subject="Old subject",
                           sender_email="sender@example.invalid", recipient_email="previous@example.invalid",
                           cc_emails="copy@example.invalid", body_html="<p>Prior body</p>", body_text="Prior body"),
            ])
            setup.commit()

        response = self.main.send_records_page(self.request("/send-records"), session=self.session)
        context = response.context
        self.assertEqual(context["send_record_count"], 1)
        for label in (b"Synthetic", b"Current name", b"Old template", b"bounced", b"Old subject",
                      b"previous@example.invalid", b"copy@example.invalid"):
            self.assertIn(label, response.body)
        self.assertNotIn(b"current@example.invalid", response.body)
        self.assertIn("raw_json", inspect(context["company_by_id"]["c"]).unloaded)
        self.assertIn("raw_json", inspect(context["contact_by_id"][1]).unloaded)
        self.assertTrue({"body_html", "body_text"} <= inspect(context["template_by_id"][2]).unloaded)
        self.assertTrue({"body_html", "body_text", "raw_json"} <= inspect(context["send_records"][0]).unloaded)
