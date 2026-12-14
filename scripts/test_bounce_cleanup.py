"""Interleave a local edit with bounce cleanup in a temporary SQLite database."""

import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path

from sqlalchemy import event
from sqlmodel import SQLModel, Session, create_engine, select

from app.models import BounceRecord, Company, Contact, ContactRoute, DraftPrepItem, EmailDraft, Suppression
from app.time_utils import utc_now


class BounceCleanupTests(unittest.TestCase):
    def test_cleanup_rechecks_recipient_and_company_before_writing(self):
        from app.services.bounce_scanner import cleanup_bounced_contacts

        with tempfile.TemporaryDirectory() as root, ExitStack() as cleanup:
            engine = create_engine(f"sqlite:///{(Path(root) / 'fixture.sqlite').as_posix()}")
            cleanup.callback(engine.dispose)
            SQLModel.metadata.create_all(engine)
            old = "former@example.invalid"
            with Session(engine) as session:
                session.add_all([
                    Company(id="one", name="Fixture", status="bounced"),
                    Contact(id=1, company_id="one", email=old, status="bounced"),
                    BounceRecord(recipient_email=old, mailbox_uid="1"),
                    Suppression(email=old, reason="hard bounce"),
                ])
                session.commit()

            edited = False

            @event.listens_for(engine, "before_cursor_execute")
            def edit_before_first_write(_conn, _cursor, sql, *_args):
                nonlocal edited
                if edited or not sql.startswith(("UPDATE ", "DELETE ")):
                    return
                edited = True
                with Session(engine) as writer:
                    writer.get(Company, "one").status = "unsubscribed"
                    contact = writer.get(Contact, 1)
                    contact.email, contact.status = "replacement@example.invalid", "active"
                    writer.add_all([
                        ContactRoute(contact_id=1, route_type="email", route_value=contact.email),
                        DraftPrepItem(contact_id=1),
                        EmailDraft(company_id="one", contact_id=1, subject="Replacement", body_html="New",
                                   status="queued", approved_at=utc_now(), scheduled_at=utc_now()),
                    ])
                    writer.commit()

            with Session(engine) as session:
                stats = cleanup_bounced_contacts(session)
            self.assertTrue(edited)
            with Session(engine) as check:
                contact = check.get(Contact, 1)
                self.assertEqual(check.get(Company, "one").status, "unsubscribed")
                self.assertEqual((contact.email, contact.status), ("replacement@example.invalid", "active"))
                self.assertEqual(check.exec(select(ContactRoute.route_value)).one(), contact.email)
                self.assertEqual(check.exec(select(DraftPrepItem.contact_id)).one(), 1)
                draft = check.exec(select(EmailDraft)).one()
                self.assertEqual(draft.status, "queued")
                self.assertIsNotNone(draft.approved_at)
                self.assertEqual(check.exec(select(Suppression.email)).one(), old)
                self.assertEqual(stats["emails_removed"], 0)

    def test_history_is_checked_in_batches_even_when_most_routes_are_gone(self):
        from app.services.bounce_scanner import cleanup_bounced_contacts

        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        SQLModel.metadata.create_all(engine)
        with Session(engine) as session:
            session.add(Company(id="one", name="Fixture"))
            for i in range(501):
                address = f"bounce-{i:03}@example.invalid"
                session.add(BounceRecord(recipient_email=address, mailbox_uid=str(i)))
                session.add(Suppression(email=address.upper()))
            session.add(Contact(id=1, company_id="one", email=address))
            session.commit()
            reads = []

            @event.listens_for(engine, "before_cursor_execute")
            def count_reads(_conn, _cursor, sql, *_args):
                if sql.startswith("SELECT"):
                    reads.append(sql)

            stats = cleanup_bounced_contacts(session)
            self.assertEqual(stats["emails_removed"], 1)
            self.assertLess(len(reads), 12)
            self.assertEqual(session.get(Contact, 1).status, "bounced_email_removed")
            reads.clear()
            self.assertEqual(cleanup_bounced_contacts(session)["emails_removed"], 0)
            self.assertLess(len(reads), 10)
