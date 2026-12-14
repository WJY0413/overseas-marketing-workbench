import imaplib
import ssl
import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email import message_from_bytes
from email.header import decode_header, make_header
from email.message import Message
from email.utils import parsedate_to_datetime
from pathlib import Path

from sqlalchemy import delete, func, or_, update
from sqlmodel import Session, select

from app.config import get_settings
from app.models import (
    BounceRecord,
    Company,
    Contact,
    ContactRoute,
    EmailDraft,
    EmailEvent,
    SendRecord,
    SenderAccount,
    Suppression,
)
from app.services.draft_prep import discard_prep
from app.services.mailer import _read_env_value
from app.services.no_go_companies import is_no_go_company
from app.services.secrets import decrypt_secret
from app.time_utils import persisted_utc, utc_now

REMOVED_EMAIL_DOMAIN = "invalid.invalid"
BOUNCE_FROM_RE = re.compile(r"(mailer-daemon|postmaster|mail delivery|delivery subsystem)", re.IGNORECASE)
BOUNCE_SUBJECT_RE = re.compile(
    r"(undeliver|delivery status notification|delivery failure|returned mail|failure notice|address not found|mail delivery)",
    re.IGNORECASE,
)
EMAIL_RE = re.compile(r"[A-Z0-9._%+\-']+@[A-Z0-9.\-]+\.[A-Z]{2,}", re.IGNORECASE)
FINAL_RECIPIENT_RE = re.compile(r"Final-Recipient:\s*rfc822;\s*([^\s<>;]+@[^\s<>;]+)", re.IGNORECASE)
DIAGNOSTIC_RE = re.compile(r"Diagnostic-Code:\s*([^\n\r]+(?:[\n\r]+[ \t]+[^\n\r]+)*)", re.IGNORECASE)
ENHANCED_STATUS_RE = re.compile(r"\b([45])\.\d\.\d\b")
SMTP_STATUS_RE = re.compile(r"\b([45])\d{2}\b")
HARD_BOUNCE_TEXT_RE = re.compile(
    r"(permanent failure|recipient unknown|unknown recipient|user unknown|unknown user|"
    r"no such (?:user|recipient|mailbox)|mailbox unavailable|does not exist|"
    r"wasn't found|address rejected:\s*access denied|invalid (?:address|recipient|mailbox))",
    re.IGNORECASE,
)


@dataclass
class BounceScanResult:
    scanned_messages: int = 0
    detected_bounces: int = 0
    suppressed_emails: int = 0
    retry_eligible_bounces: int = 0
    errors: int = 0


def _logger() -> logging.Logger:
    settings = get_settings()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("bounce_scanner")
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    handler = logging.FileHandler(settings.data_dir / "bounce_scan.log", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)
    logger.propagate = False
    return logger


def _decode_header_value(value: str | None) -> str:
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value)))
    except Exception:
        return value


def _message_text(message: Message) -> str:
    parts: list[str] = []
    if message.is_multipart():
        for part in message.walk():
            content_type = part.get_content_type()
            if content_type not in {"text/plain", "message/delivery-status"}:
                continue
            if content_type == "message/delivery-status":
                blocks = part.get_payload()
                if isinstance(blocks, list):
                    parts.extend(block.as_string() for block in blocks)
                continue
            payload = part.get_payload(decode=True)
            if payload is None:
                continue
            charset = part.get_content_charset() or "utf-8"
            parts.append(payload.decode(charset, errors="replace"))
    else:
        payload = message.get_payload(decode=True)
        if payload is not None:
            charset = message.get_content_charset() or "utf-8"
            parts.append(payload.decode(charset, errors="replace"))
    return "\n".join(parts)


def _is_bounce(message_from: str, subject: str, body: str) -> bool:
    haystack = f"{message_from}\n{subject}\n{body[:2000]}"
    return bool(BOUNCE_FROM_RE.search(haystack) or BOUNCE_SUBJECT_RE.search(haystack))


def _extract_failed_recipients(body: str) -> set[str]:
    recipients = {match.group(1).strip(" <>.,;:").lower() for match in FINAL_RECIPIENT_RE.finditer(body)}
    # Unlabelled addresses in signatures/quoted messages are not failure evidence.
    return recipients


