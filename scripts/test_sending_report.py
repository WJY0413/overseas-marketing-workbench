"""Exercise the actual XLSX export against isolated draft histories."""
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from openpyxl import load_workbook
from sqlalchemy import event
from sqlmodel import Session, SQLModel, create_engine

from app.models import Company, Contact, EmailDraft, EmailEvent, SenderAccount, SendRecord
from app.services import reports


class SendingReportTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        self.addCleanup(self.engine.dispose)
        SQLModel.metadata.create_all(self.engine)
        self.session = Session(self.engine)
        self.addCleanup(self.session.close)
        folder = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(reports, "get_settings", return_value=SimpleNamespace(reports_dir=Path(folder))))

    def rows(self, path):
        book = load_workbook(path, read_only=True)
        try:
            rows = iter(book.active.values)
            headers = next(rows)
            return [dict(zip(headers, row)) for row in rows]
        finally:
            book.close()

    def test_empty_report_keeps_the_header_row(self):
        book = load_workbook(reports.export_sending_report(self.session), read_only=True)
        self.addCleanup(book.close)
        self.assertEqual(list(book.active.values), [(
            "company", "country", "priority", "stage", "contact", "email", "sender", "subject",
            "status", "scheduled_at", "approved_at", "sent_at", "open_count", "last_error",
        )])

    def test_literal_text_and_numeric_counts_keep_their_types(self):
        label = '=== 春季新品 “Été” ===\nMüller & Sons 🌱'
        self.session.add_all([
            Company(id="a", name=label),
            EmailDraft(company_id="a", contact_id=1, subject=label, body_html="Test", error_message=label),
        ])
        self.session.commit()
        book = load_workbook(reports.export_sending_report(self.session), read_only=True)
        self.addCleanup(book.close)
        headers, values = book.active.rows
        row = {key.value: cell for key, cell in zip(headers, values)}
        for field in ("company", "subject", "last_error"):
            self.assertEqual((row[field].value, row[field].data_type), (label, "s"))
        self.assertEqual((row["open_count"].value, row["open_count"].data_type), (0, "n"))

    def test_bulk_report_preserves_layout_order_and_literal_values(self):
        start = datetime(2026, 1, 1, 16)
        subjects = [f"{i:05d}" for i in range(300)] + ["#N/A", "=1+2", ""]
        self.session.add_all([
            EmailDraft(company_id="old", contact_id=i, subject=subject, body_html="Test",
                       created_at=start + timedelta(seconds=i), scheduled_at=start)
            for i, subject in enumerate(subjects)
        ])
        self.session.commit()
        with patch("app.time_utils.get_settings", return_value=SimpleNamespace(app_timezone="Asia/Shanghai")):
            path = reports.export_sending_report(self.session)
        book = load_workbook(path, read_only=True)
        self.addCleanup(book.close)
        sheet = book.active
        self.assertEqual((sheet.title, sheet.max_row, sheet.max_column), ("Sheet1", len(subjects) + 1, 14))
        header, *rows = sheet.rows
        self.assertTrue(header[0].font.bold)
        self.assertEqual((header[0].alignment.horizontal, header[0].border.left.style), ("center", "thin"))
        self.assertEqual([row[7].value for row in rows], [s or None for s in reversed(subjects)])
        self.assertTrue(all(row[7].data_type == "s" for row in rows[1:]))
        self.assertEqual((rows[0][9].value, rows[0][9].data_type), ("2026-01-02 00:00", "s"))
        self.assertIsNone(rows[0][-1].value)

    def test_export_replaces_only_xml_invalid_text_without_changing_stored_values(self):
        original = "Fixture\vName"
        label = "=Local\t春季\nMüller & Sons 🌱"
        self.session.add_all([
            Contact(id=1, company_id="a", full_name=original, email="demo@example.org"),
            EmailDraft(company_id="a", contact_id=1, subject=label, body_html="Test",
                       error_message="A\fB\x1fC\ufffeD\uffffE"),
            EmailDraft(company_id="b", contact_id=2, subject="Other", body_html="Test"),
        ])
        self.session.commit()
        rows = self.rows(reports.export_sending_report(self.session))
        self.assertCountEqual([row["subject"] for row in rows], [label, "Other"])
        first = next(row for row in rows if row["subject"] == label)
        self.assertEqual(first["contact"], "Fixture\ufffdName")
        self.assertEqual(first["last_error"], "A\ufffdB\ufffdC\ufffdD\ufffdE")
        self.assertEqual(self.session.get(Contact, 1).full_name, original)

    def test_failed_save_leaves_only_the_previous_completed_report(self):
        previous = reports.export_sending_report(self.session)
        saved = previous.read_bytes()
        with patch("openpyxl.Workbook.save", side_effect=OSError("Interrupted")):
            with self.assertRaisesRegex(OSError, "Interrupted"):
                reports.export_sending_report(self.session)
        self.assertEqual(list(previous.parent.iterdir()), [previous])
        self.assertEqual(previous.read_bytes(), saved)

    def test_counts_only_opens_and_keeps_missing_relations_in_one_query(self):
        self.session.add_all([
            Company(id="a", name="Demo"),
            Contact(id=1, company_id="a", email="reader@example.org"),
            SenderAccount(id=1, name="Demo", email="sender@example.org", smtp_host="invalid"),
            EmailDraft(id=1, company_id="a", contact_id=1, sender_account_id=1,
                       subject="First", body_html="Test", created_at=datetime(2026, 1, 1)),
            EmailDraft(id=2, company_id="old", contact_id=2,
                       subject="Second", body_html="Test", created_at=datetime(2026, 1, 2)),
            EmailEvent(draft_id=1, event_type="open"),
            EmailEvent(draft_id=1, event_type="open"),
            EmailEvent(draft_id=1, event_type="sent"),
            EmailEvent(draft_id=2, event_type="sent"),
        ])
        self.session.commit()
        queries = []
        event.listen(self.engine, "before_cursor_execute", lambda conn, cursor, sql, *args: queries.append(sql))
        rows = self.rows(reports.export_sending_report(self.session))
        self.assertEqual([(r["subject"], r["open_count"]) for r in rows], [("Second", 0), ("First", 2)])
        self.assertIsNone(rows[0]["company"])
        self.assertIsNone(rows[0]["sender"])
        self.assertEqual(rows[1]["company"], "Demo")
        self.assertEqual(rows[1]["email"], "reader@example.org")
        self.assertEqual(rows[1]["sender"], "sender@example.org")
        self.assertEqual(len(queries), 1)

    def test_same_second_exports_keep_both_snapshots(self):
        draft = EmailDraft(company_id="a", contact_id=1, subject="Original", body_html="Test")
        self.session.add(draft)
        self.session.commit()
        with patch.object(reports, "local_now", return_value=datetime(2026, 1, 1)):
            first = reports.export_sending_report(self.session)
            draft.subject = "Updated"
            self.session.commit()
            second = reports.export_sending_report(self.session)
        self.assertEqual(self.rows(first)[0]["subject"], "Original")
        self.assertEqual(self.rows(second)[0]["subject"], "Updated")

    def test_delivery_addresses_survive_edits_without_relabelling_open_drafts(self):
        self.session.add_all([
            Company(id="a", name="Demo"),
            Contact(id=1, company_id="a", full_name="Current", email="current@example.org"),
            SenderAccount(id=1, name="Sender", email="new@example.org", smtp_host="invalid"),
        ])
        for i, status in enumerate(("sent", "sending", "send_unknown", "queued", "sent"), 1):
            self.session.add(EmailDraft(id=i, company_id="a", contact_id=1, sender_account_id=1,
                                        subject=str(i), body_html="Test", status=status, created_at=datetime(2026, 1, i)))

        def other_record(record_id, draft_id, day):
            return SendRecord(id=record_id, draft_id=draft_id, company_id="a", contact_id=1, subject=str(draft_id),
                              sent_at=datetime(2026, 1, day), sender_email="other@example.org",
                              recipient_email="other-reader@example.org")

        self.session.add_all([
            other_record(1, 1, 2),  # Same timestamp, lower ID.
            SendRecord(id=2, draft_id=1, company_id="a", contact_id=1, subject="1", smtp_status="bounced",
                       sent_at=datetime(2026, 1, 2), sender_email="old@example.org", recipient_email="original@example.org"),
            other_record(3, 1, 1),  # Higher ID, older send.
            other_record(4, 4, 3),  # Draft is no longer sent.
            other_record(5, 99, 3),  # Deleted draft.
            EmailEvent(draft_id=2, event_type="send_attempt_started", metadata_json='{"sender_email":"earlier"}'),
            EmailEvent(draft_id=2, event_type="send_attempt_started",
                       metadata_json='{"sender_email":"attempt@example.org","recipient_email":"reader@example.org"}'),
            EmailEvent(draft_id=3, event_type="send_attempt_started", metadata_json="[]"),
            EmailEvent(draft_id=4, event_type="send_attempt_started", metadata_json='{"sender_email":"earlier"}'),
        ])
        self.session.commit()
        rows = self.rows(reports.export_sending_report(self.session))
        routes = {r["subject"]: (r["sender"], r["email"]) for r in rows}
        self.assertEqual(routes, {
            "1": ("old@example.org", "original@example.org"),
            "2": ("attempt@example.org", "reader@example.org"),
            "3": (None, None),
            "4": ("new@example.org", "current@example.org"),
            "5": (None, None),
        })
        self.assertEqual([r["subject"] for r in rows], ["5", "4", "3", "2", "1"])
        self.assertTrue(all(r["contact"] == "Current" for r in rows))

    def test_failed_history_cannot_supply_an_address_for_a_sent_draft(self):
        self.session.add_all([
            Contact(id=1, company_id="a", email="current@example.org"),
            SenderAccount(id=1, name="Current", email="new@example.org", smtp_host="invalid"),
        ])
        cases = [
            ("sent", ["sent", "failed"], "1"),
            ("sent", ["bounced", " FAILED "], "1"),
            ("sent", ["failed"], None),
            ("sent", ["", "Failed"], "1"),
            ("sent", ["failed", "sent"], "2"),
            ("send_unknown", ["failed"], "attempt"),
        ]
        for i, (status, history, _) in enumerate(cases, 1):
            self.session.add(EmailDraft(id=i, company_id="a", contact_id=1, sender_account_id=1,
                                        subject=str(i), body_html="Test", status=status))
            self.session.add(EmailEvent(draft_id=i, event_type="send_attempt_started", metadata_json=(
                '{"sender_email":"from-attempt@example.org","recipient_email":"to-attempt@example.org"}'
            )))
            for day, outcome in enumerate(history, 1):
                self.session.add(SendRecord(draft_id=i, company_id="a", contact_id=1, subject=str(i),
                                            sent_at=datetime(2026, 1, day), smtp_status=outcome,
                                            sender_email=f"from-{day}@example.org",
                                            recipient_email=f"to-{day}@example.org"))
        self.session.commit()
        rows = self.rows(reports.export_sending_report(self.session))
        routes = {r["subject"]: (r["sender"], r["email"]) for r in rows}
        for i, (_, history, expected) in enumerate(cases, 1):
            with self.subTest(history=history):
                route = (f"from-{expected}@example.org", f"to-{expected}@example.org") if expected else (None, None)
                self.assertEqual(routes[str(i)], route)

    def test_failed_and_simulated_reports_use_only_the_last_attempted_addresses(self):
        self.session.add_all([
            Contact(id=1, company_id="a", email="current@example.org"),
            SenderAccount(id=1, name="Current", email="new@example.org", smtp_host="invalid"),
        ])
        recorded = '{"sender_email":"old@example.org","recipient_email":"original@example.org"}'
        for i, status in enumerate(("failed", "simulated", "failed", "simulated", "failed", "approved"), 1):
            self.session.add(EmailDraft(id=i, company_id="a", contact_id=1, sender_account_id=1,
                                        subject=str(i), body_html="Test", status=status))
            if i != 3:
                self.session.add(EmailEvent(draft_id=i, event_type="send_attempt_started", metadata_json=recorded))
        self.session.add_all([
            EmailEvent(draft_id=1, event_type="send_attempt_started", metadata_json='{"recipient_email":"last@example.org"}'),
            EmailEvent(draft_id=2, event_type="simulated"),
            EmailEvent(draft_id=4, event_type="send_attempt_started", metadata_json=None),
            EmailEvent(draft_id=5, event_type="send_attempt_started", metadata_json='{"sender_email":"","recipient_email":null}'),
        ])
        self.session.commit()
        rows = self.rows(reports.export_sending_report(self.session))
        self.assertEqual({r["subject"]: (r["sender"], r["email"]) for r in rows}, {
            "1": (None, "last@example.org"),
            "2": ("old@example.org", "original@example.org"),
            "3": (None, None),
            "4": (None, None),
            "5": (None, None),
            "6": ("new@example.org", "current@example.org"),
        })
