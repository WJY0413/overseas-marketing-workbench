import unittest
from unittest.mock import patch

from starlette.requests import Request
from sqlmodel import SQLModel, Session, create_engine, select

from app import scheduler
from app.main import _dashboard_stats, index
from app.models import Company, Contact, EmailDraft, EmailEvent, EmailTemplate, Suppression
from app.services import queue
from app.services.email_quality import EmailQualityResult


class PendingAuditTest(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)
        self.s = Session(self.engine)
        self.addCleanup(self.s.close)
        company = Company(name="Example", domain="dealer.example")
        self.s.add(company)
        self.s.flush()
        contact = Contact(company_id=company.id, email="office@dealer.example")
        template = EmailTemplate(name="Demo", template_type="first_touch", subject="Hello", body_html="Hello")
        self.s.add_all([contact, template])
        self.s.flush()
        self.fields = dict(company_id=company.id, contact_id=contact.id, template_id=template.id,
                           subject="Hello", body_html="Hello")

    def draft(self, **changes):
        draft = EmailDraft(**(self.fields | changes))
        self.s.add(draft)
        self.s.commit()
        return draft

    def tick(self):
        result = EmailQualityResult("valid", "office@dealer.example", "fixture")
        with patch.object(scheduler, "engine", self.engine), patch.object(queue, "validate_contact_email", return_value=result):
            scheduler._audit_pending_job()
        self.s.expire_all()

    def test_unchecked_is_not_an_exception(self):
        self.draft()
        self.draft(error_message="Review required")
        stats = _dashboard_stats(self.s)
        self.assertEqual(stats["audit_exceptions"], 1)
        self.assertEqual(stats["awaiting_audit"], 1)

    def test_dashboard_shows_pending_and_the_actual_reason(self):
        self.draft()
        self.draft(error_message="Recipient blocked")
        request = Request({"type": "http", "method": "GET", "path": "/", "headers": []})
        page = index(request, session=self.s).body.decode()
        self.assertNotIn("未知异常", page)
        self.assertIn("待审核 1 封", page)
        self.assertIn("Recipient blocked", page)

    def test_pending_backlog_does_not_hide_exceptions(self):
        self.draft(error_message="Review this first")
        for _ in range(11):
            self.draft()
        request = Request({"type": "http", "method": "GET", "path": "/", "headers": []})
        page = index(request, session=self.s).body.decode()
        self.assertIn("Review this first", page)

    def test_suppressed_address_cannot_pass(self):
        self.s.add(Suppression(email="@dealer.example"))
        draft = self.draft()
        self.tick()
        self.assertIn("suppression", draft.error_message)
        self.assertEqual(draft.status, "pending_review")
        self.assertIsNone(draft.approved_at)

    def test_imported_drafts_are_checked_once_without_queueing(self):
        valid = self.draft()
        invalid = self.draft(subject="")
        self.tick()
        self.tick()
        self.tick()
        self.assertEqual(valid.status, "approved")
        self.assertIsNotNone(valid.approved_at)
        self.assertIsNone(valid.scheduled_at)
        self.assertEqual(invalid.status, "pending_review")
        self.assertIn("Subject is empty", invalid.error_message)
        self.assertCountEqual(self.s.exec(select(EmailEvent.event_type)).all(), ["auto_approved", "audit_exception"])

    def test_preserve_explicit_holds_and_other_workflows(self):
        held = self.draft(error_message="Attachments changed")
        followup = self.draft(follow_up_step=1)
        reply = self.draft(template_snapshot='{"delivery_mode":"feishu_native_reply"}')
        ready = self.draft(error_message="")
        self.tick()
        self.assertEqual(ready.status, "approved")
        self.assertEqual(held.error_message, "Attachments changed")
        self.assertEqual([d.status for d in (held, followup, reply)], ["pending_review"] * 3)