def _failed_recipient_reports(message: Message, body: str) -> list[tuple[str, str, str | None]] | None:
    """Return None for delivery or delay notices, [] for missing failure evidence."""
    reports: list[tuple[str, str, str | None]] = []
    has_dsn = False
    notices = recipient_blocks = 0
    for part in message.walk():
        if part.get_content_type() != "message/delivery-status":
            continue
        has_dsn = True
        blocks = part.get_payload()
        if not isinstance(blocks, list):
            continue
        for block in blocks:
            action = (block.get("Action") or "").strip().casefold()
            status = (block.get("Status") or "").strip()
            if not (action or status or block.get("Final-Recipient")):
                continue  # Per-message fields, before the individual recipient reports.
            recipient_blocks += 1
            if not re.fullmatch(r"[245]\.\d{1,3}\.\d{1,3}", status):
                continue
            if (action, status[0]) in {("delivered", "2"), ("delayed", "4")}:
                notices += 1
                continue
            if action != "failed" or not status.startswith(("4.", "5.")):
                continue
            section = block.as_string()
            reports.extend((recipient, section, status) for recipient in sorted(_extract_failed_recipients(section)))
    if has_dsn:
        if notices and notices == recipient_blocks:
            return None
        return reports
    return [(recipient, body, None) for recipient in sorted(_extract_failed_recipients(body))]


def _extract_reason(body: str) -> str:
    match = DIAGNOSTIC_RE.search(body)
    if match:
        return re.sub(r"\s+", " ", match.group(1)).strip()[:500]
    lines = [line.strip() for line in body.splitlines() if line.strip()]
    keywords = ("not found", "undeliver", "rejected", "blocked", "mailbox", "quota", "does not exist", "invalid")
    for line in lines:
        if any(keyword in line.lower() for keyword in keywords):
            return line[:500]
    return (lines[0] if lines else "Delivery failure detected.")[:500]


def _is_hard_bounce(reason: str, body: str) -> bool:
    haystack = f"{reason}\n{body[:5000]}"
    enhanced_statuses = ENHANCED_STATUS_RE.findall(haystack)
    if "5" in enhanced_statuses:
        return True
    if "4" in enhanced_statuses:
        return False
    smtp_statuses = SMTP_STATUS_RE.findall(haystack)
    if "5" in smtp_statuses:
        return True
    if "4" in smtp_statuses:
        return False
    return bool(HARD_BOUNCE_TEXT_RE.search(haystack))


def _imap_host_for_sender(sender: SenderAccount) -> tuple[str, int]:
    settings = get_settings()
    host = sender.smtp_host.lower().strip()
    if host == "smtp.feishu.cn":
        return "imap.feishu.cn", 993
    if host.startswith("smtp."):
        return f"imap.{host.removeprefix('smtp.')}", 993
    return settings.default_imap_host, settings.default_imap_port


def _sender_password(sender: SenderAccount) -> str:
    password = decrypt_secret(sender.smtp_password_encrypted)
    if password:
        return password
    return _read_env_value(sender.password_env or "")


def _message_date(message: Message) -> datetime:
    try:
        value = parsedate_to_datetime(message.get("Date", ""))
    except Exception:
        return utc_now()
    if value.tzinfo is None:
        return value.replace(tzinfo=utc_now().tzinfo)
    return value.astimezone(utc_now().tzinfo)


def _is_inside_lookback(message: Message, lookback_days: int | None) -> bool:
    if lookback_days is None or lookback_days <= 0:
        return True
    return _message_date(message) >= utc_now() - timedelta(days=lookback_days)


def _notice_time(message: Message) -> datetime | None:
    try:
        raw = message.get("Date", "")
        value = parsedate_to_datetime(raw)
        # RFC 5322 -0000 denotes UTC despite the parser returning a naive value.
        if value.tzinfo is None and re.search(r"\s-0000(?:\s*\([^()]*\))?\s*$", raw):
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc) if value.tzinfo is not None else None
    except (TypeError, ValueError, OverflowError):
        return None


def _last_attempt(column, draft_id):
    # A blocked login may have left earlier attempts on the same draft.
    return (
        select(column)
        .where(EmailEvent.draft_id == draft_id, EmailEvent.event_type == "send_attempt_started")
        .order_by(EmailEvent.id.desc()).limit(1).correlate_except(EmailEvent).scalar_subquery()
    )


