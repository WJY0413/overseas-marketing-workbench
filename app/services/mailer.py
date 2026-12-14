import os
import hashlib
import base64
import json
import mimetypes
import re
import smtplib
import ssl
from email.message import EmailMessage
from pathlib import Path
from uuid import uuid4

from sqlmodel import Session

from app.config import get_settings
from app.models import Contact, EmailDraft, SenderAccount
from app.services.render_validation import validate_rendered_message
from app.services.secrets import decrypt_secret
from app.services.delivery_outcome import DeliveryUncertainError, PreSendBlockedError


def parse_attachment_paths(value: str | None) -> list[str]:
    if not value:
        return []
    text = value.strip()
    if not text:
        return []
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        parsed = re.split(r"[\r\n;]+", text)
    if isinstance(parsed, str):
        parsed = [parsed]
    if not isinstance(parsed, list):
        return []
    paths: list[str] = []
    seen: set[str] = set()
    for item in parsed:
        path = str(item).strip().strip('"').strip("'")
        if not path or path in seen:
            continue
        seen.add(path)
        paths.append(path)
    return paths


def serialize_attachment_paths(value: str | list[str] | None) -> str | None:
    if isinstance(value, list):
        paths = parse_attachment_paths(json.dumps(value, ensure_ascii=False))
    else:
        paths = parse_attachment_paths(value)
    return json.dumps(paths, ensure_ascii=False) if paths else None


def validate_attachment_paths(value: str | None) -> list[str]:
    issues: list[str] = []
    for item in parse_attachment_paths(value):
        path = Path(item).expanduser()
        if not path.exists():
            issues.append(f"Attachment not found: {item}")
        elif not path.is_file():
            issues.append(f"Attachment path is not a file: {item}")
    return issues


def verified_attachments(value: str | None, hashes: list[str]):
    """Verify the actual bytes used by both transports, including during a file swap."""
    paths = parse_attachment_paths(value)
    if len(paths) != len(hashes):
        raise PreSendBlockedError("Attachment list changed.")
    for item, expected in zip(paths, hashes):
        path = Path(item).expanduser()
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise PreSendBlockedError(f"Attachment unavailable: {item}") from exc
        if hashlib.sha256(data).hexdigest() != expected:
            raise PreSendBlockedError(f"Attachment changed: {item}")
        yield path.name, data


def _add_file_attachments(msg: EmailMessage, value: str | None, hashes: list[str]) -> int:
    attached = 0
    for name, data in verified_attachments(value, hashes):
        content_type, _ = mimetypes.guess_type(name)
        if content_type:
            maintype, subtype = content_type.split("/", 1)
        else:
            maintype, subtype = "application", "octet-stream"
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=name)
        attached += 1
    return attached


def _read_env_value(key: str) -> str:
    value = os.getenv(key, "")
    if value:
        return value
    env_path = Path(".env")
    if not key or not env_path.exists():
        return ""
    for line in env_path.read_text(encoding="utf-8").splitlines():
        if line.strip().startswith("#") or "=" not in line:
            continue
        current_key, current_value = line.split("=", 1)
        if current_key.strip() == key:
            return current_value.strip().strip('"').strip("'")
    return ""


def add_open_pixel(body_html: str, tracking_id: str) -> str:
    base = get_settings().public_base_url.rstrip("/")
    pixel = (
        f'<img src="{base}/tracking/open/{tracking_id}.png" width="1" height="1" '
        'style="display:none" alt="" />'
    )
    if "</body>" in body_html.lower():
        return body_html.replace("</body>", f"{pixel}</body>")
    return f"{body_html}\n{pixel}"


