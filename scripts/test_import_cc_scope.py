"""Protected workbook addresses stay out of CC for this draft preparation."""
import asyncio
from io import BytesIO
import json
import unittest
from unittest.mock import patch

from fastapi import Request, UploadFile
from openpyxl import Workbook
from sqlmodel import Session, select

from app.models import AppSetting, Company, Contact, ContactRoute, DraftPrepItem, EmailTemplate, Suppression
from app.services import importer
from scripts.workbench_case import WorkbenchCase


SALES = "sales@handoff.example.org"
INFO = "info@handoff.example.org"
ZETA = "zeta@handoff.example.org"
SAM = ("Synthetic", ZETA, "new")
BLOCKED = ("Synthetic", SALES, "unsubscribed")


class ImportCCScopeTests(WorkbenchCase):
    def upload(self, *rows, ordinary=False, full_name="Sam West"):
        book = Workbook()
        book.active.title = "Contacts" if ordinary else "ready_import"
        book.active.append(importer.CONVERTER_COLUMNS)
        for company, email, status in rows:
            book.active.append([company, "", "", full_name, "", email, "", "", "", status, "", ""])
        payload = BytesIO()
        book.save(payload)
        payload.seek(0)
        with Session(self.engine) as session:
            asyncio.run(self.main.import_file(UploadFile(payload, filename="fixture.xlsx"), session=session))
            return {session.get(Contact, i).email: i for i in session.exec(select(DraftPrepItem.contact_id))}

    def generate(self, contact_id, fallback=None):
        # Load queue only after the test settings are installed by setUpClass.
        from app.services import queue

        with Session(self.engine) as session:
            template = session.exec(select(EmailTemplate)).first()
            if template is None:
                template = EmailTemplate(name="Fixture", subject="Hello", body_html="<p>Test</p>", cc_enabled=True)
            template.cc_emails = fallback
            session.add(template)
            session.commit()
            with (
                patch.object(queue, "_delivery_mode", return_value="dry_run"),
                patch.object(queue, "validate_contact_email",
                             side_effect=lambda email, **kw: importer.validate_contact_email(email, check_deliverability=False)),
            ):
                result = self.main.generate_drafts_batch(template.id, [contact_id], session=session)
            self.assertEqual(result["stats"]["auto_approved"], 1)
        with Session(self.engine) as session:
            request = Request({"type": "http", "method": "GET", "path": "/", "headers": [], "query_string": b""})
            page = self.main.index(request, session=session)
            draft = next(d for d in page.context["approved_drafts"] if d.contact_id == contact_id)
            contact = page.context["contact_by_id"][contact_id]
            self.assertFalse(page.context["queue_drafts"])
            self.assertFalse(session.exec(select(Suppression)).all())
            return draft.cc_emails, queue.approved_inputs(session, draft, contact, "dry_run")["cc"]

    def scope(self):
        with Session(self.engine) as session:
            setting = session.exec(select(AppSetting).where(AppSetting.key == "draft_prep_cc_exclusions")).one_or_none()
            if not setting:
                return None
            self.assertNotIn("@", setting.value)
            return json.loads(setting.value)

    def test_encoded_link_respects_exact_suppression_without_blocking_a_domain_peer(self):
        with Session(self.engine) as session:
            self.main.add_suppression("o'connor@handoff.example.org", reason="fixture", session=session)
        ids = self.upload(("First", "mailto:O%27Connor@handoff.example.org?subject=Demo", "new"),
                          ("Second", "mailto:research%26team@handoff.example.org", "new"))
        self.assertEqual(list(ids), ["research&team@handoff.example.org"])

    def test_active_historical_cc_and_template_cannot_restore_excluded_address_on_refresh(self):
        self.upload(("Synthetic", SALES, "active"))
        contact_id = self.upload(SAM, BLOCKED)[ZETA]
        self.assertEqual(self.generate(contact_id), (None, []))
        self.upload(SAM, ordinary=True)
        self.assertEqual(self.generate(contact_id), (SALES, [SALES]))
        self.upload(SAM, BLOCKED)
        self.assertEqual(self.generate(contact_id, SALES), (None, []))
        self.assertIsNone(self.scope())

    def test_one_normalized_exclusion_set_covers_both_batches_and_preserves_allowed_cc(self):
        other = "other@handoff.example.org"
        protected = f"Sales <{SALES.upper()}>; mailto:{other}?subject=Test"
        ids = self.upload(SAM, ("Another", "pat@handoff.example.org", "new"),
                          ("Third", protected, "unsubscribed"))
        first, second = ids.values()
        self.assertCountEqual(self.scope()["ids"], [first, second])
        self.assertEqual(len(self.scope()["hashes"]), 2)
        self.assertEqual(self.generate(first, SALES + "; " + INFO), (INFO, [INFO]))
        self.assertEqual(self.scope()["ids"], [second])
        self.assertEqual(self.generate(second, other), (None, []))
        self.assertIsNone(self.scope())

    def test_secondary_routes_do_not_reassign_inactive_foreign_or_ambiguous_contacts(self):
        old, peer, foreign, duplicate = [f"{name}@handoff.example.org" for name in ("old", "pat", "lee", "alex")]
        with Session(self.engine) as session:
            session.add_all([
                Company(id="new", name="Synthetic"), Company(id="old", name="Other", customer_library="terminal"),
                Contact(company_id="new", email=old.upper(), status="unsubscribed", full_name="Former"),
                Contact(company_id="new", email=peer, full_name="Pat"),
                Contact(company_id="old", email=foreign),
                Contact(company_id="new", email=duplicate, full_name="Alex"),
                Contact(company_id="old", email=duplicate.upper(), status="paused"),
            ])
            session.commit()
        row = ("Synthetic", ";".join((ZETA, old, foreign, duplicate, peer)), "new")
        for _ in range(2):
            contact_id = self.upload(row, full_name="")[ZETA]
            with Session(self.engine) as session:
                routes = session.exec(select(ContactRoute.route_value).where(ContactRoute.contact_id == contact_id))
                self.assertCountEqual(routes, [ZETA, peer])
                self.assertEqual(session.exec(select(Contact.status).where(Contact.email == old.upper())).one(), "unsubscribed")
            self.assertEqual(self.generate(contact_id), (peer, [peer]))

    def test_old_cc_routes_and_template_cannot_restore_inactive_or_ambiguous_owner(self):
        peer = "peer@handoff.example.org"
        with Session(self.engine) as session:
            session.add_all([
                Company(id="new", name="Synthetic"), Company(id="old", name="Other", customer_library="terminal"),
                Contact(id=1, company_id="new", email=ZETA, full_name="Team"),
                Contact(company_id="new", email=SALES),
                Contact(company_id="old", email=SALES.upper(), status="unsubscribed"),
                Contact(company_id="old", email=INFO.upper(), status="paused"),
                Contact(company_id="old", email=peer),
                ContactRoute(contact_id=1, route_type="email", route_value=f"Former <{INFO}>"),
            ])
            session.commit()
        for _ in range(2):
            contact_id = self.upload(SAM, full_name="")[ZETA]
            self.assertEqual(self.generate(contact_id, f"{SALES}; {INFO}; {peer}"), (peer, [peer]))
        with Session(self.engine) as session:
            old = select(ContactRoute.status).where(ContactRoute.route_value == f"Former <{INFO}>")
            self.assertEqual(session.exec(old).one(), "active")

    def test_cc_compares_idn_owners_without_folding_distinct_mailboxes(self):
        unrelated = "untouched@xn--fa-hia.handoff.example.org"
        peer = "strasse@handoff.example.org"
        with Session(self.engine) as session:
            session.add_all([
                Company(id="old", name="Other"),
                Contact(company_id="old", email=" JoSE\u0301@xn--fa-hia.handoff.example.org ", status="paused"),
                Contact(company_id="old", email="straße@handoff.example.org", status="unsubscribed"),
                Contact(company_id="old", email=unrelated),
            ])
            session.commit()
        contact_id = self.upload(SAM)[ZETA]
        with patch.object(self.main, "_cc_owner_companies", wraps=self.main._cc_owner_companies) as owners:
            self.assertEqual(self.generate(contact_id), (None, []))
            owners.assert_not_called()
        self.upload(SAM)
        with patch.object(self.main, "email_match_key", wraps=importer.email_match_key) as key:
            self.assertEqual(self.generate(contact_id, f"josé@faß.handoff.example.org; {peer}"), (peer, [peer]))
            self.assertNotIn(unrelated, [call.args[0] for call in key.call_args_list])

    def test_clear_remove_and_replacement_do_not_affect_later_manual_selection(self):
        self.upload(("Synthetic", SALES, "active"))
        for action in ("clear", "remove", "replace"):
            with self.subTest(action=action):
                contact_id = self.upload(SAM, BLOCKED)[ZETA]
                self.assertIsNotNone(self.scope())
                with Session(self.engine) as session:
                    if action == "clear":
                        self.main.clear_draft_prep(session=session)
                    elif action == "remove":
                        self.main.remove_draft_prep_contact(contact_id, session=session)
                    else:
                        self.upload(SAM, ordinary=True)
                    self.assertIsNone(self.scope())
                    self.main.add_draft_prep_from_crm([contact_id], crm_library="dealer", session=session)
                self.assertEqual(self.generate(contact_id), (SALES, [SALES]))


if __name__ == "__main__":
    unittest.main()