def _pending_attempt_time(
    session: Session, recipient: str, sender: SenderAccount, cutoff: datetime | None = None
) -> datetime | None:
    attempts = (
        select(EmailEvent.occurred_at, EmailEvent.metadata_json)
        .select_from(EmailDraft)
        .join(EmailEvent, EmailEvent.id == _last_attempt(EmailEvent.id, EmailDraft.id))
        .where(EmailDraft.sender_account_id == sender.id, EmailDraft.status.in_(("sending", "send_unknown")))
        .order_by(EmailEvent.occurred_at.desc())
    )
    if cutoff is not None:
        attempts = attempts.where(EmailEvent.occurred_at <= cutoff)
    for stamp, raw in session.exec(attempts):
        try:
            data = json.loads(raw or "{}")
        except (TypeError, ValueError):
            continue
        if isinstance(data, dict) and str(data.get("recipient_email", "")).strip().lower() == recipient.lower():
            return stamp
    return None


def _latest_send_for_recipient(
    session: Session, recipient: str, sender: SenderAccount, notice_at: datetime | None = None
) -> SendRecord | None:
    """Estimate the latest possible send. A notice date cannot identify the original message."""
    statement = select(SendRecord).where(
        func.lower(SendRecord.recipient_email) == recipient.lower(),
        SendRecord.sender_account_id == sender.id,
    )
    cutoff = None
    if notice_at is not None:
        # Receipt dates have second precision. sent_at records the SMTP return,
        # so a matching attempt can legitimately have started a little earlier.
        cutoff = notice_at.replace(microsecond=999999)
        statement = statement.where(or_(
            SendRecord.sent_at <= cutoff,
            _last_attempt(EmailEvent.occurred_at, SendRecord.draft_id) <= cutoff,
        ))
    # An undated notice can also belong to an attempt that has not returned.
    pending_at = _pending_attempt_time(session, recipient, sender, cutoff)
    record = session.exec(statement.order_by(SendRecord.sent_at.desc(), SendRecord.id.desc()).limit(1)).first()
    if record and pending_at and persisted_utc(pending_at) >= persisted_utc(record.sent_at):
        return None
    return record


def _is_consecutive_bounce(session: Session, recipient: str, current: SendRecord) -> bool:
    # Suppression is per address across senders. A late notice counts only
    # if it completes the latest two sends, in either order.
    recent = session.exec(
        select(SendRecord.id, SendRecord.smtp_status)
        .where(func.lower(SendRecord.recipient_email) == recipient.lower())
        .order_by(SendRecord.sent_at.desc(), SendRecord.id.desc())
        .limit(2)
    ).all()
    return any(key == current.id for key, _ in recent) and any(
        key != current.id and status == "bounced" for key, status in recent
    )


def _removed_email_for_contact(contact_id: int) -> str:
    return f"removed-bounce-contact-{contact_id}@{REMOVED_EMAIL_DOMAIN}"


def _remove_bounced_contact_info(session: Session, contact_id: int, bounced_email: str) -> dict[str, int]:
    stats = {"contacts_preserved": 0, "emails_removed": 0, "drafts_deleted": 0, "send_records_deleted": 0, "routes_deleted": 0}
    # Recheck the failed route and its permanent suppression in the first write.
    # A replacement address may have been approved since the cleanup scan.
    removed = session.exec(
        update(Contact).where(
            Contact.id == contact_id,
            func.lower(Contact.email) == bounced_email,
            select(Suppression.id).where(
                func.lower(Suppression.email) == bounced_email,
                Suppression.expires_at.is_(None),
            ).exists(),
        ).values(email=_removed_email_for_contact(contact_id), status="bounced_email_removed", updated_at=utc_now())
    )
    if removed.rowcount != 1:
        return stats
    stats["emails_removed"] = 1
    # Keep all historic bodies, send records and bounce associations auditable.
    # Only unsent work using this currently failed route loses approval.
    drafts = session.exec(select(EmailDraft).where(
        EmailDraft.contact_id == contact_id,
        EmailDraft.status.in_(("pending_review", "approved", "queued")),
    )).all()
    for draft in drafts:
        draft.status = "pending_review"
        draft.sender_account_id = None
        draft.scheduled_at = None
        draft.approved_at = None
        draft.error_message = f"Recipient route suppressed after bounce: {bounced_email}"
        session.add(draft)
    stats["routes_deleted"] += session.exec(
        delete(ContactRoute).where(
            ContactRoute.contact_id == contact_id,
            ContactRoute.route_type == "email",
            func.lower(ContactRoute.route_value) == bounced_email.lower(),
        )
    ).rowcount or 0
    discard_prep(session, [contact_id])
    stats["contacts_preserved"] += 1
    return stats


