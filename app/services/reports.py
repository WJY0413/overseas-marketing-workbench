import json
import re
from pathlib import Path
from uuid import uuid4

from sqlalchemy import func
from sqlmodel import Session, select

from app.config import get_settings
from app.models import Company, Contact, EmailDraft, EmailEvent, SenderAccount, SendRecord
from app.time_utils import display_dt, local_now


_INVALID_XML_CHAR = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


def attempt_metadata(value: str | None) -> dict:
    try:
        metadata = json.loads(value or "{}")
    except (ValueError, TypeError):
        return {}
    return metadata if isinstance(metadata, dict) else {}


def failed_activity_filter():
    # Legacy activity can include failed attempts. Keep unlabelled sends and later bounces.
    return func.lower(func.trim(func.coalesce(SendRecord.smtp_status, ""))) == "failed"


def export_sending_report(session: Session) -> Path:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, Side

    opens = (
        select(EmailEvent.draft_id, func.count().label("open_count"))
        .where(EmailEvent.event_type == "open")
        .group_by(EmailEvent.draft_id)
        .subquery()
    )
    # Use the same recorded routes as the delivery and verification pages.
    attempt_statuses = ("sending", "send_unknown", "failed", "simulated")
    latest_attempt = (
        select(func.max(EmailEvent.id))
        .where(EmailEvent.draft_id == EmailDraft.id, EmailEvent.event_type == "send_attempt_started")
        .correlate(EmailDraft).scalar_subquery()
    )
    # Rank only current sent drafts once. Unified databases can lack a draft_id index.
    ranked_sends = (
        select(
            SendRecord.draft_id, SendRecord.recipient_email, SendRecord.sender_email,
            func.row_number().over(
                partition_by=SendRecord.draft_id,
                order_by=(SendRecord.sent_at.desc(), SendRecord.id.desc()),
            ).label("position"),
        )
        .where(
            SendRecord.draft_id.in_(select(EmailDraft.id).where(EmailDraft.status == "sent")),
            ~failed_activity_filter(),
        )
        .subquery()
    )
    # Project only report columns. Outer joins also retain historical drafts
    # whose sender or contact is no longer in the current roster.
    statement = (
        select(
            Company.name.label("company"), Company.country, Company.priority, Company.status.label("stage"),
            Contact.full_name.label("contact"), Contact.email, SenderAccount.email.label("sender"),
            EmailDraft.subject, EmailDraft.status, EmailDraft.scheduled_at, EmailDraft.approved_at,
            EmailDraft.sent_at, func.coalesce(opens.c.open_count, 0).label("open_count"),
            EmailDraft.error_message.label("last_error"),
            ranked_sends.c.recipient_email, ranked_sends.c.sender_email, EmailEvent.metadata_json,
        )
        .select_from(EmailDraft)
        .outerjoin(Company, Company.id == EmailDraft.company_id)
        .outerjoin(Contact, Contact.id == EmailDraft.contact_id)
        .outerjoin(SenderAccount, SenderAccount.id == EmailDraft.sender_account_id)
        .outerjoin(opens, opens.c.draft_id == EmailDraft.id)
        .outerjoin(ranked_sends, (ranked_sends.c.draft_id == EmailDraft.id) & (ranked_sends.c.position == 1))
        .outerjoin(EmailEvent, EmailDraft.status.in_(attempt_statuses) & (EmailEvent.id == latest_attempt))
        .order_by(EmailDraft.created_at.desc())
    )
    results = session.exec(statement).mappings()
    columns = [key for key in results.keys() if key not in {"recipient_email", "sender_email", "metadata_json"}]
    # Write each projected row once, without staging a second copy in a DataFrame.
    book = Workbook()
    sheet = book.active
    sheet.title = "Sheet1"
    side = Side(style="thin")
    sheet.append(columns)
    for cell in sheet[1]:
        cell.font = Font(bold=True)
        cell.alignment = Alignment(horizontal="center", vertical="top")
        cell.border = Border(left=side, right=side, top=side, bottom=side)
    for row_index, result in enumerate(results, start=2):
        row = dict(result)
        sent_to, sent_from = row.pop("recipient_email"), row.pop("sender_email")
        evidence = row.pop("metadata_json")
        if row["status"] == "sent":
            row["email"], row["sender"] = sent_to, sent_from
        elif row["status"] in attempt_statuses:
            attempt = attempt_metadata(evidence)
            row["email"], row["sender"] = attempt.get("recipient_email"), attempt.get("sender_email")
        for field in ("scheduled_at", "approved_at", "sent_at"):
            row[field] = display_dt(row[field])
        for col_index, field in enumerate(columns, start=1):
            value = row[field]
            if value is None:
                value = ""
            elif isinstance(value, (list, dict)):
                value = str(value)
            cell = sheet.cell(row_index, col_index)
            if isinstance(value, str):
                cell.value = _INVALID_XML_CHAR.sub("\ufffd", value)
                cell.data_type = "s"  # Keep literal labels such as "=== Spring ===" and "#N/A".
            else:
                cell.value = value
    reports_dir = get_settings().reports_dir
    reports_dir.mkdir(parents=True, exist_ok=True)
    path = reports_dir / f"sending_report_{local_now().strftime('%Y%m%d_%H%M%S')}_{uuid4().hex}.xlsx"
    output = path.open("xb")
    try:
        with output:
            book.save(output)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path