def _prepare_inline_images(body_html: str) -> tuple[str, list[dict[str, str | bytes]]]:
    inline_images: list[dict[str, str | bytes]] = []

    def replace_data_image(match: re.Match[str]) -> str:
        prefix = match.group("prefix")
        content_type = match.group("content_type").lower()
        payload = re.sub(r"\s+", "", match.group("payload"))
        suffix = match.group("suffix")
        try:
            image_bytes = base64.b64decode(payload, validate=True)
        except ValueError:
            return match.group(0)
        maintype, subtype = content_type.split("/", 1)
        if subtype == "jpg":
            subtype = "jpeg"
        cid = f"template-image-{uuid4().hex}"
        inline_images.append(
            {
                "cid": cid,
                "data": image_bytes,
                "maintype": maintype,
                "subtype": subtype,
            }
        )
        return f"{prefix}cid:{cid}{suffix}"

    html = re.sub(
        r"(?P<prefix><img\b[^>]*\bsrc=[\"'])data:(?P<content_type>image/(?:png|jpe?g|gif|webp));base64,(?P<payload>[^\"']+)(?P<suffix>[\"'][^>]*>)",
        replace_data_image,
        body_html,
        flags=re.IGNORECASE,
    )
    return html, inline_images


def send_draft(session: Session, draft: EmailDraft, sender: SenderAccount, *, before_send, attachment_hashes: list[str]) -> str:
    contact = session.get(Contact, draft.contact_id)
    if contact is None:
        raise RuntimeError("Contact not found.")
    validate_rendered_message(
        subject=draft.subject,
        body_html=draft.body_html,
        body_text=draft.body_text,
        recipient_email=contact.email,
        cc_emails=draft.cc_emails,
    )

    html = draft.body_html
    if get_settings().enable_open_tracking and sender.enable_open_tracking:
        html = add_open_pixel(html, draft.tracking_id)

    if get_settings().dry_run_email:
        raise PreSendBlockedError("Delivery mode changed before SMTP.")

    password = decrypt_secret(sender.smtp_password_encrypted)
    if not password:
        password = _read_env_value(sender.password_env or "")
    if not password:
        raise RuntimeError("Missing SMTP password. Save it on the sender settings page or configure the password environment variable.")

    msg = EmailMessage()
    msg["From"] = f"{sender.name} <{sender.email}>"
    msg["To"] = contact.email
    if draft.cc_emails:
        msg["Cc"] = draft.cc_emails
    msg["Subject"] = draft.subject
    msg.set_content(draft.body_text or "Please view this email in an HTML-capable client.")
    html, inline_images = _prepare_inline_images(html)
    msg.add_alternative(html, subtype="html")
    if inline_images:
        html_part = msg.get_payload()[-1]
        for image in inline_images:
            html_part.add_related(
                image["data"],
                maintype=image["maintype"],
                subtype=image["subtype"],
                cid=f"<{image['cid']}>",
            )
    _add_file_attachments(msg, draft.attachment_paths, attachment_hashes)

    if sender.smtp_port == 465:
        smtp = smtplib.SMTP_SSL(sender.smtp_host, sender.smtp_port, timeout=30, context=ssl.create_default_context())
    else:
        smtp = smtplib.SMTP(sender.smtp_host, sender.smtp_port, timeout=30)

    delivery_started = False
    receipt = {}
    try:
        with smtp:
            if sender.smtp_port != 465:
                smtp.starttls(context=ssl.create_default_context())
            smtp.login(sender.smtp_username or sender.email, password)
            before_send()
            delivery_started = True
            refused = smtp.send_message(msg)
            if refused:
                from email.utils import getaddresses
                recipients = [address for _, address in getaddresses([msg["To"] or "", msg["Cc"] or ""])]
                refused_lower = {address.casefold() for address in refused}
                receipt = {
                    "accepted_recipients": [address for address in recipients if address.casefold() not in refused_lower],
                    "refused_recipients": {address: [code, reason.decode(errors="replace") if isinstance(reason, bytes) else str(reason)]
                                           for address, (code, reason) in refused.items()},
                }
                raise DeliveryUncertainError("Partial SMTP delivery; inspect recipient results before retrying.", receipt)
            receipt = {"smtp_accepted": True}
    except DeliveryUncertainError:
        raise
    except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPDataError):
        raise
    except Exception as exc:
        if delivery_started:
            raise DeliveryUncertainError(f"SMTP outcome requires verification: {exc}", receipt) from exc
        raise
    return "sent"