def cleanup_bounced_contacts(session: Session) -> dict[str, int]:
    stats = {
        "emails_processed": 0,
        "contacts_preserved": 0,
        "emails_removed": 0,
        "drafts_deleted": 0,
        "send_records_deleted": 0,
        "routes_deleted": 0,
    }
    # Most historical failures no longer have a matching contact. Find the
    # remaining routes in batches, retaining the first match per address.
    bounced_emails = sorted({
        email.strip().lower()
        for email in session.exec(select(BounceRecord.recipient_email).distinct())
        if email and email.strip()
    })
    permanent = select(func.lower(Suppression.email)).where(Suppression.expires_at.is_(None))
    address = func.lower(Contact.email)
    for start in range(0, len(bounced_emails), 500):
        routes = session.exec(
            select(func.min(Contact.id), address)
            .where(address.in_(bounced_emails[start:start + 500]), address.in_(permanent))
            .group_by(address)
        ).all()
        for contact_id, normalized in routes:
            delete_stats = _remove_bounced_contact_info(session, contact_id, normalized)
            stats["emails_processed"] += delete_stats["emails_removed"]
            for key, value in delete_stats.items():
                stats[key] += value

    # Do not clear an unsubscribe or NO-GO status committed during cleanup.
    session.exec(update(Company).where(Company.status == "bounced").values(status="new"))
    session.commit()
    return stats


def _record_bounce(
    session: Session,
    sender: SenderAccount,
    uid: str,
    message: Message,
    recipient: str,
    send_record: SendRecord,
    body: str,
    dsn_status: str | None = None,
) -> str | None:
    existing = session.exec(
        select(BounceRecord).where(
            BounceRecord.sender_account_id == sender.id,
            BounceRecord.mailbox_uid == uid,
            BounceRecord.recipient_email == recipient,
        )
    ).first()
    if existing:
        return None

    now = utc_now()
    subject = _decode_header_value(message.get("Subject"))
    message_from = _decode_header_value(message.get("From"))
    reason = _extract_reason(body)
    # Only free-text returns need a heuristic. A DSN supplies the exact recipient status.
    hard_bounce = dsn_status.startswith("5.") if dsn_status else _is_hard_bounce(reason, body)
    consecutive_second_bounce = not hard_bounce and _is_consecutive_bounce(
        session, recipient, send_record
    )
    should_suppress = hard_bounce or consecutive_second_bounce
    decision = (
        "hard_suppressed"
        if hard_bounce
        else "repeat_suppressed"
        if consecutive_second_bounce
        else "soft_retry"
    )
    excerpt = re.sub(r"\s+", " ", body).strip()[:1200]
    session.add(
        BounceRecord(
            send_record_id=send_record.id,
            company_id=send_record.company_id,
            contact_id=send_record.contact_id,
            sender_account_id=sender.id,
            sender_email=sender.email,
            recipient_email=recipient,
            mailbox_uid=uid,
            bounce_subject=subject,
            bounce_from=message_from,
            bounce_reason=reason,
            raw_excerpt=excerpt,
            detected_at=now,
        )
    )

    send_record.smtp_status = "bounced"
    session.add(send_record)

    if should_suppress:
        # A late receipt still belongs to the old address, even if the contact
        # now has another primary route.
        contact = session.get(Contact, send_record.contact_id, populate_existing=True)
        if contact and contact.email.strip().casefold() == recipient.strip().casefold():
            contact.status = "bounced"
            contact.updated_at = now
            session.add(contact)

            company = session.get(Company, send_record.company_id, populate_existing=True)
            if company and not is_no_go_company(company):
                company.status = "bounced"
                company.next_follow_up_at = None
                company.updated_at = now
                session.add(company)

        existing_suppression = session.exec(
            select(Suppression).where(func.lower(Suppression.email) == recipient.lower())
        ).first()
        if existing_suppression is None:
            prefix = "hard bounce" if hard_bounce else "consecutive second bounce"
            session.add(Suppression(email=recipient, reason=f"{prefix}: {reason[:160]}"))
        elif existing_suppression.expires_at is not None:
            prefix = "hard bounce" if hard_bounce else "consecutive second bounce"
            existing_suppression.reason = f"{prefix}: {reason[:160]}"
            existing_suppression.expires_at = None
            session.add(existing_suppression)

    if send_record.draft_id:
        session.add(
            EmailEvent(
                draft_id=send_record.draft_id,
                event_type="bounce_detected",
                metadata_json=json.dumps(
                    {
                        "recipient_email": recipient,
                        "sender_email": sender.email,
                        "mailbox_uid": uid,
                        "reason": reason,
                        "subject": subject,
                        "decision": decision,
                    },
                    ensure_ascii=False,
                ),
            )
        )
    return decision


