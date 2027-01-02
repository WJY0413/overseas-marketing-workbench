"""Persist the approved inputs separately from mutable CRM and file state."""

import hashlib
import json
import stat
from dataclasses import dataclass
from pathlib import Path

from sqlmodel import Session

from app.models import Company, Contact, EmailDraft, EmailTemplate, SenderAccount
from app.services.app_settings import get_app_setting
from app.services.feishu_native_reply import is_native_reply_draft
from app.services.signatures import SignatureSource, signature_source
from app.services.templates import context_for
from app.services.mailer import parse_attachment_paths


def snapshot_data(raw: str | None) -> dict:
    try:
        data = json.loads(raw or "{}")
    except (ValueError, TypeError):
        data = None
    if not isinstance(data, dict):
        raise ValueError("Invalid draft snapshot. Review before queueing.")
    return data


# One dictionary per bulk operation and verification stage. Never persist
# entries or share them with the transport's independent byte checks.
AttachmentCache = dict[tuple, str]


def _file_version(path: Path) -> tuple:
    info = path.stat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"Attachment unavailable: {path}")
    return (path, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _attachment_hashes(paths: str | None, cache: AttachmentCache | None = None) -> list[str]:
    hashes = []
    for item in parse_attachment_paths(paths):
        try:
            path = Path(item).expanduser()
            version = _file_version(path)
            if cache is not None and version in cache:
                hashes.append(cache[version])
                continue
            digest = hashlib.sha256()
            with path.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
            value = digest.hexdigest()
            if cache is not None:
                if version != _file_version(path):
                    raise ValueError(f"Attachment changed while reading: {item}")
                cache[version] = value
            hashes.append(value)
        except (OSError, RuntimeError) as exc:
            raise ValueError(f"Cannot verify attachment: {item}") from exc
    return hashes


def delivery_inputs(draft: EmailDraft, contact: Contact, mode: str, sender: SenderAccount | None = None,
                    *, attachment_cache: AttachmentCache | None = None, render_sha256: str | None = None) -> dict:
    if contact is None or not contact.email:
        raise ValueError("Missing recipient. Review before queueing.")
    metadata = snapshot_data(draft.template_snapshot)
    metadata.pop("dispatch", None)
    content = [
        draft.id, draft.company_id, draft.contact_id, draft.template_id, draft.signature_template_id,
        draft.subject, draft.body_html, draft.body_text, draft.cc_emails, draft.attachment_paths,
        draft.tracking_id, metadata, mode, contact.email,
    ]
    if sender is not None:
        content.extend([sender.id, sender.name, sender.email, sender.smtp_host, sender.smtp_port, sender.smtp_username])
    if render_sha256 is not None:
        content.append(render_sha256)
    inputs = {
        "mode": mode,
        "stage": "queued" if sender else "approved",
        "recipient": contact.email,
        "content_sha256": hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest(),
        "attachments": _attachment_hashes(draft.attachment_paths, attachment_cache),
    }
    if "wb-inline:" in (draft.body_html or ""):
        # Older senders must reject compact drafts rather than ship local references.
        inputs["inline_format"] = 1
    if render_sha256 is not None:
        inputs["render_sha256"] = render_sha256
    return inputs


def store_inputs(draft: EmailDraft, inputs: dict) -> None:
    data = snapshot_data(draft.template_snapshot)
    data["dispatch"] = inputs
    draft.template_snapshot = json.dumps(data, ensure_ascii=False)


@dataclass(frozen=True)
class ReviewRows:
    """Freshly selected for ONE handoff row only. Never persisted or used at dispatch."""
    company: Company | None
    template: EmailTemplate | None


def _render_inputs(session: Session, draft: EmailDraft, contact: Contact, template: EmailTemplate | None,
                   sender: SenderAccount | None = None, *, source: SignatureSource | None = None,
                   review: ReviewRows | None = None) -> list:
    """Freeze the render inputs while allowing the selected sender to personalize the final draft."""
    if template is None or is_native_reply_draft(draft.template_snapshot):
        return []
    company = review.company if review else session.get(Company, draft.company_id, populate_existing=True)
    if company is None or company.id != draft.company_id:
        raise ValueError("Missing company. Review before queueing.")
    source = source or signature_source(session)
    signature = source.template
    return [
        template.id, template.subject, template.body_html, template.body_text,
        template.cc_enabled, template.cc_emails,
        context_for(company, contact, sender=sender, signature_config=source.config),
        source.config,
        [signature.id, signature.body_html, signature.body_text] if signature else None,
    ]


def render_digest(session: Session, draft: EmailDraft, contact: Contact, template: EmailTemplate | None,
                  *, source: SignatureSource | None = None, review: ReviewRows | None = None) -> str:
    fields = _render_inputs(session, draft, contact, template, source=source, review=review)
    return hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()


def approval_inputs(session: Session, draft: EmailDraft, contact: Contact, mode: str,
                    *, attachment_cache: AttachmentCache | None = None, source: SignatureSource | None = None,
                    review: ReviewRows | None = None) -> dict:
    current = delivery_inputs(draft, contact, mode, attachment_cache=attachment_cache)
    template = review.template if review else None
    # A batch override cannot stand in for the originally approved template.
    if template is None or template.id != draft.template_id:
        template = session.get(EmailTemplate, draft.template_id, populate_existing=True) if draft.template_id else None
    current["render_sha256"] = render_digest(session, draft, contact, template, source=source, review=review)
    current["cc"] = [address.strip().casefold() for address in (draft.cc_emails or "").replace(";", ",").split(",")
                     if address.strip()]
    return current


def approved_inputs(session: Session, draft: EmailDraft, contact: Contact, mode: str,
                    *, attachment_cache: AttachmentCache | None = None, source: SignatureSource | None = None,
                    review: ReviewRows | None = None) -> dict:
    current = approval_inputs(session, draft, contact, mode, attachment_cache=attachment_cache, source=source,
                              review=review)
    metadata = snapshot_data(draft.template_snapshot)
    # A migrated workbench must not trust unbound rows from an older
    # importer, even if it omitted both the approval timestamp and snapshot.
    if "dispatch" not in metadata and (
        draft.approved_at is not None or get_app_setting(session, "queue_approval_migration_v1") == "done"
    ):
        raise ValueError("Missing approval snapshot. Review and approve again.")
    if "dispatch" in metadata and metadata["dispatch"] != current:
        raise ValueError("Mode, recipient, message or attachments changed. Review and approve again.")
    return current


def batch_inputs(session: Session, draft: EmailDraft, contact: Contact, approval: dict,
                 sender: SenderAccount, template: EmailTemplate | None, *, source: SignatureSource | None = None,
                 review: ReviewRows | None = None) -> str:
    """Bind a deferred roster to the sender and template selected at submission."""
    fields = [approval, sender.id, sender.email, sender.name, sender.smtp_host, sender.smtp_port, sender.smtp_username]
    fields.extend(_render_inputs(session, draft, contact, template, sender, source=source, review=review))
    return hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()


def check_queued(draft: EmailDraft, contact: Contact, sender: SenderAccount, mode: str) -> dict:
    frozen = snapshot_data(draft.template_snapshot).get("dispatch")
    if not isinstance(frozen, dict) or frozen.get("mode") != mode:
        raise ValueError("Missing or changed queue mode. Review and approve again.")
    if sender is None or draft.sender_account_id != sender.id or frozen != delivery_inputs(
        draft, contact, mode, sender, render_sha256=frozen.get("render_sha256")
    ):
        raise ValueError("Queued recipient, sender, message or attachments changed. Review and approve again.")
    return frozen
