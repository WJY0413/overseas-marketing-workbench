"""Offline production MIME round-trip. Run as python -m benchmarks.campaign_images."""
import hashlib
import json
import re
import tempfile
from collections import Counter
from email import policy
from email.parser import BytesParser
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from sqlmodel import Session, SQLModel, create_engine

from app.models import Contact, EmailDraft, SenderAccount
from app.services import inline_images, mailer
from benchmarks.campaign_dataset import campaign


def main():
    if not __debug__:
        raise RuntimeError("Assertions must be enabled")
    counts = Counter()
    by_sender = Counter()
    unique = {}
    stats = Counter()

    class Sink:
        def __init__(self, host, port, **kwargs):
            assert (host, port) == ("mock.invalid", 465)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def login(self, username, password):
            assert username == row.sender and password == "fixture"

        def send_message(self, message):
            raw = message.as_bytes(policy=policy.SMTP)
            parsed = BytesParser(policy=policy.default).parsebytes(raw)
            assert str(parsed["To"]) == row.recipient and parsed["From"].addresses[0].addr_spec == row.sender
            assert parsed["Subject"] == row.subject and not parsed["Cc"] and not parsed["Bcc"]
            html = parsed.get_body(("html",)).get_content()
            assert row.opening in html and row.opening in parsed.get_body(("plain",)).get_content()
            assert "wb-inline:" not in html and "data:image/" not in html
            parts = [p for p in parsed.walk() if p.get_content_maintype() == "image"]
            images = {p["Content-ID"].strip("<>"): hashlib.sha256(p.get_payload(decode=True)).hexdigest()
                      for p in parts}
            keys = re.findall(r'src="cid:([^"]+)"', html)
            assert tuple(images[k] for k in keys) == row.image_sha256
            assert len(parts) == len(images) == len(set(row.image_sha256))
            counts[row.mode] += 1
            by_sender[row.sender_id] += 1
            stats["references"] += len(keys)
            stats["mime_images"] += len(images)
            stats["largest_message_bytes"] = max(stats["largest_message_bytes"], len(raw))
            stats["decoded_bytes"] += sum(map(len, row.images))
            unique.update(zip(row.image_sha256, map(len, row.images)))
            return {}

    with (
        tempfile.TemporaryDirectory() as root,
        patch("socket.socket.connect", side_effect=AssertionError("Offline only")),
        patch.object(mailer.smtplib, "SMTP_SSL", Sink),
        patch.object(mailer.smtplib, "SMTP", side_effect=AssertionError("Unexpected transport")),
        patch.object(mailer.ssl, "create_default_context", new=lambda: None),
        patch.object(mailer, "decrypt_secret", new=lambda _: "fixture"),
        patch.object(mailer, "get_settings", new=lambda: SimpleNamespace(
            dry_run_email=False, enable_open_tracking=False)),
    ):
        engine = create_engine("sqlite:///" + str(Path(root) / "mixed.db"))
        SQLModel.metadata.create_all(engine)
        with Session(engine) as session:
            for row in campaign():
                body = inline_images.compact(session, row.body_html)
                assert inline_images.expand(body, session.connection()) == row.body_html
                contact = Contact(company_id="test", email=row.recipient)
                session.add(contact)
                session.flush()
                draft = EmailDraft(company_id="test", contact_id=contact.id, body_html=body,
                                   body_text=row.body_text, subject=row.subject)
                sender = SenderAccount(name="Mock", email=row.sender, smtp_host="mock.invalid",
                                       smtp_port=465, smtp_password_encrypted="fixture")
                session.add(draft)
                assert mailer.send_draft(session, draft, sender, before_send=lambda: None,
                                         attachment_hashes=[]) == "sent"
                if row.index % 50 == 0:
                    session.commit()
            inline_images.prune(session)
            db = session.connection()
            assert dict(db.exec_driver_sql("SELECT digest,length(payload) FROM draft_images").all()) == unique
            stats["stored_images"] = len(unique)
            stats["stored_bytes"] = sum(unique.values())
            db.exec_driver_sql("DELETE FROM email_drafts")
            inline_images.prune(session)
            assert db.exec_driver_sql("SELECT count(*) FROM draft_images").scalar() == 0
        engine.dispose()
    assert by_sender == {i: 250 for i in range(1, 5)}
    print(json.dumps(dict(by_sender=by_sender, counts=counts, **stats), indent=2))


if __name__ == "__main__":
    main()