def scan_sender_bounces(session: Session, sender: SenderAccount, lookback_days: int | None = None) -> BounceScanResult:
    result = BounceScanResult()
    logger = _logger()
    password = _sender_password(sender)
    if not password:
        logger.warning("skip sender=%s reason=missing_password", sender.email)
        result.errors += 1
        return result

    host, port = _imap_host_for_sender(sender)
    lookback = lookback_days if lookback_days is not None else get_settings().bounce_scan_lookback_days
    try:
        with imaplib.IMAP4_SSL(host, port, timeout=30, ssl_context=ssl.create_default_context()) as mailbox:
            mailbox.login(sender.smtp_username or sender.email, password)
            mailbox.select("INBOX", readonly=True)
            status, search_data = mailbox.uid("SEARCH", None, "ALL")
            if status != "OK":
                raise RuntimeError(f"IMAP search failed: {status}")
            uids = search_data[0].split() if search_data and search_data[0] else []
            for uid_bytes in uids:
                uid = uid_bytes.decode("ascii", errors="replace")
                status, fetch_data = mailbox.uid("FETCH", uid, "(BODY.PEEK[])")
                if status != "OK" or not fetch_data:
                    result.errors += 1
                    continue
                raw_message = next((item[1] for item in fetch_data if isinstance(item, tuple)), None)
                if not raw_message:
                    continue
                result.scanned_messages += 1
                message = message_from_bytes(raw_message)
                subject = _decode_header_value(message.get("Subject"))
                message_from = _decode_header_value(message.get("From"))
                body = _message_text(message)
                if not _is_inside_lookback(message, lookback):
                    continue
                if not _is_bounce(message_from, subject, body):
                    continue
                reports = _failed_recipient_reports(message, body)
                if reports is None:
                    continue
                result.detected_bounces += 1
                if not reports:
                    result.errors += 1
                    logger.warning("bounce needs review sender=%s uid=%s: no explicit failed-recipient evidence", sender.email, uid)
                notice_at = _notice_time(message)
                for recipient, recipient_body, dsn_status in reports:
                    send_record = _latest_send_for_recipient(session, recipient, sender, notice_at)
                    if send_record is None:
                        if notice_at is not None or _pending_attempt_time(session, recipient, sender) is not None:
                            result.errors += 1
                            logger.warning("bounce needs review sender=%s uid=%s: no matching send", sender.email, uid)
                        continue
                    decision = _record_bounce(session, sender, uid, message, recipient, send_record, recipient_body,
                                              dsn_status)
                    if decision:
                        if decision == "soft_retry":
                            result.retry_eligible_bounces += 1
                        else:
                            result.suppressed_emails += 1
                        logger.info(
                            "bounce decision=%s sender=%s recipient=%s send_record_id=%s uid=%s reason=%s",
                            decision,
                            sender.email,
                            recipient,
                            send_record.id,
                            uid,
                            _extract_reason(recipient_body),
                        )
            session.commit()
    except Exception as exc:
        session.rollback()
        result.errors += 1
        logger.exception("bounce scan failed sender=%s host=%s error=%s", sender.email, host, exc)
    return result


def scan_bounces(session: Session, sender_id: int | None = None) -> dict[str, int]:
    statement = select(SenderAccount).where(SenderAccount.is_active == True)
    if sender_id is not None:
        statement = statement.where(SenderAccount.id == sender_id)
    totals = BounceScanResult()
    for sender in session.exec(statement).all():
        result = scan_sender_bounces(session, sender)
        totals.scanned_messages += result.scanned_messages
        totals.detected_bounces += result.detected_bounces
        totals.suppressed_emails += result.suppressed_emails
        totals.retry_eligible_bounces += result.retry_eligible_bounces
        totals.errors += result.errors
    cleanup = cleanup_bounced_contacts(session)
    return {
        "scanned_messages": totals.scanned_messages,
        "detected_bounces": totals.detected_bounces,
        "suppressed_emails": totals.suppressed_emails,
        "retry_eligible_bounces": totals.retry_eligible_bounces,
        "errors": totals.errors,
        **cleanup,
    }


def bounce_log_path() -> Path:
    return get_settings().data_dir / "bounce_scan.log"
