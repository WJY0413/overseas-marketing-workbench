"""Check recipient and CRM route selection with synthetic in-memory contacts."""
import asyncio
from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, unquote, urlsplit

from fastapi import Request, UploadFile
from openpyxl import Workbook
from sqlalchemy import event
from sqlmodel import Session, SQLModel, create_engine, select

from app.models import BounceRecord, Company, Contact, ContactRoute, DraftPrepItem, SenderAccount, SendRecord, Suppression
from app.services.importer import import_bd_json_candidates, import_contacts
from app.time_utils import utc_now
from scripts.workbench_case import WorkbenchCase


ZETA = "zeta@handoff.example.org"
ALPHA = "alpha@handoff.example.org"


class PrimaryEmailRouteTests(WorkbenchCase):
    def routes(self):
        return {r.route_value: r.is_primary for r in self.session.exec(select(ContactRoute))
                if r.route_type == "email"}

    def crm(self, expected_badges=None):
        request = Request({"type": "http", "method": "GET", "path": "/crm", "headers": [], "query_string": b""})
        response = self.main.crm_page(request, library="dealer", session=self.session)
        if expected_badges is not None:
            self.assertEqual(response.body.count(b"<small>primary</small>"), expected_badges)
        return response.context["company_rows"][0]["contacts"][0]["primary_route"].route_value

    def test_manual_entries_cannot_recreate_inactive_addresses_with_different_spelling(self):
        company = Company(id="original", name="Existing")
        old = Contact(id=1, company_id=company.id, email="  Zeta@HANDOFF.example.org ", status="unsubscribed")
        other = Contact(id=2, company_id=company.id, email=ALPHA)
        self.session.add_all([company, old, other])
        self.session.commit()
        fields = dict(company="Existing", full_name="A Person", position="", email=ZETA,
                      country="", region="", priority="B", session=self.session)

        self.main.add_draft_prep_contact(**fields)
        self.assertEqual(self.session.exec(select(DraftPrepItem)).all(), [])
        self.assertEqual(self.session.exec(select(Contact.id).order_by(Contact.id)).all(), [1, 2])
        result = self.main.update_draft_prep_contact(contact_id=other.id, **fields)
        self.assertIn("already uses", unquote(result.headers["location"]))
        self.assertEqual((old.status, old.email, other.email), ("unsubscribed", "  Zeta@HANDOFF.example.org ", ALPHA))
        self.assertFalse(self.routes())

    def test_manual_add_reuses_one_owner_and_stops_on_conflicting_records(self):
        company = Company(id="existing", name="Existing")
        contact = Contact(id=1, company_id=company.id, email="Noe\u0308l@handoff.example.org")
        self.session.add_all([company, contact])
        self.session.commit()
        fields = dict(company="Existing", full_name="A Person", position="", email="noël@handoff.example.org",
                      country="", region="", priority="B", session=self.session)
        self.main.add_draft_prep_contact(**fields)
        self.assertEqual(self.session.exec(select(DraftPrepItem.contact_id)).all(), [contact.id])
        self.assertEqual(self.routes(), {contact.email: True})
        self.session.delete(self.session.exec(select(DraftPrepItem)).one())
        self.session.add(Contact(id=2, company_id=company.id, email=fields["email"], status="unsubscribed"))
        self.session.commit()
        self.main.add_draft_prep_contact(**fields)
        self.assertEqual(self.session.exec(select(DraftPrepItem)).all(), [])
        self.assertEqual(self.routes(), {contact.email: True})

    def test_manual_add_only_resolves_idns_with_the_same_normalized_local_part(self):
        from app.services import importer

        other = "unrelated@bücher.handoff.example.org"
        target = "Noe\u0308l@xn--mnchen-3ya.handoff.example.org"
        self.session.add_all([
            Company(id="A", name="Existing"),
            Contact(id=1, company_id="A", email=other),
            Contact(id=2, company_id="A", email="noël@bücher.handoff.example.org"),
            Contact(id=3, company_id="A", email=target),
        ])
        self.session.commit()
        with patch.object(importer, "validate_contact_email", wraps=importer.validate_contact_email) as checked:
            self.main.add_draft_prep_contact(
                company="Existing", full_name="New", email="noël@münchen.handoff.example.org",
                position="", country="", region="", priority="B", session=self.session,
            )
        self.assertNotIn(other, [call.args[0] for call in checked.call_args_list])
        self.assertEqual(self.session.exec(select(DraftPrepItem.contact_id)).all(), [3])
        self.assertEqual(self.routes(), {target: True})

    def test_manual_add_does_not_choose_a_namesake_company_from_another_library(self):
        companies = [Company(id="D", name="Twin"), Company(id="T", name="Twin", customer_library="terminal")]
        self.session.add_all(companies)
        self.session.commit()
        fields = dict(company="Twin", full_name="New Contact", email=ALPHA, position="",
                      country="UK", region="", priority="A", session=self.session)
        response = self.main.add_draft_prep_contact(**fields)
        self.assertIn("同名", unquote(response.headers["location"]))
        self.assertTrue(all(c.country is None for c in companies))
        self.assertFalse(self.session.exec(select(Contact)).all())
        self.assertFalse(self.session.exec(select(DraftPrepItem)).all())
        self.session.add(Contact(id=1, company_id="T", email=ALPHA))
        self.session.commit()
        self.main.add_draft_prep_contact(**fields)
        self.assertEqual(self.session.exec(select(DraftPrepItem.contact_id)).all(), [1])
        self.assertEqual(self.session.get(Contact, 1).company_id, "T")

    def test_manual_edit_preserves_recipient_spelling_in_queue_snapshot(self):
        from app.models import EmailDraft
        from app.services.delivery_guard import delivery_inputs

        address = "Zeta@XN--MNCHEN-3YA.handoff.example.org"
        contact = Contact(id=1, company_id="old", email=address)
        draft = EmailDraft(company_id="old", contact_id=1, subject="Synthetic", body_html="Test", status="queued")
        self.session.add_all([Company(id="old", name="Original"), contact, draft])
        self.session.commit()
        before = delivery_inputs(draft, contact, "dry_run")
        self.main.update_draft_prep_contact(
            contact_id=1, company="Original", full_name="Changed", email="zeta@münchen.handoff.example.org",
            position="", country="", region="", priority="B", session=self.session,
        )
        self.assertEqual((contact.full_name, contact.email), ("Changed", address))
        self.assertEqual(delivery_inputs(draft, contact, "dry_run"), before)

    def test_manual_edit_cannot_switch_queued_recipient_to_distinct_casefold_alias(self):
        from app.models import EmailDraft

        address = "straße@handoff.example.org"
        contact = Contact(id=1, company_id="old", email=address)
        draft = EmailDraft(company_id="old", contact_id=1, subject="Synthetic", body_html="Test", status="queued")
        self.session.add_all([Company(id="old", name="Original"), contact, draft])
        self.session.commit()
        response = self.main.update_draft_prep_contact(
            contact_id=1, company="Original", full_name="Changed", email="strasse@handoff.example.org",
            position="", country="", region="", priority="B", session=self.session,
        )
        self.assertIn("queued", unquote(response.headers["location"]))
        self.assertEqual((contact.email, draft.status), (address, "queued"))

    def test_crm_prep_append_keeps_contact_order_without_reloading_existing_rows(self):
        now = utc_now()
        self.session.add(Company(id="A", name="Single", customer_library=""))
        for i in range(1, 9):
            self.session.add(Contact(id=i, company_id="A", email=f"person{i}@handoff.example.org",
                                     created_at=now + timedelta(seconds=i)))
        self.session.add_all(DraftPrepItem(contact_id=i) for i in (3, 1, 5, 4))
        self.session.commit()
        self.session.expunge_all()
        loaded_contacts, loaded_prep = set(), set()

        @event.listens_for(self.session, "loaded_as_persistent")
        def record_load(session, row):
            if isinstance(row, Contact):
                loaded_contacts.add(row.id)
            if isinstance(row, DraftPrepItem):
                loaded_prep.add(row.id)

        self.main.add_draft_prep_from_crm([2, 7, 2], crm_library="dealer", session=self.session)
        self.assertEqual(self.session.exec(select(DraftPrepItem.contact_id).order_by(DraftPrepItem.id)).all(),
                         [3, 1, 5, 4, 2, 7])
        self.assertTrue(loaded_contacts.issubset({2, 7}))
        request = Request({"type": "http", "method": "GET", "path": "/", "headers": [], "query_string": b""})
        with patch.object(self.main, "reconcile_queue_state", return_value={"is_paused": False}):
            page = self.main.index(request, session=self.session)
        self.assertEqual([contact.id for contact in page.context["draftable_contacts"]], [7, 5, 4, 3, 2, 1])
        self.assertFalse(loaded_prep)

    def test_crm_prep_library_check_ignores_orphans_and_refuses_cross_library_append(self):
        self.session.add_all([
            Company(id="T", name="First", customer_library=" Terminal "),
            Company(id="S", name="Second", customer_library="terminal"),
            Company(id="D", name="Third", customer_library=""),
            Contact(id=1, company_id="T", email=ALPHA), Contact(id=2, company_id="S", email=ZETA),
            Contact(id=3, company_id="D", email="dealer@handoff.example.org"),
            Contact(id=4, company_id="gone", email="missing@handoff.example.org"),
            DraftPrepItem(contact_id=1), DraftPrepItem(contact_id=4), DraftPrepItem(contact_id=99),
        ])
        self.session.commit()
        self.main.add_draft_prep_from_crm([2], crm_library="terminal", session=self.session)
        response = self.main.add_draft_prep_from_crm([3], crm_library="dealer", session=self.session)
        self.assertIn("another customer library", parse_qs(urlsplit(response.headers["location"]).query)["message"][0])
        self.assertCountEqual(self.session.exec(select(DraftPrepItem.contact_id)), [1, 2, 4, 99])

    def test_dashboard_uses_one_workbench_day_across_sender_time_zones(self):
        now = datetime(2026, 12, 8, 0, 30, tzinfo=timezone.utc)
        sent = now - timedelta(hours=8)  # 00:30 in Shanghai, still yesterday in London and New York.

        def record(sender_id, stamp=sent):
            return SendRecord(company_id="A", contact_id=1, sender_account_id=sender_id, sent_at=stamp,
                              sender_email="sender@example.org", recipient_email=ALPHA, subject="Fixture")

        with (
            patch("app.time_utils.get_settings") as settings,
            patch("app.time_utils.utc_now", return_value=now),
            patch("app.services.queue.utc_now", return_value=now),
        ):
            settings.return_value.app_timezone = "Asia/Shanghai"
            self.assertEqual(self.main._dashboard_stats(self.session)["sent_today"], 0)
            self.session.add_all([
                SenderAccount(id=1, name="UK", email="uk@example.org", smtp_host="local", send_timezone="Europe/London"),
                record(1), record(1, sent - timedelta(hours=1)),
            ])
            self.session.commit()
            self.assertEqual(self.main._dashboard_stats(self.session)["sent_today"], 1)
            self.session.add_all([
                SenderAccount(id=2, name="US", email="us@example.org", smtp_host="local",
                              send_timezone="America/New_York", is_active=False),
                SenderAccount(id=3, name="Example", email=self.main.PLACEHOLDER_SENDER_EMAIL, smtp_host="local"),
                record(2), record(3), record(42), record(None),
            ])
            self.session.commit()
            self.assertEqual(self.main._dashboard_stats(self.session)["sent_today"], 2)
            self.assertEqual([row["sent_today"] for row in self.main._sender_usage(self.session)], [0, 1])
            settings.return_value.app_timezone = "UTC"
            self.assertEqual(self.main._dashboard_stats(self.session)["sent_today"], 0)

    def test_crm_date_includes_the_last_local_microsecond_and_repeated_hour(self):
        for zone, day, next_midnight_utc in (
            ("Asia/Shanghai", "2026-03-08", datetime(2026, 3, 8, 16)),
            ("Asia/Shanghai", "9999-12-31", datetime(9999, 12, 31, 16)),
            ("America/Santiago", "2026-04-04", datetime(2026, 4, 5, 4)),
            ("Africa/Cairo", "2026-10-29", datetime(2026, 10, 29, 22)),
        ):
            with self.subTest(zone=zone), patch.object(self.main, "get_settings") as settings:
                settings.return_value.app_timezone = zone
                gaps = [timedelta(minutes=30), timedelta(microseconds=1), timedelta()]
                companies = [Company(id=str(i), name="Fixture", last_contact_at=next_midnight_utc - gap)
                             for i, gap in enumerate(gaps)]
                contacts = [Contact(company_id=c.id, email=f"demo{c.id}@handoff.example.org") for c in companies]
                selected = self.main._crm_candidate_contacts(
                    self.session, companies, contacts, "contacted", day, day, "", "", "dealer"
                )
                self.assertEqual([contact.company_id for contact in selected], ["0", "1"])

    def test_crm_prep_rechecks_company_and_email_after_selection(self):
        companies = [
            Company(id="A", name="First"), Company(id="B", name="Second"), Company(id="C", name="Third"),
            Company(id="D", name="Locked", is_blacklisted=True), Company(id="E", name="Blocked", status="NO-GO"),
            Company(id="F", name="Answered", status="replied"),
        ]
        contacts = [Contact(id=i, company_id=company.id, email=f"demo{i}@handoff.example.org")
                    for i, company in enumerate(companies, 1)]
        self.session.add_all(companies + contacts)
        self.session.commit()

        def candidates():
            return [contact.id for contact in self.main._crm_candidate_contacts(
                self.session, companies, contacts, "all", "", "", "", "", "dealer"
            )]

        selected = candidates()
        self.assertEqual(selected, [1, 2, 3])
        # Another page imports a NO-GO company and adds a recipient suppression.
        self.main.import_no_go_companies(self.session, ["First"], "fixture.csv")
        self.session.add(Suppression(email=contacts[1].email))
        self.session.commit()
        self.assertEqual(candidates(), [3])
        response = self.main.add_draft_prep_from_crm(selected, crm_library="dealer", session=self.session)
        self.assertEqual(self.session.exec(select(DraftPrepItem.contact_id)).all(), [3])
        message = parse_qs(urlsplit(response.headers["location"]).query)["message"][0]
        self.assertIn("已加入准备区 1 位", message)
        self.assertIn("跳过 2 位", message)

    def test_import_reuses_normalized_emails_without_reactivating_old_contacts(self):
        self.session.add_all([
            Company(id="A", name="One"), Company(id="B", name="Two"),
            Contact(id=1, company_id="A", full_name="Sam", email=ALPHA.upper(), status="unsubscribed"),
            Contact(id=2, company_id="A", email=" CE\u0301LINE@handoff.example.org ", status="paused"),
            Contact(id=3, company_id="B", email=ZETA.upper()),
            ContactRoute(contact_id=1, route_type="email", route_value=ALPHA.upper(),
                         status="suppressed", is_primary=True),
            ContactRoute(contact_id=3, route_type="email", route_value=ZETA, is_primary=True),
        ])
        self.session.commit()
        book = Workbook()
        book.active.append(["company", "full_name", "email"])
        book.active.append(["One", "Sam West", ALPHA])
        book.active.append(["One", None, "céline@handoff.example.org"])
        book.active.append(["Two", "Pat", ZETA])
        payload = BytesIO()
        book.save(payload)
        for _ in range(2):
            report = import_contacts(self.session, payload.getvalue(), "fixture.xlsx")
            self.main._set_draft_prep_contacts(self.session, report["contact_ids"])
            self.assertEqual(report["created_contacts"], 0)
            self.assertEqual(self.session.exec(select(DraftPrepItem.contact_id)).all(), [3])
            self.assertEqual(self.session.get(Contact, 1).status, "unsubscribed")
            self.assertEqual(self.session.get(Contact, 2).status, "paused")
            self.assertEqual(self.session.get(Contact, 3).email, ZETA.upper())
            routes = self.session.exec(select(ContactRoute).order_by(ContactRoute.contact_id)).all()
            self.assertEqual([r.contact_id for r in routes if r.is_primary], [1, 2, 3])
            self.assertEqual([r.route_value for r in routes], [ALPHA.upper(), "céline@handoff.example.org", ZETA])
            self.assertEqual(routes[0].status, "suppressed")
            self.assertEqual(self.session.exec(select(Suppression)).all(), [])

    def test_excel_split_rows_and_reimport_keep_the_recipient(self):
        for emails in ((ZETA, ALPHA), (ALPHA, ZETA), (ALPHA + ", " + ZETA,)):
            book = Workbook()
            book.active.append(["company", "full_name", "email"])
            for email in emails:
                book.active.append(["Synthetic", "Sam West", email])
            payload = BytesIO()
            book.save(payload)
            result = import_contacts(self.session, payload.getvalue(), "fixture.xlsx")
            contact = self.session.exec(select(Contact)).one()
            self.assertEqual(result["contact_ids"], [contact.id])
            self.assertEqual(contact.email, ZETA)
            self.assertEqual(self.routes(), {ZETA: True, ALPHA: False})
            self.assertEqual(self.crm(), ZETA)

    def test_json_alias_for_existing_contact_keeps_its_email(self):
        company = Company(name="Synthetic")
        self.session.add(company)
        self.session.flush()
        contact = Contact(company_id=company.id, full_name="Sam West", email=ZETA)
        self.session.add(contact)
        self.session.commit()
        data = {"batch_id": "test", "source_system": "fixture", "contacts": [
            {"company": company.name, "full_name": "Sam West", "email": ALPHA, "priority_roll_status": "ready"},
        ]}
        for address in (ZETA, ZETA.upper()):
            contact.email = address
            self.session.commit()
            import_bd_json_candidates(self.session, json.dumps(data).encode())
            self.assertEqual(self.session.exec(select(Contact)).one().email, address)
            self.assertEqual(self.routes(), {ZETA: True, ALPHA: False})
            self.assertEqual(self.crm(), ZETA)

    def test_edit_with_existing_draft_keeps_company_and_cc_across_libraries(self):
        from app.models import EmailDraft, EmailTemplate
        from app.services import importer, queue

        terminal = Company(id="T", name="Twin", customer_library="terminal")
        dealer = Company(id="D", name="Twin", customer_library="dealer")
        contact = Contact(id=1, company_id="T", full_name="Sam", email=ALPHA)
        template = EmailTemplate(name="Fixture", subject="Hello", body_html="<p>{{ contact_name }}</p>", cc_enabled=True)
        self.session.add_all([
            dealer, terminal, contact, template,
            Contact(company_id="D", email="sales@handoff.example.org"),
            Contact(company_id="T", email="info@handoff.example.org"),
            EmailDraft(company_id="T", contact_id=1, subject="Earlier", body_html="<p>Earlier</p>"),
        ])
        self.session.commit()
        self.main.add_draft_prep_from_crm([1], crm_library="terminal", session=self.session)
        self.main.update_draft_prep_contact(
            1, company="Twin", full_name="Sam West", email=ALPHA, position="", country="UK",
            region="", priority="A", session=self.session,
        )
        self.assertEqual((contact.company_id, terminal.country, dealer.country), ("T", "UK", None))
        with patch.object(queue, "validate_contact_email",
                          side_effect=lambda email, **kw: importer.validate_contact_email(email, check_deliverability=False)):
            self.main.generate_drafts_batch(template.id, [1], session=self.session)
        draft = self.session.exec(select(EmailDraft)).one()
        self.assertEqual((draft.company_id, draft.cc_emails), ("T", "info@handoff.example.org"))
        self.assertIn(b"Sam West", self.main.saved_draft_preview(draft.id, session=self.session).body)

    def test_reassignment_to_ambiguous_company_does_not_move_contact(self):
        contact = Contact(id=1, company_id="old", full_name="Sam", email=ALPHA)
        self.session.add_all([
            Company(id="old", name="Original"), contact,
            Company(id="D", name="Twin"), Company(id="T", name="Twin", customer_library="terminal"),
        ])
        self.session.commit()
        response = self.main.update_draft_prep_contact(
            1, company="Twin", full_name="Changed", email=ZETA, position="", country="UK",
            region="", priority="A", session=self.session,
        )
        self.assertIn("同名", unquote(response.headers["location"]))
        self.assertEqual((contact.company_id, contact.email, contact.full_name), ("old", ALPHA, "Sam"))
        self.assertTrue(all(c.country is None for c in self.session.exec(select(Company))))

    def test_manual_edit_keeps_other_channel_and_route_history(self):
        fields = dict(company="Synthetic", full_name="Sam West", position="", country="",
                      region="", priority="B", session=self.session)
        self.main.add_draft_prep_contact(email=ALPHA, **fields)
        contact = self.session.exec(select(Contact)).one()
        old = self.session.exec(select(ContactRoute)).one()
        old.status = "suppressed"
        phone = ContactRoute(contact_id=contact.id, route_type="phone", route_value="+12025550123", is_primary=True)
        self.session.add(phone)
        self.session.commit()
        self.main.update_draft_prep_contact(contact_id=contact.id, email=ZETA, **fields)
        self.assertEqual(self.routes(), {ZETA: True, ALPHA: False})
        self.assertEqual((old.status, old.source, old.raw_cell), ("suppressed", "manual", ALPHA))
        self.assertTrue(phone.is_primary)
        self.assertEqual(self.crm(expected_badges=2), phone.route_value)

    def bounced_fields(self):
        self.session.add_all([
            BounceRecord(recipient_email=ALPHA.upper(), mailbox_uid="1"),
            Suppression(email=ALPHA.upper(), reason="hard bounce"),
        ])
        self.session.commit()
        return dict(company="Synthetic", full_name="Sam West", position="", country="",
                    region="", priority="B", session=self.session)

    def test_manual_add_does_not_recreate_removed_bounce_contacts(self):
        fields = self.bounced_fields()
        for email in (ALPHA, ALPHA.upper()):
            response = self.main.add_draft_prep_contact(email=email, **fields)
            self.assertIn("suppressed", response.headers["location"])
        for model in (Company, Contact, ContactRoute, DraftPrepItem):
            self.assertFalse(self.session.exec(select(model)).all())
        self.assertEqual(self.session.exec(select(Suppression.reason)).one(), "hard bounce")
        self.assertEqual(self.session.exec(select(BounceRecord.mailbox_uid)).one(), "1")

    def test_scan_notice_distinguishes_suppression_from_actual_cleanup(self):
        from app.services.bounce_scanner import BounceScanResult

        self.bounced_fields()
        self.session.add_all([
            Company(id="one", name="Synthetic"),
            Contact(company_id="one", email=ALPHA),
            SenderAccount(name="Fixture", email="sender@example.invalid", smtp_host="example.invalid"),
        ])
        self.session.commit()
        # Clean a previously suppressed address, then scan a bounce with no current route.
        for suppressed, removed in [(0, 1), (1, 0)]:
            scan = BounceScanResult(scanned_messages=1, detected_bounces=suppressed, suppressed_emails=suppressed)
            with patch("app.services.bounce_scanner.scan_sender_bounces", return_value=scan), \
                    patch("app.services.bounce_scanner.bounce_log_path", return_value="bounce_scan.log"):
                response = self.main.scan_bounces_now(self.session)
            notice = unquote(response.headers["location"])
            self.assertIn(f"本次抑制 {suppressed} 个", notice)
            self.assertIn(f"实际剔除邮箱 {removed} 个", notice)

    def test_crm_no_go_counts_and_search_match_the_existing_company_rule_in_both_libraries(self):
        companies = [
            Company(id="A", name="Sample one", customer_library="dealer", status=" PaUsEd "),
            Company(id="B", name="Sample two", customer_library="terminal", status="  no_go  "),
            Company(id="C", name="Sample three", customer_library="terminal", status="\tREPLIED\r"),
            Company(id="D", name="Sample four", customer_library="dealer", is_blacklisted=True),
            Company(id="E", name="Sample five", customer_library="terminal", status="new"),
            Company(id="F", name="Sample six", customer_library="dealer", status="not blocked"),
        ]
        self.session.add_all(companies)
        self.session.commit()
        expected = {company.id for company in companies if self.main.is_no_go_company(company)}
        self.assertEqual(expected, {"A", "B", "C", "D"})
        request = Request({"type": "http", "method": "GET", "path": "/crm", "headers": []})
        for library, active in (("dealer", "F"), ("terminal", "E")):
            page = self.main.crm_page(request, library=library, no_go_query="Sample", session=self.session)
            self.assertEqual(page.context["no_go_count"], len(expected))
            self.assertEqual({row.id for row in page.context["no_go_results"]}, expected)
            self.assertEqual(page.context["company_total"], 1)
            self.assertEqual([row.id for row in page.context["companies"]], [active])

    def test_no_go_upload_keeps_the_crm_library_on_success_and_error(self):
        request = Request({"type": "http", "method": "GET", "path": "/crm", "headers": [], "query_string": b""})
        html = self.main.crm_page(request, library="dealer", session=self.session).body.decode()
        form = html.split('action="/crm/no-go/import"', 1)[1].split("</form>", 1)[0]
        self.assertIn('name="library" value="dealer"', form)
        for library, data, message in (
            ("dealer", b"company\nFixture", "导入完成"),
            ("dealer", b"company\n", "没有找到公司名称"),
            ("terminal", b"company\nFixture", "导入完成"),
            ("dealer&other=1", b"company\n", "没有找到公司名称"),
        ):
            upload = UploadFile(BytesIO(data), filename="example.csv")
            response = asyncio.run(self.main.import_no_go_company_list(upload, library=library, session=self.session))
            target = urlsplit(response.headers["location"])
            self.assertEqual((target.netloc, target.path), ("", "/crm"))
            query = parse_qs(target.query)
            self.assertIn(message, query.pop("message")[0])
            self.assertEqual(query, {"library": [library]} if library in {"terminal", "dealer"} else {})

    def test_redirect_feedback_preserves_special_characters_and_existing_filters(self):
        message = "Sales + 北部 & London #1 (A%20B)/bounce_scan.log"
        for response, path, filters in [
            (self.main._redirect(message), "/", {}),
            (self.main._redirect_to("/send-records", message), "/send-records", {}),
            (self.main._redirect_to("/crm?library=dealer", message), "/crm", {"library": ["dealer"]}),
        ]:
            target = urlsplit(response.headers["location"])
            self.assertEqual((response.status_code, target.path, target.fragment), (303, path, ""))
            self.assertEqual(parse_qs(target.query), {**filters, "message": [message]})

    def test_manual_edit_keeps_working_address_when_new_address_would_be_removed(self):
        from app.services.bounce_scanner import cleanup_bounced_contacts

        fields = self.bounced_fields()
        self.main.add_draft_prep_contact(email=ZETA, **fields)
        contact = self.session.exec(select(Contact)).one()
        fields["full_name"] = "Changed Name"
        response = self.main.update_draft_prep_contact(contact_id=contact.id, email=ALPHA, **fields)
        self.assertIn("suppressed", response.headers["location"])
        self.assertEqual(cleanup_bounced_contacts(self.session)["emails_removed"], 0)
        self.assertEqual((contact.email, contact.full_name, contact.status), (ZETA, "Sam West", "active"))
        self.assertEqual(self.routes(), {ZETA: True})
        self.assertEqual(self.session.exec(select(DraftPrepItem.contact_id)).one(), contact.id)

    def test_manual_bounce_guard_requires_both_history_and_permanent_exact_rule(self):
        fields = self.bounced_fields()
        hold = self.session.exec(select(Suppression)).one()
        hold.expires_at = utc_now() + timedelta(days=1)
        self.session.add_all([Suppression(email="@handoff.example.org"), Suppression(email=ZETA)])
        self.session.commit()
        self.main.add_draft_prep_contact(email=ALPHA, **fields)
        contact = self.session.exec(select(Contact)).one()
        self.main.update_draft_prep_contact(contact_id=contact.id, email=ZETA, **fields)
        self.assertEqual(contact.email, ZETA)
        self.session.delete(hold)
        self.session.commit()
        self.main.update_draft_prep_contact(contact_id=contact.id, email=ALPHA, **fields)
        self.assertEqual(contact.email, ALPHA)

    def test_edit_opened_before_bounce_cleanup_leaves_new_email_available_for_manual_add(self):
        from app.services.bounce_scanner import cleanup_bounced_contacts

        fields = dict(company="Synthetic", full_name="Sam West", position="", country="",
                      region="", priority="B", session=self.session)
        self.main.add_draft_prep_contact(email=ALPHA, **fields)
        old = self.session.exec(select(Contact)).one()
        self.bounced_fields()
        self.assertEqual(cleanup_bounced_contacts(self.session)["emails_removed"], 1)
        removed = old.email
        response = self.main.update_draft_prep_contact(contact_id=old.id, email=ZETA, **fields)
        self.assertIn("手动添加客户", unquote(response.headers["location"]))
        self.assertEqual((old.email, old.status), (removed, "bounced_email_removed"))
        self.assertFalse(self.routes())

        self.main.add_draft_prep_contact(email=ZETA, **fields)
        self.assertEqual(cleanup_bounced_contacts(self.session)["emails_removed"], 0)
        new = self.session.exec(select(Contact).where(Contact.email == ZETA)).one()
        self.assertNotEqual(new.id, old.id)
        self.assertEqual((new.company_id, new.status), (old.company_id, "active"))
        self.assertEqual(self.session.exec(select(DraftPrepItem.contact_id)).one(), new.id)
        self.assertEqual(self.routes(), {ZETA: True})

    def test_bounce_committed_during_edit_rolls_back_the_whole_form(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        engine = create_engine(f"sqlite:///{(Path(folder.name) / 'edit.sqlite').as_posix()}")
        self.addCleanup(engine.dispose)
        SQLModel.metadata.create_all(engine)
        with Session(engine) as session:
            session.add_all([Company(id="one", name="Original"),
                             Contact(id=1, company_id="one", email=ALPHA)])
            session.commit()
            scanned = False

            @event.listens_for(engine, "before_cursor_execute")
            def scan_before_first_write(_conn, _cursor, sql, *_args):
                nonlocal scanned
                if scanned or not sql.startswith(("INSERT ", "UPDATE ")):
                    return
                scanned = True
                with Session(engine) as scanner:
                    scanner.get(Contact, 1).status = "bounced"
                    scanner.add(BounceRecord(recipient_email=ALPHA, mailbox_uid="1"))
                    scanner.add(Suppression(email=ALPHA, reason="hard bounce"))
                    scanner.commit()

            response = self.main.update_draft_prep_contact(
                contact_id=1, company="New", full_name="Sam West", email=ZETA,
                position="", country="", region="", priority="B", session=session,
            )
            self.assertTrue(scanned)
            self.assertIn("手动添加客户", unquote(response.headers["location"]))
        with Session(engine) as check:
            contact = check.get(Contact, 1)
            self.assertEqual((contact.status, contact.email, contact.company_id), ("bounced", ALPHA, "one"))
            self.assertEqual(check.exec(select(Company.name)).one(), "Original")
            self.assertFalse(check.exec(select(ContactRoute)).all())

    def test_legacy_primary_routes_display_the_exact_recipient_before_similar_addresses(self):
        email = "straße@handoff.example.org"
        other = "strasse@handoff.example.org"
        self.session.add_all([
            Company(id="old", name="Synthetic"),
            Contact(id=1, company_id="old", email=email),
            ContactRoute(contact_id=1, route_type="email", route_value=other, is_primary=True),
            ContactRoute(contact_id=1, route_type="email", route_value=email, is_primary=True),
        ])
        self.session.commit()
        self.assertEqual(self.crm(expected_badges=1), email)
        self.assertEqual(self.routes(), {email: True, other: True})
        self.assertFalse(self.session.dirty)

    def test_legacy_routes_are_displayed_without_rewriting_history(self):
        company = Company(name="Synthetic")
        self.session.add(company)
        self.session.flush()
        contact = Contact(company_id=company.id, full_name="Sam West", email=ZETA)
        self.session.add(contact)
        self.session.flush()
        for email in (ALPHA, ZETA):
            self.session.add(ContactRoute(contact_id=contact.id, route_type="email", route_value=email, is_primary=True))
        self.session.commit()
        self.assertEqual(self.crm(expected_badges=1), ZETA)
        self.assertFalse(self.session.dirty)
        self.assertEqual(self.routes(), {ZETA: True, ALPHA: True})
        contact.status = "bounced_email_removed"
        contact.email = "removed-bounce-contact-1@invalid.invalid"
        self.session.commit()
        self.assertEqual(self.crm(), ALPHA)
        self.assertFalse(self.session.dirty)


if __name__ == "__main__":
    unittest.main()
