"""In-memory bounce checks with synthetic MIME and no mailbox or credentials."""

import json
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

from sqlmodel import SQLModel, Session, create_engine, select

from app.models import (
    BounceRecord, Company, Contact, ContactRoute, DraftPrepItem, EmailDraft, EmailEvent, SenderAccount, SendRecord,
    Suppression,
)
from app.time_utils import utc_now


class BounceScannerTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        SQLModel.metadata.create_all(engine)
        self.session = Session(engine)
        self.addCleanup(self.session.close)
        self.sender = SenderAccount(name="Fixture", email="fixture@sender.invalid", smtp_host="smtp.sender.invalid")
        self.session.add(self.sender)
        self.session.flush()

    def sent(self, key, status="contacted"):
        company = Company(id=key, name=key, status=status, next_follow_up_at=utc_now() + timedelta(days=1))
        contact = Contact(company_id=key, email=f"{key}@example.invalid")
        self.session.add_all([company, contact])
        self.session.flush()
        record = SendRecord(company_id=key, contact_id=contact.id, sender_account_id=self.sender.id,
                            sender_email=self.sender.email, recipient_email=contact.email, subject="Fixture")
        self.session.add(record)
        self.session.commit()
        return company, contact, record

    def scan(self, *rows, uid="1", date=None):
        # Discovery must not import the mailer before the queue test settings are in place.
        from app.services import bounce_scanner as scanner

        lines = ["From: postmaster@example.invalid", "Subject: Delivery Status Notification",
                 "MIME-Version: 1.0", 'Content-Type: multipart/report; report-type=delivery-status; boundary="dsn"',
                 "", "--dsn", "Content-Type: text/plain", "", "Status report",
                 "--dsn", "Content-Type: message/delivery-status", "", "Reporting-MTA: dns; mx.example.invalid"]
        if date is not None:
            lines.insert(1, f"Date: {date}")
        for email, action, status, *diagnostic in rows:
            lines.extend(["", f"Final-Recipient: rfc822; {email}", f"Action: {action}", f"Status: {status}"])
            if diagnostic:
                lines.append(f"Diagnostic-Code: smtp; {diagnostic[0]}")
        raw = "\r\n".join([*lines, "", "--dsn--", ""]).encode("ascii")
        with (
            patch.object(scanner, "get_settings", return_value=SimpleNamespace(bounce_scan_lookback_days=0)),
            patch.object(scanner, "_logger"),
            patch.object(scanner, "_sender_password", return_value="fixture"),
            patch.object(scanner.ssl, "create_default_context"),
            patch.object(scanner.imaplib, "IMAP4_SSL") as client,
        ):
            mailbox = client.return_value.__enter__.return_value
            mailbox.uid.side_effect = [("OK", [uid.encode()]), ("OK", [(b"1", raw)])]
            return scanner.scan_bounces(self.session)

    def test_dated_notice_excludes_later_sends_and_allows_subsecond_precision(self):
        _, _, first = self.sent("history")
        first.sent_at = datetime(2026, 12, 12, 9, tzinfo=timezone.utc)
        second = SendRecord(company_id=first.company_id, contact_id=first.contact_id,
                            sender_account_id=self.sender.id, sender_email=self.sender.email,
                            recipient_email=first.recipient_email, subject="Next",
                            sent_at=datetime(2026, 12, 12, 10, microsecond=999999, tzinfo=timezone.utc))
        self.session.add(second)
        self.session.commit()
        row = (first.recipient_email, "failed", "4.2.0")
        for offset in ("+0000", "-0000"):
            with self.subTest(offset=offset):
                self.assertEqual(self.scan(row, date=f"Sat, 12 Dec 2026 08:59:59 {offset}")["errors"], 1)
        self.assertIsNone(self.session.exec(select(BounceRecord)).first())
        self.scan(row, uid="2", date="Sat, 12 Dec 2026 17:30:00 +0800")
        self.assertEqual((first.smtp_status, second.smtp_status), ("bounced", "sent"))
        result = self.scan(row, uid="3", date="Sat, 12 Dec 2026 10:00:00 +0000")
        self.assertEqual(result["suppressed_emails"], 1)
        self.assertCountEqual(self.session.exec(select(BounceRecord.send_record_id)).all(), [first.id, second.id])

    def test_pending_attempt_is_not_misattributed_to_an_earlier_send(self):
        company, contact, earlier = self.sent("pending")
        moment = datetime(2026, 12, 12, 9, 30, tzinfo=timezone.utc)
        earlier.sent_at = moment - timedelta(minutes=30)
        draft = EmailDraft(company_id=company.id, contact_id=contact.id, sender_account_id=self.sender.id,
                           status="sending", subject="In flight", body_html="<p>In flight</p>")
        self.session.add(draft)
        self.session.flush()
        self.session.add(EmailEvent(draft_id=draft.id, event_type="send_attempt_started",
                                    occurred_at=moment - timedelta(seconds=1),
                                    metadata_json=json.dumps({"recipient_email": contact.email})))
        self.session.commit()
        row = (contact.email, "failed", "4.2.0")
        date = "Sat, 12 Dec 2026 09:30:00 +0000"
        for status in ("sending", "send_unknown"):
            draft.status = status
            self.session.commit()
            for header in (date, None, "invalid"):
                with self.subTest(status=status, date=header):
                    self.assertEqual(self.scan(row, date=header)["errors"], 1)
                    self.assertIsNone(self.session.exec(select(BounceRecord)).first())
                    self.assertEqual(earlier.smtp_status, "sent")
        self.assertEqual(self.scan(("other@example.invalid", "failed", "4.2.0"))["errors"], 0)
        draft.status = "sent"
        later = SendRecord(company_id=company.id, contact_id=contact.id, draft_id=draft.id,
                           sender_account_id=self.sender.id, sender_email=self.sender.email,
                           recipient_email=contact.email, subject=draft.subject, sent_at=moment + timedelta(seconds=2))
        self.session.add(later)
        self.session.commit()
        self.assertEqual(self.scan(row, date=date)["errors"], 0)
        self.assertEqual(self.session.exec(select(BounceRecord.send_record_id)).one(), later.id)
        self.assertEqual(earlier.smtp_status, "sent")

    def test_only_explicit_timezones_can_exclude_a_send(self):
        _, _, record = self.sent("legacy")
        record.sent_at = datetime(2026, 12, 12, 10, tzinfo=timezone.utc)
        self.session.commit()
        for uid, date in enumerate((None, "invalid", "Sat, 12 Dec 2026 09:30:00")):
            with self.subTest(date=date):
                result = self.scan((record.recipient_email, "failed", "4.2.0"), uid=str(uid), date=date)
                self.assertEqual(result["retry_eligible_bounces"], 1)

    def test_old_address_failure_preserves_replacement_and_its_followup(self):
        company, contact, record = self.sent("former")
        old = contact.email
        contact.email = "replacement@example.invalid"
        draft = EmailDraft(company_id=company.id, contact_id=contact.id, status="approved",
                           subject="Replacement", body_html="<p>New route</p>")
        self.session.add(draft)
        self.session.commit()
        before = company.status, company.next_follow_up_at
        self.scan((old, "failed", "5.1.1"))
        self.assertEqual((contact.email, contact.status), ("replacement@example.invalid", "active"))
        self.assertEqual((company.status, company.next_follow_up_at), before)
        self.assertEqual(draft.status, "approved")
        self.assertEqual(self.session.exec(select(Suppression.email)).one(), old)
        self.assertEqual(self.session.exec(select(BounceRecord.send_record_id)).one(), record.id)
        self.assertEqual(record.smtp_status, "bounced")

    def test_hard_failure_does_not_release_a_stopped_company(self):
        for status in ("paused", "no-go", "replied", "unsubscribed", "blacklisted"):
            with self.subTest(status=status):
                company, contact, _ = self.sent(status, status)
                due = company.next_follow_up_at
                self.scan((contact.email, "failed", "5.1.1"), uid=str(contact.id))
                self.assertEqual((company.status, company.next_follow_up_at), (status, due))
                self.assertEqual(contact.status, "bounced_email_removed")

    def test_hard_failure_replaces_only_exact_temporary_limits(self):
        future = utc_now() + timedelta(days=2)
        past = utc_now() - timedelta(days=2)
        rows = []
        for key, expiry in (("temporary", future), ("expired", past), ("unsubscribed", None), ("soft", past)):
            _, _, record = self.sent(key)
            self.session.add(Suppression(email=record.recipient_email.upper(), reason=key, expires_at=expiry))
            rows.append((record.recipient_email, "failed", "4.2.0" if key == "soft" else "5.1.1"))
        self.session.add(Suppression(email="@example.invalid", reason="domain", expires_at=future))
        self.session.commit()
        self.scan(*rows)
        rules = {r.email: r for r in self.session.exec(select(Suppression))}
        self.assertEqual(len(rules), 5)
        for key in ("TEMPORARY", "EXPIRED"):
            rule = rules[f"{key}@EXAMPLE.INVALID"]
            self.assertIsNone(rule.expires_at)
            self.assertTrue(rule.reason.startswith("hard bounce"))
        self.assertEqual(rules["UNSUBSCRIBED@EXAMPLE.INVALID"].reason, "unsubscribed")
        self.assertEqual(rules["@example.invalid"].expires_at, future)
        self.assertEqual(rules["SOFT@EXAMPLE.INVALID"].expires_at, past)

    def test_temporary_hold_keeps_the_route_until_a_second_soft_bounce(self):
        company, contact, record = self.sent("temporary")
        address = contact.email
        expires = utc_now() + timedelta(days=2)
        rule = Suppression(email=address, reason="temporary", expires_at=expires)
        draft = EmailDraft(company_id=company.id, contact_id=contact.id, subject="Next",
                           body_html="<p>Next</p>", status="approved")
        self.session.add_all([rule, draft, DraftPrepItem(contact_id=contact.id),
                              ContactRoute(contact_id=contact.id, route_type="email", route_value=address)])
        self.session.commit()
        stats = self.scan((address, "failed", "4.2.0"))
        self.assertEqual((stats["retry_eligible_bounces"], stats["emails_removed"]), (1, 0))
        self.assertEqual((contact.email, contact.status, rule.expires_at), (address, "active", expires))
        self.assertEqual(draft.status, "approved")
        self.assertEqual(self.session.exec(select(DraftPrepItem.contact_id)).one(), contact.id)
        self.assertEqual(self.session.exec(select(ContactRoute.route_value)).one(), address)

        self.session.add(SendRecord(company_id=company.id, contact_id=contact.id,
                                    sender_account_id=self.sender.id, sender_email=record.sender_email,
                                    recipient_email=address, subject="Second"))
        self.session.commit()
        stats = self.scan((address, "failed", "4.2.0"), uid="2")
        self.assertEqual((stats["suppressed_emails"], stats["emails_removed"]), (1, 1))
        self.assertIsNone(rule.expires_at)
        self.assertTrue(rule.reason.startswith("consecutive second bounce"))
        self.assertEqual(contact.status, "bounced_email_removed")

    def test_mixed_dsn_keeps_recipient_results_separate_on_replay(self):
        _, _, success = self.sent("success")
        _, _, delayed = self.sent("delayed")
        _, _, hard = self.sent("hard")
        _, _, soft = self.sent("soft")
        rows = [(success.recipient_email, "delivered", "2.0.0"), (delayed.recipient_email, "delayed", "4.4.1"),
                (hard.recipient_email, "failed", "5.1.10"),
                (soft.recipient_email, "failed", "4.4.7", "421 client 5.10.23 lost connection")]
        stats = self.scan(*rows)
        self.assertEqual((stats["suppressed_emails"], stats["retry_eligible_bounces"]), (1, 1))
        self.assertEqual((success.smtp_status, delayed.smtp_status), ("sent", "sent"))
        self.assertEqual((hard.smtp_status, soft.smtp_status), ("bounced", "bounced"))
        self.assertEqual(self.session.exec(select(Suppression.email)).one(), hard.recipient_email)
        replay = self.scan(*rows)
        self.assertEqual((replay["suppressed_emails"], replay["retry_eligible_bounces"]), (0, 0))
        self.assertCountEqual(self.session.exec(select(BounceRecord.send_record_id)).all(), [hard.id, soft.id])

    def soft_bounce_history(self, hours):
        company, contact, first = self.sent("ordered")
        first.sent_at = datetime(2026, 12, 12, 9, tzinfo=timezone.utc)
        for hour in hours:
            self.session.add(SendRecord(
                company_id=company.id, contact_id=contact.id, sender_account_id=self.sender.id,
                sender_email=self.sender.email, recipient_email=contact.email, subject="Later",
                sent_at=datetime(2026, 12, 12, hour, tzinfo=timezone.utc),
            ))
        self.session.commit()
        return first.recipient_email, "failed", "4.2.0"

    def test_reverse_receipts_for_the_latest_two_sends_still_suppress(self):
        row = self.soft_bounce_history([10])
        first = self.scan(row, uid="1", date="Sat, 12 Dec 2026 10:30:00 +0000")
        second = self.scan(row, uid="2", date="Sat, 12 Dec 2026 09:30:00 +0000")
        self.assertEqual((first["retry_eligible_bounces"], second["suppressed_emails"]), (1, 1))
        self.assertIsNone(self.session.exec(select(Suppression)).one().expires_at)

    def test_late_soft_receipts_cannot_suppress_after_a_newer_success(self):
        row = self.soft_bounce_history([10, 11])
        self.scan(row, uid="1", date="Sat, 12 Dec 2026 09:30:00 +0000")
        self.scan(row, uid="2", date="Sat, 12 Dec 2026 10:30:00 +0000")
        statuses = self.session.exec(select(SendRecord.smtp_status).order_by(SendRecord.sent_at)).all()
        self.assertEqual(statuses, ["bounced", "bounced", "sent"])
        self.assertIsNone(self.session.exec(select(Suppression)).first())

    def test_delay_then_delivery_is_not_a_second_bounce(self):
        _, contact, previous = self.sent("retry")
        previous.smtp_status = "bounced"
        current = SendRecord(company_id=contact.company_id, contact_id=contact.id, sender_account_id=self.sender.id,
                             sender_email=self.sender.email, recipient_email=contact.email, subject="Next")
        self.session.add(current)
        self.session.commit()
        for uid, action, status in (("1", "delayed", "4.4.1"), ("2", "delivered", "2.0.0")):
            with self.subTest(action=action):
                stats = self.scan((current.recipient_email, action, status), uid=uid)
                self.assertEqual((stats["detected_bounces"], stats["errors"]), (0, 0))
                self.assertEqual((current.smtp_status, contact.status), ("sent", "active"))
        self.assertIsNone(self.session.exec(select(Suppression)).first())
        self.assertIsNone(self.session.exec(select(BounceRecord)).first())
