import json
import logging
from contextlib import ExitStack
import os
import re
import string
from base64 import b64decode
from datetime import datetime, time, timedelta, timezone
from html import escape, unescape
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import quote
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from jinja2 import TemplateError
from sqlalchemy import case, delete, func, insert, update
from sqlalchemy.orm import defer, load_only
from sqlmodel import Session, select

from app import features
from app.config import get_settings
from app.db import create_db_and_tables, engine, get_session, is_unified_database
from app.models import AppSetting, BounceRecord, Company, Contact, ContactRoute, DraftPrepItem, EmailDraft, EmailEvent, EmailTemplate, FollowUpRule, QueueHandoffRun, SendRecord, SenderAccount, Suppression, TemplateRotationPolicy
from app.scheduler import scheduler, start_scheduler, stop_scheduler
from app.seed import seed_defaults
from app.services.docx_templates import parse_docx_email_template, parse_docx_signature_html
from app.services.draft_prep import PrepCC, discard_prep
from app.services.importer import (
    _extract_routes, _primary_email_route, email_local_key, email_match_key,
    import_bd_json_candidates, import_contacts, is_generic_email,
)
from app.services.importer import sync_primary_email_route as _sync_primary_email_route
from app.services.no_go_companies import (
    NO_GO_STATUSES,
    import_no_go_companies,
    is_no_go_company,
    parse_no_go_company_file,
)
from app.services.email_quality import validate_contact_email
from app.services.app_settings import is_queue_paused, set_app_setting
from app.services.bd_master_sync import get_bd_master_sync_status, run_bd_master_sync
from app.services.followup_cadence import generate_dual_counter_followups, get_followup_cadence, save_followup_cadence
from app.services.suppression import active_suppression_rules, email_matches_suppression_rules
from app.services.queue import (
    QUEUE_PROCESSING_LOCK,
    audit_draft,
    apply_audit_result,
    approve_draft,
    approve_drafts,
    cancel_queued_draft,
    create_queue_handoff_locked,
    exclude_cancelled_handoff_drafts,
    daily_sender_counts,
    format_sender_windows,
    next_window_start,
    next_allowed_send_time,
    parse_sender_windows_text,
    process_due_queue,
    queue_draft,
    record_approval,
    recipient_company_domain,
    reserve_sender_day_slot,
    recent_duplicate_thread_send_records,
    refresh_draft_from_template,
    refresh_pending_audits,
    scan_followups,
    sender_interval_seconds,
    sender_windows,
    sender_timezone,
    validate_sender_timezone,
)
from app.services.reports import attempt_metadata, export_sending_report, failed_activity_filter
from app.services.batch_planner import build_batch_plan, ensure_rotation_policies, ensure_rotation_policy, update_rotation_policy
from app.services.template_targeting import normalize_tag_text, template_target_issues
from app.services.queue_state import reconcile_queue_state
from app.services.power_awake import release_system_awake, sync_power_awake
from app.services.sending_limits import DEFAULT_RECOMMENDED_DAILY_LIMIT, get_sending_limit_advice
from app.services.secrets import encrypt_secret
from app.services.mailer import parse_attachment_paths, serialize_attachment_paths
from app.services.signatures import (
    DEFAULT_SIGNATURE_TEMPLATE_NAME,
    SIGNATURE_TEMPLATE_TYPE,
    country_rules_to_text,
    get_signature_config,
    get_signature_template,
    is_signature_template,
    mail_template_filter,
    parse_country_rules_text,
    parse_sender_rules_text,
    render_signature_html,
    save_signature_config,
    sender_rules_to_text,
    signature_context,
    signature_source,
    upsert_signature_template,
)
from app.services.render_validation import TemplateFieldResolutionError, validate_template_source
from app.services.templates import render_template
from app.services.linkedin_connections import LinkedInConnectionError, confirmed_page, confirm as confirm_linkedin_connections, list_candidates as linkedin_candidates, master_library_page, restore_mistag, today_metrics as linkedin_today_metrics
from app.services.linkedin_library_config import LIBRARY_LOCK, ensure_native_library, library_info, library_token, validate_library
from app.services.nogo_feedback import send_nogo_feedback
from app.services.nogo_seed_library import import_internal_nogo_seed
from app.time_utils import display_dt, local_day_bounds_utc, local_now, utc_now
from app.version import APP_VERSION

app = FastAPI(title="BD Email Workbench")
logger = logging.getLogger(__name__)
# 桌面版的工作目录保存用户数据，页面资源始终取自当前版本。
APP_DIR = Path(__file__).resolve().parent
templates = Jinja2Templates(directory=APP_DIR / "templates")
app.mount("/static", StaticFiles(directory=APP_DIR / "static"), name="static")
PIXEL = b64decode("R0lGODlhAQABAPAAAP///wAAACH5BAAAAAAALAAAAAABAAEAAAICRAEAOw==")
DRAFT_GENERATE_BATCH_SIZE = 50
BOUNCED_EMAIL_NOTICE = "This bounced address is permanently suppressed. Enter another email."
CRM_CANDIDATE_PAGE_SIZE = 10
CUSTOMER_LIBRARIES = {
    "terminal": "终端库",
    "dealer": "Dealer 库",
}


def _customer_library(value: str | None) -> str:
    normalized = (value or "").strip().lower()
    return "terminal" if normalized == "terminal" else "dealer"
PLACEHOLDER_SENDER_EMAIL = "your.name@example.com"


def attachment_paths_text(value: str | None) -> str:
    return "\n".join(parse_attachment_paths(value))


templates.env.globals["attachment_paths_text"] = attachment_paths_text


def _clear_startup_workspace(session: Session) -> None:
    # 桌面重开或升级后保留准备区，投递中断仍须按原流程核验。
    # Preserve the preparation roster on server/container restarts too.
    # The previous process exited after persisting intent. Before starting
    # our scheduler, retain that evidence and require manual verification.
    interrupted = session.exec(
        select(EmailDraft).where(
            (EmailDraft.status == "sending")
            | ((EmailDraft.status == "queued") & EmailDraft.scheduled_at.is_(None))
        ).options(load_only(EmailDraft.id, EmailDraft.status))
    ).all()
    for draft in interrupted:
        draft.updated_at = utc_now()
        if draft.status == "queued":
            # Without an authorized time this row can neither become due nor
            # safely be assigned the current time.
            draft.status = "pending_review"
            draft.approved_at = draft.sender_account_id = None
            draft.error_message = "Queue schedule missing. Review before queueing again."
            session.add(EmailEvent(draft_id=draft.id, event_type="queue_blocked", metadata_json=draft.error_message))
            continue
        draft.status = "send_unknown"
        draft.error_message = "Delivery interrupted. Verify the sender's mailbox before any retry."
        session.add(EmailEvent(draft_id=draft.id, event_type="delivery_requires_verification",
                               metadata_json=json.dumps({"interrupted": True})))


@app.on_event("startup")
def startup() -> None:
    # Protect the physical database even if two profiles point to the same URL.
    # Hold the OS lock before attempting recovery and until all queue jobs stop.
    with ExitStack() as stack:
        if os.name == "posix" and engine.url.get_backend_name()=="sqlite" and engine.url.database not in (None,"",":memory:"):
            import fcntl
            db_path = Path(engine.url.database).resolve()
            lock = stack.enter_context(db_path.with_name(db_path.name+".dispatch.lock").open("a+b"))
            try:
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RuntimeError("Another Workbench process owns this database") from exc
        _startup()
        app.state.dispatch_lock = stack.pop_all()


def _startup() -> None:
    settings = get_settings()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    settings.reports_dir.mkdir(parents=True, exist_ok=True)
    create_db_and_tables(run_storage_migrations=False)
    with Session(engine) as session:
        _clear_startup_workspace(session)
        session.commit()
    seed_defaults()
    with Session(engine) as session:
        seed_result = import_internal_nogo_seed(session, settings.bundled_nogo_seed_library_path)
        if any(seed_result.values()):
            logger.info("Imported bundled internal NO-GO seed: %s", seed_result)
        # Existing templates receive one durable policy at migration time.  The
        # planner itself never writes or falls back to a template-ID whitelist.
        # Startup-gate unit tests intentionally replace Session with a small
        # lifecycle double; policy migration belongs only to a real DB session.
        if hasattr(session, "exec"):
            ensure_rotation_policies(session)
        session.commit()
    if is_unified_database() or settings.bd_database_path is None:
        sync_result = {
            "status": "local_unified_database",
            "run_id": None,
            "error": None,
            "scheduler_safe": True,
        }
    else:
        try:
            sync_result = run_bd_master_sync(engine, settings.bd_database_path)
        except Exception as exc:
            logger.exception("BD master startup sync raised before it could persist a failed audit run.")
            sync_result = {
                "status": "failed",
                "run_id": None,
                "error": str(exc),
                "scheduler_safe": False,
            }
    if sync_result["scheduler_safe"]:
        with Session(engine) as session:
            sync_power_awake(session)
        start_scheduler()
    else:
        stop_scheduler()
        logger.error(
            "BD master startup sync blocked the scheduler: status=%s run_id=%s error=%s",
            sync_result.get("status"),
            sync_result.get("run_id"),
            sync_result.get("error"),
        )


@app.on_event("shutdown")
def shutdown() -> None:
    stop_scheduler(wait=True)
    release_system_awake()
    if hasattr(app.state,"dispatch_lock"):
        app.state.dispatch_lock.close()


def _redirect(message: str) -> RedirectResponse:
    return _redirect_to("/", message)


def _redirect_to(path: str, message: str) -> RedirectResponse:
    separator = "&" if "?" in path else "?"
    return RedirectResponse(f"{path}{separator}message={quote(message, safe=':/(),;')}", status_code=303)


def _update_env_value(key: str, value: str, env_path: Path = Path(".env")) -> None:
    lines = env_path.read_text(encoding="utf-8").splitlines() if env_path.exists() else []
    updated = False
    new_lines: list[str] = []
    for line in lines:
        if line.strip().startswith("#") or "=" not in line:
            new_lines.append(line)
            continue
        current_key, _ = line.split("=", 1)
        if current_key.strip() == key:
            new_lines.append(f"{key}={value}")
            updated = True
        else:
            new_lines.append(line)
    if not updated:
        new_lines.append(f"{key}={value}")
    env_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
    get_settings.cache_clear()


def _parse_sender_window(window_start: str, window_end: str) -> tuple[time, time]:
    def parse_time(value: str) -> time:
        value = value.strip()
        for fmt in ("%H:%M", "%H:%M:%S"):
            try:
                return datetime.strptime(value, fmt).time()
            except ValueError:
                continue
        raise ValueError("Send window must use HH:MM format.")

    return parse_time(window_start), parse_time(window_end)


def _parse_sender_schedule(
    window_start: str, window_end: str, send_timezone: str, send_windows: str,
) -> tuple[time, time, str, str]:
    """新增和修改邮箱共用时段解析。未填写多时段时沿用单时段。"""
    start, end = _parse_sender_window(window_start, window_end)
    zone = validate_sender_timezone(send_timezone)
    windows = parse_sender_windows_text(send_windows, fallback_start=start, fallback_end=end)
    return start, end, zone, windows


def _parse_delay_settings(
    interval_mode: str,
    random_delay_min_seconds: str,
    random_delay_max_seconds: str,
    fixed_delay_seconds: str,
) -> tuple[int, int]:
    if interval_mode == "none":
        return 0, 0
    if interval_mode == "fixed":
        fixed = int(fixed_delay_seconds or "0")
        if fixed < 0:
            raise ValueError("Fixed delay cannot be negative.")
        return fixed, fixed
    minimum = int(random_delay_min_seconds or "180")
    maximum = int(random_delay_max_seconds or "600")
    if minimum < 0 or maximum < minimum:
        raise ValueError("Random delay range is invalid.")
    return minimum, maximum


def _normalize_template_body(body_html: str, *, text_file: bool = False) -> str:
    body = body_html.strip()
    if not body:
        return ""
    # Angle addresses in text files are content, not HTML tags. Keep the
    # original body for rendering even when it contains actual markup.
    markup = body
    if text_file:
        markup = re.sub(r"<(?:https?://[^\s<>]+|[^\s<>@]+@[^\s<>@]+\.[^\s<>@]+)>", "", body, flags=re.I)
    if re.search(r"<[a-zA-Z][\s\S]*>", markup):
        return body
    paragraphs = [
        f"<p>{escape(paragraph).replace(chr(10), '<br>')}</p>"
        for paragraph in re.split(r"\n\s*\n", body)
        if paragraph.strip()
    ]
    return "\n".join(paragraphs) or f"<p>{escape(body)}</p>"


def _html_to_text(html: str) -> str:
    text = re.sub(r"(?i)<br\s*/?>", "\n", html)
    text = re.sub(r"(?i)</p\s*>", "\n\n", text)
    text = re.sub(r"<[^>]+>", "", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _editor_body_text(html: str) -> str:
    # Enter creates divs in the rich editor. Adjacent blocks share one line break.
    text = re.sub(r"(?i)</div>[ \t\r\n]*<div(?:\s[^>]*)?>", "\n", html)
    text = re.sub(r"(?i)</?div(?:\s[^>]*)?>", "\n", text)
    # Decode once after stripping markup so literal angle brackets survive.
    return unescape(_html_to_text(text))


def _template_name_from_upload(filename: str | None) -> str:
    return Path(filename or "").stem.strip()


def _signature_form(config: dict) -> dict:
    return {
        **config,
        "country_rules_text": country_rules_to_text(config),
        "sender_rules_text": sender_rules_to_text(config),
    }


def _deactivate_same_name_templates(session: Session, template_id: int | None, name: str) -> int | None:
    """Return the unique active first-touch predecessor for rotation policy inheritance."""
    duplicates = session.exec(
        select(EmailTemplate).where(mail_template_filter(), EmailTemplate.name == name.strip())
    ).all()
    first_touch_ids = []
    for duplicate in duplicates:
        if duplicate.id != template_id:
            if duplicate.is_active and duplicate.template_type == "first_touch":
                first_touch_ids.append(duplicate.id)
            duplicate.is_active = False
            duplicate.updated_at = utc_now()
            session.add(duplicate)
    return first_touch_ids[0] if len(first_touch_ids) == 1 else None


def _create_mail_template_version(
    session: Session,
    *,
    name: str,
    template_type: str,
    subject: str,
    body_html: str,
    body_text: str | None,
    cc_enabled: bool,
    cc_emails: str | None,
    target_countries: str = "通用",
    target_types: str = "通用",
    product_tags: str = "通用",
    is_active: bool = True,
    replaces_template_id: int | None = None,
) -> EmailTemplate:
    if template_type == SIGNATURE_TEMPLATE_TYPE:
        raise TemplateFieldResolutionError("signature 是签名专用类型，请在“签名模板”区域保存或导入。")
    validate_template_source(
        subject=subject.strip(),
        body_html=body_html,
        body_text=body_text,
    )
    template = EmailTemplate(
        name=name.strip(),
        template_type=template_type,
        subject=subject.strip(),
        body_html=body_html,
        body_text=body_text or None,
        cc_enabled=cc_enabled,
        cc_emails=cc_emails.strip() if cc_emails and cc_emails.strip() else None,
        target_countries=normalize_tag_text(target_countries),
        target_types=normalize_tag_text(target_types),
        product_tags=normalize_tag_text(product_tags),
        is_active=is_active,
    )
    session.add(template)
    session.flush()
    previous_first_touch = _deactivate_same_name_templates(session, template.id, template.name)
    if template.template_type == "first_touch":
        policy_source = replaces_template_id if replaces_template_id is not None else previous_first_touch
        ensure_rotation_policy(session, template, replaces_template_id=policy_source)
    if replaces_template_id is not None:
        previous = session.get(EmailTemplate, replaces_template_id)
        if previous is not None:
            previous.is_active = False
            session.add(previous)
    if replaces_template_id is not None and is_active:
        rules = session.exec(
            select(FollowUpRule).where(FollowUpRule.template_id == replaces_template_id)
        ).all()
        for rule in rules:
            rule.template_id = template.id
            rule.updated_at = utc_now()
            session.add(rule)
    return template


def _dashboard_stats(session: Session) -> dict[str, int]:
    # Use one Workbench day for the total. Sender quotas keep their own local days.
    start, end = local_day_bounds_utc()
    sent_today = session.exec(
        select(func.count(SendRecord.id))
        .join(SenderAccount, SenderAccount.id == SendRecord.sender_account_id)
        .where(SenderAccount.email != PLACEHOLDER_SENDER_EMAIL, ~failed_activity_filter(),
               SendRecord.sent_at >= start, SendRecord.sent_at < end)
    ).one()
    counts = dict(session.exec(
        select(EmailDraft.status, func.count(EmailDraft.id))
        .where(EmailDraft.status.in_(["queued", "approved", "pending_review"]))
        .group_by(EmailDraft.status)
    ).all())
    return {
        "sent_today": sent_today,
        "queued": counts.get("queued", 0),
        "approved": counts.get("approved", 0),
        "audit_exceptions": counts.get("pending_review", 0),
    }


def _sender_usage(session: Session) -> list[dict]:
    senders = session.exec(
        select(SenderAccount)
        .where(SenderAccount.email != PLACEHOLDER_SENDER_EMAIL)
        .order_by(SenderAccount.email)
    ).all()
    usage = []
    for sender in senders:
        sent_today, unresolved_today = daily_sender_counts(session, sender)
        usage.append({
            "sender": sender,
            "sent_today": sent_today,
            "unresolved_today": unresolved_today,
            "remaining": max(sender.daily_limit - sent_today - unresolved_today, 0),
            "advice": get_sending_limit_advice(sender),
            "send_timezone": sender_timezone(sender).key,
            "send_windows": format_sender_windows(sender),
        })
    return usage


def _delivery_attempts(session: Session, unresolved: list[EmailDraft]) -> dict[int, dict]:
    """Show the attempted route even if the sender or CRM address has since changed."""
    if not unresolved:
        return {}
    latest = select(func.max(EmailEvent.id)).where(
        EmailEvent.event_type == "send_attempt_started",
        EmailEvent.draft_id.in_([draft.id for draft in unresolved]),
    ).group_by(EmailEvent.draft_id)
    attempts = {}
    for event in session.exec(select(EmailEvent).where(EmailEvent.id.in_(latest))):
        attempts[event.draft_id] = attempt_metadata(event.metadata_json)
    return attempts


def _sort_queue_drafts(
    drafts: list[EmailDraft],
    company_by_id: dict[int, Company],
    contact_by_id: dict[int, Contact],
    sort_by: str,
    sort_dir: str,
) -> list[EmailDraft]:
    status_rank = {"sent": 0, "simulated": 1, "queued": 2, "failed": 3, "skipped": 4}
    reverse = sort_dir == "desc"

    def dt_value(value):
        return value or datetime.max

    def key(draft: EmailDraft):
        company = company_by_id.get(draft.company_id)
        contact = contact_by_id.get(draft.contact_id)
        if sort_by == "scheduled_at":
            return (dt_value(draft.scheduled_at), status_rank.get(draft.status, 99))
        if sort_by == "sent_at":
            return (dt_value(draft.sent_at), status_rank.get(draft.status, 99))
        if sort_by == "company":
            return ((company.name if company else "").lower(), dt_value(draft.scheduled_at))
        if sort_by == "contact":
            return ((contact.full_name if contact else "").lower(), dt_value(draft.scheduled_at))
        return (status_rank.get(draft.status, 99), dt_value(draft.scheduled_at), dt_value(draft.sent_at))

    return sorted(drafts, key=key, reverse=reverse)


def _reschedule_sender_queue(session: Session, sender: SenderAccount) -> int:
    queued_drafts = session.exec(
        select(EmailDraft)
        .where(EmailDraft.status == "queued", EmailDraft.sender_account_id == sender.id)
        .order_by(EmailDraft.scheduled_at)
    ).all()
    if not queued_drafts:
        return 0
    schedule_at = next_window_start(sender)
    for draft in queued_drafts:
        draft.scheduled_at = None
        session.add(draft)
    session.flush()
    for draft in queued_drafts:
        schedule_at = reserve_sender_day_slot(session, sender, schedule_at, exclude_draft_id=draft.id)
        draft.scheduled_at = schedule_at
        draft.updated_at = utc_now()
        session.add(draft)
        session.add(EmailEvent(draft_id=draft.id, event_type="sender_window_rescheduled"))
        schedule_at = next_allowed_send_time(sender, schedule_at + timedelta(seconds=sender_interval_seconds(sender)))
    return len(queued_drafts)


def _set_draft_prep_contacts(session: Session, contact_ids: list[int], *,
                             protected_cc: PrepCC | None = None) -> int:
    discard_prep(session)
    suppression_rules = active_suppression_rules(session.exec(select(Suppression)).all())
    ids = list(dict.fromkeys(contact_ids))
    added: list[int] = []
    # Stay below SQLite's parameter limit, then restore the workbook order.
    for start in range(0, len(ids), 500):
        batch = ids[start:start + 500]
        contacts = session.exec(
            select(Contact.id, Contact.email).where(Contact.status == "active", Contact.id.in_(batch))
        )
        eligible = {key for key, email in contacts if not email_matches_suppression_rules(suppression_rules, email)}
        added.extend(key for key in batch if key in eligible)
    if added:
        session.exec(insert(DraftPrepItem), params=[{"contact_id": key} for key in added])
    if protected_cc and protected_cc.contact_ids:
        protected_cc.contact_ids.intersection_update(added)
        protected_cc.save(session)
    session.commit()
    return len(added)


def _crm_contact_eligible(contact: Contact, company: Company | None, suppression_rules: set[str]) -> bool:
    return (
        contact.status == "active"
        and company is not None
        and not is_no_go_company(company)
        and bool((contact.email or "").strip())
        and not email_matches_suppression_rules(suppression_rules, contact.email)
    )


def _add_draft_prep_contacts(session: Session, contact_ids: list[int]) -> int:
    # A different page may have blocked a company or recipient since selection.
    suppression_rules = active_suppression_rules(session.exec(select(Suppression)).all())
    added = 0
    seen: set[int] = set()
    for contact_id in contact_ids:
        if contact_id in seen:
            continue
        seen.add(contact_id)
        contact = session.get(Contact, contact_id)
        if contact is None:
            continue
        company = session.get(Company, contact.company_id)
        if not _crm_contact_eligible(contact, company, suppression_rules):
            continue
        if session.exec(select(DraftPrepItem).where(DraftPrepItem.contact_id == contact_id)).first():
            continue
        session.add(DraftPrepItem(contact_id=contact_id))
        added += 1
    session.commit()
    return added


def _customer_libraries_for_contacts(session: Session, contact_ids: list[int]) -> set[str]:
    libraries: set[str] = set()
    for contact_id in set(contact_ids):
        contact = session.get(Contact, contact_id)
        if contact is None:
            continue
        company = session.get(Company, contact.company_id)
        if company is not None:
            libraries.add(_customer_library(company.customer_library))
    return libraries


def _contact_send_rank(contact: Contact) -> tuple[int, int, int]:
    rank = contact.priority_contact_rank if contact.priority_contact_rank is not None else 9999
    generic_penalty = 1 if _is_cc_contact(contact) else 0
    primary_penalty = 0 if contact.is_primary else 1
    return (rank, generic_penalty, primary_penalty)


def _is_cc_contact(contact: Contact) -> bool:
    label = f"{contact.full_name or ''} {contact.position or ''}".lower()
    return is_generic_email(contact.email or "") or "team" in label or "general inbox" in label or "public inbox" in label or " cc" in f" {label}"


def _preferred_contact_for_company(contacts: list[Contact]) -> Contact:
    return sorted(contacts, key=lambda contact: (*_contact_send_rank(contact), contact.id or 0))[0]


def _company_cc_candidates(session: Session, company_id: str, primary_contact: Contact) -> list[str]:
    contacts = session.exec(select(Contact).where(Contact.company_id == company_id, Contact.status == "active")).all()
    contact_ids = [contact.id for contact in contacts if contact.id is not None]
    emails: list[str] = []
    if contact_ids:
        routes = session.exec(
            select(ContactRoute).where(
                ContactRoute.contact_id.in_(contact_ids),
                ContactRoute.route_type == "email",
                ContactRoute.status == "active",
            )
        ).all()
        contact_by_id = {contact.id: contact for contact in contacts}
        for route in routes:
            email = (route.route_value or "").strip().lower()
            route_contact = contact_by_id.get(route.contact_id)
            if email and email != primary_contact.email.lower() and (is_generic_email(email) or (route_contact is not None and _is_cc_contact(route_contact))) and email not in emails:
                emails.append(email)
    for contact in contacts:
        email = (contact.email or "").strip().lower()
        if email and email != primary_contact.email.lower() and _is_cc_contact(contact) and email not in emails:
            emails.append(email)
    return emails


def _cc_values(value: str | None) -> list[str]:
    return [a.strip() for a in (value or "").replace(";", ",").split(",") if a.strip()]


def _cc_mailboxes(value: str) -> list[str]:
    # Legacy routes can include a display name, or no longer pass today's validator.
    return _extract_routes(value)["email"] or [value]


def _cc_owner_companies(session: Session, candidates: set[str]) -> dict[str, str | None]:
    # A missing address is an unclaimed alias. None means inactive or ambiguous.
    local_parts = {email_local_key(address) for value in candidates for address in _cc_mailboxes(value)}
    owners: dict[str, str | None] = {}
    rows = select(Contact.email, Contact.company_id, Contact.status).execution_options(yield_per=1000)
    for email, company_id, status in session.exec(rows):
        if email_local_key(email) in local_parts:
            key = email_match_key(email)
            owners[key] = company_id if status == "active" and key not in owners else None
    return owners


def _company_cc_emails(
    primary_contact: Contact, emails: list[str], fallback: str | None,
    protected_cc: PrepCC | None, owners: dict[str, str | None],
) -> str | None:
    scoped = protected_cc and primary_contact.id in protected_cc.contact_ids

    def allowed(value: str, *, automatic: bool = False) -> bool:
        for address in _cc_mailboxes(value):
            if scoped and protected_cc.digest(address) in protected_cc.hashes:
                return False
            owner = owners.get(email_match_key(address), primary_contact.company_id)
            if owner is None or (automatic and owner != primary_contact.company_id):
                return False
        return True

    for email in emails:
        if allowed(email, automatic=True):
            return email
    addresses = _cc_values(fallback)
    kept = [address for address in addresses if allowed(address)]
    return fallback if len(kept) == len(addresses) else ", ".join(kept) or None


def _generate_drafts_for_contacts(
    session: Session, template: EmailTemplate, contact_ids: list[int], *, from_prep: bool = False
) -> dict[str, int]:
    # Keep selection, rendering and commit in the same boundary as queue intake.
    with QUEUE_PROCESSING_LOCK:
        if not from_prep:
            return _generate_drafts_for_contacts_locked(session, template, contact_ids)
        # A retried form may refer to rows already consumed with their CC exclusions.
        remaining = set(session.exec(
            select(DraftPrepItem.contact_id).where(DraftPrepItem.contact_id.in_(contact_ids))
        ))
        selected = [key for key in contact_ids if key in remaining]
        stats = _generate_drafts_for_contacts_locked(session, template, selected)
        stats["skipped"] += len(set(contact_ids) - remaining)
        return stats


def _generate_drafts_for_contacts_locked(session: Session, template: EmailTemplate, contact_ids: list[int]) -> dict[str, int]:
    stats = {
        "processed": 0,
        "created": 0,
        "updated": 0,
        "auto_approved": 0,
        "exceptions": 0,
        "skipped": 0,
        "consumed_prep": 0,
    }

    selected_contacts_by_company: dict[int, list[Contact]] = {}
    seen_contact_ids: set[int] = set()
    generated_contact_ids: set[int] = set()
    for contact_id in contact_ids:
        if contact_id in seen_contact_ids:
            continue
        seen_contact_ids.add(contact_id)
        contact = session.get(Contact, contact_id)
        if contact is None or contact.status != "active":
            stats["skipped"] += 1
            continue
        selected_contacts_by_company.setdefault(contact.company_id, []).append(contact)

    protected_cc = PrepCC.load(session) if template.cc_enabled else None
    recipients: list[tuple[Company, Contact, list[str]]] = []
    for company_id, company_contacts in selected_contacts_by_company.items():
        contact = _preferred_contact_for_company(company_contacts)
        stats["processed"] += 1
        company = session.get(Company, company_id)
        if company is None or company.status in {"replied", "unsubscribed", "paused", "blacklisted"}:
            stats["skipped"] += 1
            continue
        if template_target_issues(template, company):
            stats["skipped"] += 1
            continue
        emails = _company_cc_candidates(session, company.id, contact) if template.cc_enabled else []
        recipients.append((company, contact, emails))

    # Check ownership once per batch and skip unrelated internationalized domains.
    candidates = {address for _, _, emails in recipients for address in emails}
    if template.cc_enabled and recipients:
        candidates.update(_cc_values(template.cc_emails))
    cc_owners = _cc_owner_companies(session, candidates) if candidates else {}
    for company, contact, emails in recipients:
        cc_emails = _company_cc_emails(
            contact, emails, template.cc_emails, protected_cc, cc_owners,
        ) if template.cc_enabled else None
        existing = session.exec(
            select(EmailDraft).where(
                EmailDraft.company_id == company.id,
                EmailDraft.status.in_(["pending_review", "approved", "queued", "sending", "send_unknown"]),
                EmailDraft.follow_up_step == 0,
            )
            .execution_options(populate_existing=True)
        ).first()
        if existing and existing.status in {"queued", "sending", "send_unknown"}:
            stats["skipped"] += 1
            continue
        source = signature_source(session)
        if existing:
            refreshed_existing = False
            try:
                original_contact_id = existing.contact_id
                existing.contact_id = contact.id
                try:
                    refresh_draft_from_template(session, existing, template, source=source)
                except Exception:
                    # The saved message still belongs to the previous recipient.
                    existing.contact_id = original_contact_id
                    raise
                existing.cc_emails = cc_emails
                issues = audit_draft(session, existing)
                if not issues:
                    record_approval(session, existing, source=source)
                refreshed_existing = True
            except Exception as exc:
                issues = [f"Template render error: {exc}"]
                if existing.contact_id != contact.id:
                    issues[0] += " Previous recipient and message retained. Retry generation for the selected contact."
            if issues:
                existing.status = "pending_review"
                existing.sender_account_id = None
                existing.scheduled_at = None
                existing.error_message = "; ".join(issues)
                existing.approved_at = None
                stats["exceptions"] += 1
            else:
                stats["auto_approved"] += 1
            existing.updated_at = utc_now()
            session.add(existing)
            stats["updated"] += 1
            if refreshed_existing:
                generated_contact_ids.add(contact.id)
            continue
        try:
            subject, html, text, snapshot = render_template(template, company, contact, session=session, source=source)
            render_error = None
        except Exception as exc:
            subject = template.subject
            html = template.body_html
            text = template.body_text
            snapshot = f'{{"template_id": {template.id}, "render_error": {json.dumps(str(exc), ensure_ascii=False)}}}'
            render_error = f"Template render error: {exc}"
        draft = EmailDraft(
            company_id=company.id,
            contact_id=contact.id,
            template_id=template.id,
            signature_template_id=source.template.id if source.template else None,
            subject=subject,
            body_html=html,
            body_text=text,
            cc_emails=cc_emails,
            template_snapshot=snapshot,
        )
        session.add(draft)
        session.flush()
        if render_error:
            draft.status = "pending_review"
            draft.error_message = render_error
            draft.updated_at = utc_now()
            session.add(draft)
            stats["exceptions"] += 1
        else:
            apply_audit_result(session, draft, source=source)
            if draft.status == "pending_review":
                stats["exceptions"] += 1
            else:
                stats["auto_approved"] += 1
        stats["created"] += 1
        generated_contact_ids.add(contact.id)
    if generated_contact_ids:
        stats["consumed_prep"] = discard_prep(session, generated_contact_ids)
    session.commit()
    return stats


def _merge_generate_stats(base: dict[str, int], update: dict[str, int]) -> dict[str, int]:
    for key, value in update.items():
        base[key] = base.get(key, 0) + value
    return base


def _parse_filter_date(value: str, end_of_day: bool = False) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        return None
    local_zone = ZoneInfo(get_settings().app_timezone)
    if end_of_day:
        if parsed.date() == datetime.max.date():
            local_end = datetime.max.replace(tzinfo=local_zone)
            return min(local_end, datetime.max.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)
        # The last local hour can repeat. Subtract only after converting midnight to UTC.
        next_midnight = (parsed + timedelta(days=1)).replace(tzinfo=local_zone)
        return next_midnight.astimezone(timezone.utc) - timedelta(microseconds=1)
    return parsed.replace(tzinfo=local_zone).astimezone(timezone.utc)


def _crm_candidate_contacts(
    session: Session,
    companies: list[Company],
    contacts: list[Contact],
    followup_filter: str,
    last_before: str,
    last_after: str,
    country: str,
    priority: str,
    customer_library: str,
) -> list[Contact]:
    company_by_id = {company.id: company for company in companies}
    pairs = ((contact, company_by_id.get(contact.company_id)) for contact in contacts)
    return list(_eligible_pairs(session, pairs, followup_filter, last_before, last_after,
                                country, priority, customer_library))


def _eligible_pairs(session, pairs, followup_filter, last_before, last_after, country, priority, customer_library):
    suppression_rules = active_suppression_rules(session.exec(select(Suppression)).all())
    before_dt = _parse_filter_date(last_before, end_of_day=True)
    after_dt = _parse_filter_date(last_after)
    country_value = country.strip().lower()
    priority_value = priority.strip().lower()
    for contact, company in pairs:
        if not _crm_contact_eligible(contact, company, suppression_rules):
            continue
        if customer_library != "all" and _customer_library(company.customer_library) != customer_library:
            continue
        if country_value and (company.country or "").strip().lower() != country_value:
            continue
        if priority_value and company.priority.strip().lower() != priority_value:
            continue
        last_contact_at = company.last_contact_at
        if last_contact_at is not None and last_contact_at.tzinfo is None:
            last_contact_at = last_contact_at.replace(tzinfo=timezone.utc)
        if followup_filter == "never" and last_contact_at is not None:
            continue
        if followup_filter == "contacted" and last_contact_at is None:
            continue
        if before_dt and (last_contact_at is None or last_contact_at > before_dt):
            continue
        if after_dt and (last_contact_at is None or last_contact_at < after_dt):
            continue
        yield contact


def _candidate_page(session, page, *filters):
    # Stream narrow rows, preserving exact suppression, Unicode and expiry rules.
    # Retain at most the requested page and the last page for out-of-bounds links.
    statement = (select(Contact.id, Contact.email, Contact.status, Company.is_blacklisted,
                        Company.status.label("company_status"), Company.customer_library, Company.country,
                        Company.priority, Company.last_contact_at)
                 .join(Company, Contact.company_id == Company.id)
                 .where(Contact.status == "active", Contact.email != "")
                 .order_by(Contact.created_at.desc(), Contact.id.desc())
                 .execution_options(yield_per=256))
    from types import SimpleNamespace
    pairs = ((row, SimpleNamespace(status=row.company_status, is_blacklisted=row.is_blacklisted,
              customer_library=row.customer_library, country=row.country, priority=row.priority,
              last_contact_at=row.last_contact_at)) for row in session.exec(statement))
    wanted = max(1, page or 1)
    selected, last, total = [], [], 0
    for row in _eligible_pairs(session, pairs, *filters):
        if total % CRM_CANDIDATE_PAGE_SIZE == 0:
            last = []
        last.append(row.id)
        if total // CRM_CANDIDATE_PAGE_SIZE + 1 == wanted:
            selected.append(row.id)
        total += 1
    return selected or last, total


def _routes_by_contact(session: Session, contact_ids: list[int]) -> dict[int, list[ContactRoute]]:
    if not contact_ids:
        return {}
    routes = session.exec(
        select(ContactRoute)
        .where(ContactRoute.contact_id.in_(contact_ids))
        .order_by(ContactRoute.route_type, ContactRoute.route_value)
    ).all()
    grouped: dict[int, list[ContactRoute]] = {}
    for route in routes:
        grouped.setdefault(route.contact_id, []).append(route)
    return grouped


def _route_sort_key(route: ContactRoute) -> tuple[int, str]:
    priority = {"email": 0, "linkedin": 1, "whatsapp": 2, "phone": 3}
    if route.is_primary:
        return (-1, route.route_value.lower())
    return (priority.get(route.route_type, 9), route.route_value.lower())


def _primary_route(routes: list[ContactRoute], contact: Contact) -> ContactRoute | None:
    if routes:
        preferred = min(routes, key=_route_sort_key)
        if (preferred.route_type != "email" or contact.status != "active" or not contact.email
                or any(route.is_primary and route.route_type != "email" for route in routes)):
            return preferred
        # Older imports could mark several email routes primary. Use the actual
        # draft recipient without changing historical rows during a CRM read.
        primary = _primary_email_route([r for r in routes if r.route_type == "email"], contact.email)
        if primary is not None:
            return primary
    if contact.email:
        return ContactRoute(
            contact_id=contact.id or 0,
            route_type="email",
            route_value=contact.email,
            source="contact",
            raw_cell=contact.email,
            is_primary=True,
        )
    return None


def _crm_company_rows(
    companies: list[Company],
    contacts: list[Contact],
    routes_by_contact: dict[int, list[ContactRoute]],
) -> list[dict]:
    contacts_by_company: dict[int, list[Contact]] = {}
    for contact in contacts:
        contacts_by_company.setdefault(contact.company_id, []).append(contact)

    rows: list[dict] = []
    for company in companies:
        company_contacts = sorted(
            contacts_by_company.get(company.id or 0, []),
            key=lambda item: (not item.is_primary, (item.full_name or "").lower(), item.id or 0),
        )
        contact_rows = []
        route_counts: dict[str, int] = {}
        for contact in company_contacts:
            routes = sorted(routes_by_contact.get(contact.id, []), key=_route_sort_key)
            primary_route = _primary_route(routes, contact)
            for route in routes:
                route_counts[route.route_type] = route_counts.get(route.route_type, 0) + 1
            contact_rows.append(
                {
                    "contact": contact,
                    "routes": routes,
                    "primary_route": primary_route,
                    "route_count": len(routes) or int(primary_route is not None),
                }
            )
        rows.append(
            {
                "company": company,
                "contacts": contact_rows,
                "contact_count": len(contact_rows),
                "route_count": sum(route_counts.values()),
                "route_counts": route_counts,
            }
        )
    return rows


def _duplicate_company_batch_names(session: Session, drafts: list[EmailDraft], limit: int = 8) -> list[str]:
    labels: list[str] = []
    counts: dict[int, int] = {}
    domain_companies: dict[str, list[str]] = {}
    for draft in drafts:
        counts[draft.company_id] = counts.get(draft.company_id, 0) + 1
        contact = session.get(Contact, draft.contact_id)
        domain = recipient_company_domain(contact.email if contact else None)
        if domain:
            company = session.get(Company, draft.company_id)
            domain_companies.setdefault(domain, []).append(company.name if company else f"Company #{draft.company_id}")
    for company_id, count in counts.items():
        if count > 1:
            company = session.get(Company, company_id)
            labels.append(company.name if company else f"Company #{company_id}")
    for domain, names in domain_companies.items():
        if len(names) > 1:
            labels.append(f"{domain} ({', '.join(dict.fromkeys(names))})")
    if len(labels) > limit:
        return labels[:limit] + [f"+{len(labels) - limit} more"]
    return labels


def _dedupe_batch_drafts(session: Session, drafts: list[EmailDraft]) -> tuple[list[EmailDraft], list[str]]:
    """Keep the first confirmed draft for each company and enterprise email domain."""
    kept: list[EmailDraft] = []
    exclusions: list[str] = []
    seen_company_ids: set[int] = set()
    seen_domains: set[str] = set()
    emails = dict(session.exec(
        select(Contact.id, Contact.email).where(Contact.id.in_([draft.contact_id for draft in drafts]))
    ).all()) if drafts else {}
    for draft in drafts:
        domain = recipient_company_domain(emails.get(draft.contact_id))
        reason = None
        if draft.company_id in seen_company_ids:
            reason = "duplicate company"
        elif domain and domain in seen_domains:
            reason = f"duplicate enterprise domain {domain}"
        if reason:
            company = session.get(Company, draft.company_id)
            company_name = company.name if company else f"Company #{draft.company_id}"
            draft.status = "pending_review"
            draft.sender_account_id = None
            draft.scheduled_at = None
            draft.approved_at = None
            draft.error_message = f"Excluded from this batch: {reason}."
            draft.updated_at = utc_now()
            session.add(draft)
            exclusions.append(f"Draft #{draft.id}: {reason} for {company_name}")
            continue
        kept.append(draft)
        seen_company_ids.add(draft.company_id)
        if domain:
            seen_domains.add(domain)
    return kept, exclusions


@app.get("/")
def index(
    request: Request,
    message: str = "",
    queue_sort: str = "status",
    queue_dir: str = "asc",
    queue_view: str = "queued",
    crm_followup: str = "never",
    crm_last_before: str = "",
    crm_last_after: str = "",
    crm_country: str = "",
    crm_priority: str = "",
    crm_library: str = "all",
    crm_page: int | None = None,
    session: Session = Depends(get_session),
):
    approved_drafts = session.exec(
        select(EmailDraft).options(defer(EmailDraft.body_html), defer(EmailDraft.body_text), defer(EmailDraft.template_snapshot)).where(EmailDraft.status == "approved").order_by(EmailDraft.approved_at.desc()).limit(250)
    ).all()
    exception_drafts = session.exec(
        select(EmailDraft).options(defer(EmailDraft.body_html), defer(EmailDraft.body_text), defer(EmailDraft.template_snapshot))
        .where(EmailDraft.status == "pending_review")
        .order_by(EmailDraft.updated_at.desc())
        .limit(10)
    ).all()
    unresolved_deliveries = session.exec(
        select(EmailDraft).options(defer(EmailDraft.body_html), defer(EmailDraft.body_text), defer(EmailDraft.template_snapshot))
        .where(EmailDraft.status.in_(("sending", "send_unknown"))).order_by(EmailDraft.updated_at.desc())
    ).all()
    queue_drafts = session.exec(
        select(EmailDraft).options(defer(EmailDraft.body_html), defer(EmailDraft.body_text), defer(EmailDraft.template_snapshot)).where(EmailDraft.status == "queued").order_by(EmailDraft.scheduled_at).limit(250)
    ).all()
    senders = session.exec(
        select(SenderAccount)
        .where(SenderAccount.email != PLACEHOLDER_SENDER_EMAIL)
        .order_by(SenderAccount.email)
    ).all()
    active_templates = session.exec(
        select(EmailTemplate.id, EmailTemplate.name)
        .where(mail_template_filter(), EmailTemplate.is_active.is_(True))
        .order_by(EmailTemplate.created_at.desc())
    ).all()

    # The send console needs only the visible drafts and preparation roster.
    browse_crm = (crm_page is not None or crm_followup != "never" or crm_library != "all"
                  or any((crm_country, crm_priority, crm_last_before, crm_last_after)))
    prep_contact_ids = set(session.exec(select(DraftPrepItem.contact_id)))
    contact_query = select(Contact).options(defer(Contact.raw_json)).where(
        Contact.email.is_not(None), Contact.email != "")
    company_query = select(Company).options(defer(Company.raw_json))
    crm_library = crm_library if crm_library in {*CUSTOMER_LIBRARIES, "all"} else "all"
    candidate_ids, crm_candidate_total = _candidate_page(
        session, crm_page, crm_followup, crm_last_before, crm_last_after, crm_country, crm_priority,
        crm_library) if browse_crm else ([], 0)
    drafts = approved_drafts + exception_drafts + unresolved_deliveries + queue_drafts
    visible_ids = {draft.contact_id for draft in drafts} | set(candidate_ids)
    contact_query = contact_query.where(
        Contact.id.in_(visible_ids) | Contact.id.in_(select(DraftPrepItem.contact_id)))
    contacts = session.exec(contact_query.order_by(Contact.created_at.desc())).all()
    company_ids = {draft.company_id for draft in drafts} | {contact.company_id for contact in contacts}
    company_query = company_query.where(Company.id.in_(company_ids))
    companies = session.exec(company_query.order_by(Company.updated_at.desc())).all()
    company_by_id = {company.id: company for company in companies}
    contact_by_id = {contact.id: contact for contact in contacts}
    queue_drafts = _sort_queue_drafts(queue_drafts, company_by_id, contact_by_id, queue_sort, queue_dir)
    queue_state = reconcile_queue_state(session)
    queue_paused = queue_state["is_paused"]
    draftable_contacts = [
        contact
        for contact in contacts
        if contact.id in prep_contact_ids
        and contact.status == "active"
        and company_by_id.get(contact.company_id) is not None
    ]
    crm_page_count = max(1, (crm_candidate_total + CRM_CANDIDATE_PAGE_SIZE - 1) // CRM_CANDIDATE_PAGE_SIZE)
    crm_page = min(max(1, crm_page or 1), crm_page_count)
    crm_candidate_contacts = [contact_by_id[i] for i in candidate_ids if i in contact_by_id]
    return templates.TemplateResponse(
        "index.html",
        {
            "request": request,
            "settings": get_settings(),
            "app_version": APP_VERSION,
            "message": message,
            "draftable_contacts": draftable_contacts,
            "approved_drafts": approved_drafts,
            "exception_drafts": exception_drafts,
            "unresolved_deliveries": unresolved_deliveries,
            "delivery_attempts": _delivery_attempts(session, unresolved_deliveries),
            "queue_drafts": queue_drafts,
            "queue_paused": queue_paused,
            "queue_state": queue_state,
            "browse_crm": browse_crm,
            "crm_candidate_contacts": crm_candidate_contacts,
            "crm_candidate_total": crm_candidate_total,
            "crm_page": crm_page,
            "crm_page_count": crm_page_count,
            "crm_filters": {
                "followup": crm_followup,
                "last_before": crm_last_before,
                "last_after": crm_last_after,
                "country": crm_country,
                "priority": crm_priority,
                "library": crm_library,
            },
            "queue_sort": queue_sort,
            "queue_dir": queue_dir,
            "queue_view": queue_view,
            "senders": senders,
            "sender_by_id": {sender.id: sender for sender in senders},
            "active_templates": active_templates,
            "company_by_id": company_by_id,
            "contact_by_id": contact_by_id,
            "stats": _dashboard_stats(session),
            "display_dt": display_dt,
            "server_now": local_now(),
        },
    )


@app.get("/drafts/{draft_id}/preview")
def saved_draft_preview(draft_id: int, session: Session = Depends(get_session)):
    body = session.exec(select(EmailDraft.body_html).where(EmailDraft.id == draft_id)).first()
    if body is None:
        raise HTTPException(status_code=404, detail="Draft not found")
    return Response(content=body, media_type="text/html", headers={
        "Content-Security-Policy": "sandbox; default-src 'none'; img-src data: http: https:; style-src 'unsafe-inline'",
        "Cache-Control": "no-store",
    })


@app.post("/drafts/audit-pending")
def audit_pending_drafts(session: Session = Depends(get_session)):
    refresh_pending_audits(session)
    return _redirect("未审核草稿检查完成。")


@app.get("/signature/preview")
def signature_preview(
    contact_id: int | None = None,
    sender_id: int | None = None,
    session: Session = Depends(get_session),
):
    config = get_signature_config(session)
    contact = session.get(Contact, contact_id) if contact_id else None
    company = session.get(Company, contact.company_id) if contact else None
    sender = session.get(SenderAccount, sender_id) if sender_id else None
    if sender and sender.email == PLACEHOLDER_SENDER_EMAIL:
        sender = None
    context = signature_context(config, company=company, contact=contact, sender=sender)
    html = render_signature_html(config, context, session=session) if config.get("enabled", True) else ""
    return {
        "enabled": bool(config.get("enabled", True)),
        "html": html,
        "context": context,
        "contact": contact.full_name if contact else "",
        "company": company.name if company else "",
        "country": company.country if company and company.country else "",
        "region": company.region if company and company.region else "",
        "sender": sender.email if sender else "",
    }


@app.get("/senders")
def senders_page(request: Request, message: str = "", session: Session = Depends(get_session)):
    return templates.TemplateResponse(
        "senders.html",
        {
            "request": request,
            "settings": get_settings(),
            "app_version": APP_VERSION,
            "message": message,
            "sender_usage": _sender_usage(session),
            "default_recommended_daily_limit": DEFAULT_RECOMMENDED_DAILY_LIMIT,
        },
    )


@app.get("/send-records")
def send_records_page(request: Request, message: str = "", session: Session = Depends(get_session)):
    send_records = session.exec(
        select(SendRecord)
        .options(defer(SendRecord.body_html), defer(SendRecord.body_text), defer(SendRecord.raw_json))
        .order_by(SendRecord.sent_at.desc())
        .limit(1000)
    ).all()
    company_ids = {record.company_id for record in send_records}
    contact_ids = {record.contact_id for record in send_records}
    template_ids = {
        template_id
        for record in send_records
        for template_id in (record.template_id, record.signature_template_id)
        if template_id is not None
    }
    companies = session.exec(
        select(Company).options(defer(Company.raw_json)).where(Company.id.in_(company_ids))
    ).all() if company_ids else []
    contacts = session.exec(
        select(Contact).options(defer(Contact.raw_json)).where(Contact.id.in_(contact_ids))
    ).all() if contact_ids else []
    email_templates = (
        session.exec(
            select(EmailTemplate)
            .options(defer(EmailTemplate.body_html), defer(EmailTemplate.body_text))
            .where(EmailTemplate.id.in_(template_ids))
        ).all()
        if template_ids
        else []
    )
    total, failed = session.exec(
        select(func.count(SendRecord.id), func.count(case((failed_activity_filter(), 1))))
    ).one()
    return templates.TemplateResponse(
        "send_records.html",
        {
            "request": request,
            "settings": get_settings(),
            "app_version": APP_VERSION,
            "message": message,
            "send_records": send_records,
            "send_record_count": total,
            "failed_record_count": failed,
            "company_by_id": {company.id: company for company in companies},
            "contact_by_id": {contact.id: contact for contact in contacts},
            "template_by_id": {template.id: template for template in email_templates},
            "display_dt": display_dt,
        },
    )


@app.post("/bounces/scan")
def scan_bounces_now(session: Session = Depends(get_session)):
    from app.services.bounce_scanner import bounce_log_path, scan_bounces
    result = scan_bounces(session)
    return _redirect_to(
        "/send-records",
        (
            "退信扫描完成："
            f"扫描 {result['scanned_messages']} 封，"
            f"识别退信 {result['detected_bounces']} 封，"
            f"本次抑制 {result['suppressed_emails']} 个，"
            f"实际剔除邮箱 {result['emails_removed']} 个，"
            f"错误 {result['errors']} 个。日志：{bounce_log_path()}"
        ),
    )


@app.get("/bounces/log")
def download_bounce_log():
    from app.services.bounce_scanner import bounce_log_path
    path = bounce_log_path()
    if not path.exists():
        path.write_text("", encoding="utf-8")
    return FileResponse(path, filename="bounce_scan.log", media_type="text/plain")


@app.post("/settings/send-mode")
def update_send_mode(dry_run_email: str = Form("true")):
    if dry_run_email not in {"true", "false"}:
        return _redirect("Invalid send mode.")
    if "DRY_RUN_EMAIL" in os.environ and get_settings().dry_run_email != (dry_run_email == "true"):
        return _redirect_to("/settings", "发送模式由启动环境变量固定，本次未切换。请修改启动配置后重启对应实例。")
    with QUEUE_PROCESSING_LOCK:
        _update_env_value("DRY_RUN_EMAIL", dry_run_email)
        scheduler.changed.set()
    if get_settings().dry_run_email != (dry_run_email == "true"):
        return _redirect_to("/settings", "发送模式未生效，请检查启动配置。")
    mode = "演练模式" if dry_run_email == "true" else "真实发送模式"
    return _redirect_to("/settings", f"发送模式已切换为：{mode}")


@app.get("/settings")
def settings_page(request: Request, message: str = "", session: Session = Depends(get_session)):
    signature_config = get_signature_config(session)
    signature_preview_html = ""
    if signature_config.get("enabled", True):
        signature_preview_html = render_signature_html(signature_config, signature_context(signature_config), session=session)
    return templates.TemplateResponse(
        "settings.html",
        {
            "request": request,
            "settings": get_settings(),
            "desktop_mode": getattr(app.state, "desktop", False),
            "app_version": APP_VERSION,
            "message": message,
            "sender_usage": _sender_usage(session),
            "default_recommended_daily_limit": DEFAULT_RECOMMENDED_DAILY_LIMIT,
            "queue_paused": is_queue_paused(session),
            "signature": _signature_form(signature_config),
            "signature_preview_html": signature_preview_html,
            "linkedin_library": library_info(get_settings()),
        },
    )


@app.post("/settings/linkedin-library")
def update_linkedin_library(mode: str = Form(...), library_path: str = Form("")):
    try:
        with LIBRARY_LOCK:
            if "LINKEDIN_MASTER_SQLITE_PATH" in os.environ:
                raise LinkedInConnectionError("库路径由启动环境变量固定，请修改该实例的启动配置后重启。")
            if mode not in {"native", "custom"}:
                raise LinkedInConnectionError("请选择内置库或指定路径库。")
            if mode == "native":
                path = get_settings().data_dir / "linkedin_people_master.sqlite"
                ensure_native_library(path)
                value = '""'
            else:
                raw = library_path.strip()
                if not raw or any(ord(c) < 32 for c in raw):
                    raise LinkedInConnectionError("请输入有效的库文件绝对路径。")
                path = Path(raw).expanduser()
                if not path.is_absolute():
                    raise LinkedInConnectionError("请填写库文件的绝对路径。")
                path = path.resolve()
                value = json.dumps(path.as_posix(), ensure_ascii=False)
            validate_library(path)
            _update_env_value("LINKEDIN_MASTER_SQLITE_PATH", value)
        return _redirect_to("/settings", "LinkedIn 库已切换并保存；原库和历史记录均保留。")
    except (LinkedInConnectionError, OSError, ValueError) as exc:
        return _redirect_to("/settings", str(exc))


@app.post("/settings/signature")
def update_signature_settings(
    enabled: bool = Form(False),
    sender_name: str = Form("Your Name"),
    title_prefix: str = Form("Regional Manager"),
    company_name: str = Form("Your Company"),
    default_region: str = Form("UK"),
    default_email: str = Form("sender@example.com"),
    default_phone: str = Form("+1 555 0100"),
    western_phone: str = Form("+1 555 0100"),
    southeast_asia_phone: str = Form("+1 555 0101"),
    address: str = Form(""),
    country_rules_text: str = Form(""),
    sender_rules_text: str = Form(""),
    image_html: str = Form(""),
    session: Session = Depends(get_session),
):
    config = get_signature_config(session)
    country_rules = parse_country_rules_text(country_rules_text) or config.get("country_rules", [])
    sender_rules = parse_sender_rules_text(sender_rules_text)
    config.update(
        {
            "enabled": enabled,
            "sender_name": sender_name.strip() or "Your Name",
            "title_prefix": title_prefix.strip() or "Regional Manager",
            "company_name": company_name.strip() or "Your Company",
            "default_region": default_region.strip() or "UK",
            "default_email": default_email.strip().lower(),
            "default_phone": default_phone.strip(),
            "western_phone": western_phone.strip(),
            "southeast_asia_phone": southeast_asia_phone.strip(),
            "address": address.strip(),
            "country_rules": country_rules,
            "sender_rules": sender_rules,
            "image_html": image_html.strip(),
        }
    )
    save_signature_config(session, config)
    return _redirect_to("/settings", "签名设置已保存。已入队邮件保留原签名，如需更换，请先撤销排队并重新复核。")


def _save_signature_version(
    session: Session, body_html: str, body_text: str, name: str = DEFAULT_SIGNATURE_TEMPLATE_NAME,
) -> str | None:
    config = get_signature_config(session)
    config["enabled"] = True
    config["image_html"] = ""
    try:
        upsert_signature_template(session, body_html, body_text, name=name, config=config)
    except TemplateError as exc:
        return f"签名模板预览失败，请检查变量和语法后重试。{exc}"
    save_signature_config(session, config)
    return None


@app.post("/settings/signature/import-docx")
async def import_signature_docx(file: UploadFile, session: Session = Depends(get_session)):
    if not (file.filename or "").lower().endswith(".docx"):
        return _redirect_to("/settings", "Please upload a .docx signature template file.")
    payload = await file.read()
    try:
        body_html = parse_docx_signature_html(payload, include_text=True)
    except ValueError as exc:
        return _redirect_to("/settings", str(exc))
    body_html = _normalize_template_body(body_html)
    error = _save_signature_version(session, body_html, _editor_body_text(body_html))
    return _redirect_to("/settings", error or "Signature DOCX imported into the shared template store. Review the signature block before sending.")


def _linkedin_page_settings():
    settings = get_settings()
    if not getattr(settings, "linkedin_master_sqlite_path", None):
        native = settings.data_dir / "linkedin_people_master.sqlite"
        if settings.linkedin_master_path == native:
            ensure_native_library(native)
    return settings


@app.get("/linkedin-connections")
def linkedin_connections_page(request: Request, message: str = "", query: str = "", batch_size: int = 10, page: int = 1):
    settings = _linkedin_page_settings()
    try:
        candidates = linkedin_candidates(settings.linkedin_master_path, query=query, batch_size=batch_size)
        metrics = linkedin_today_metrics(settings.linkedin_master_path)
        confirmed_data = confirmed_page(settings.linkedin_master_path, query=query, page=page)
    except LinkedInConnectionError as exc:
        candidates, metrics, confirmed_data, message = [], {"people": 0, "batches": 0}, {"records": [], "total": 0, "page": 1, "page_count": 1}, str(exc)
    return templates.TemplateResponse("linkedin_connections.html", {"request": request, "app_version": APP_VERSION, "message": message, "query": query, "batch_size": batch_size, "candidates": candidates, "metrics": metrics, "confirmed": confirmed_data["records"], "confirmed_total": confirmed_data["total"], "confirmed_page": confirmed_data["page"], "confirmed_page_count": confirmed_data["page_count"], "linkedin_library": library_info(settings)})


@app.get("/linkedin-library")
def linkedin_library_page(request: Request, query: str = "", page: int = 1):
    settings = _linkedin_page_settings()
    try:
        library = master_library_page(settings.linkedin_master_path, query=query, page=page)
        message = ""
    except LinkedInConnectionError as exc:
        library, message = {"records": [], "total": 0, "page": 1, "page_count": 1}, str(exc)
    return templates.TemplateResponse(
        "linkedin_library.html",
        {"request": request, "app_version": APP_VERSION, "query": query, "message": message,
         "records": library["records"], "total": library["total"], "page": library["page"], "page_count": library["page_count"], "linkedin_library": library_info(settings)},
    )


@app.post("/linkedin-connections/confirm")
def confirm_linkedin_connection_batch(request: Request, source_record_ids: list[str] = Form(default=[]), batch_size: int = Form(10)):
    mode = "single" if len(source_record_ids) == 1 else "batch"
    try:
        with LIBRARY_LOCK:
            settings = get_settings()
            if request.headers.get("x-linkedin-library") != library_token(settings.linkedin_master_path):
                raise LinkedInConnectionError("当前库已切换或页面已过期，请刷新页面后重试。")
            result = confirm_linkedin_connections(settings.linkedin_master_path, source_record_ids, mode=mode, backup_dir=settings.data_dir / "linkedin_backups")
            metrics = linkedin_today_metrics(settings.linkedin_master_path)
        if "application/json" in request.headers.get("accept", ""): return JSONResponse({"ok": True, "changed": result["changed"], "mode": mode, "metrics": metrics})
        return _redirect_to("/linkedin-connections", f"Confirmed {len(result['changed'])} LinkedIn connection record(s).")
    except LinkedInConnectionError as exc:
        if "application/json" in request.headers.get("accept", ""): return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
        return _redirect_to(f"/linkedin-connections?batch_size={batch_size}", str(exc))


@app.post("/linkedin-connections/{source_record_id}/restore")
def restore_linkedin_mistag(source_record_id: str, request: Request):
    try:
        with LIBRARY_LOCK:
            settings = get_settings()
            if request.headers.get("x-linkedin-library") != library_token(settings.linkedin_master_path):
                raise LinkedInConnectionError("当前库已切换或页面已过期，请刷新页面后重试。")
            restore_mistag(settings.linkedin_master_path, source_record_id)
            metrics = linkedin_today_metrics(settings.linkedin_master_path)
        if "application/json" in request.headers.get("accept", ""): return JSONResponse({"ok": True, "source_record_id": source_record_id, "metrics": metrics})
        return _redirect_to("/linkedin-connections", "LinkedIn mistag restored.")
    except LinkedInConnectionError as exc:
        if "application/json" in request.headers.get("accept", ""): return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
        return _redirect_to("/linkedin-connections", str(exc))


@app.get("/crm")
def crm_page(
    request: Request,
    message: str = "",
    page: int = 1,
    no_go_query: str = "",
    library: str = "terminal",
    session: Session = Depends(get_session),
):
    library = _customer_library(library)
    # Match is_no_go_company for status text pasted with spaces, tabs or line breaks.
    status = func.coalesce(Company.status, "")
    trimmed = func.trim(status, string.whitespace) if session.get_bind().dialect.name == "sqlite" else func.trim(status)
    no_go_status = func.lower(trimmed).in_(NO_GO_STATUSES)
    active_filter = (
        (Company.is_blacklisted == False)
        & ~no_go_status
        & ((func.lower(func.trim(func.coalesce(Company.customer_library, ""))) == "terminal")
           if library == "terminal" else
           (func.lower(func.trim(func.coalesce(Company.customer_library, ""))) != "terminal"))
    )
    no_go_filter = (Company.is_blacklisted == True) | no_go_status
    company_total = int(session.exec(select(func.count()).select_from(Company).where(active_filter)).one())
    page_count = max(1, (company_total + 9) // 10)
    page = min(max(page, 1), page_count)
    companies = session.exec(select(Company).where(active_filter).order_by(Company.updated_at.desc()).offset((page - 1) * 10).limit(10)).all()
    company_ids = [company.id for company in companies]
    contacts = session.exec(select(Contact).where(Contact.company_id.in_(company_ids)).order_by(Contact.created_at.desc())).all() if company_ids else []
    routes_by_contact = _routes_by_contact(session, [contact.id for contact in contacts if contact.id is not None])
    all_company_rows = _crm_company_rows(companies, contacts, routes_by_contact)
    company_rows = all_company_rows
    no_go_count = int(session.exec(select(func.count()).select_from(Company).where(no_go_filter)).one())
    no_go_results = []
    if no_go_query.strip():
        needle = f"%{no_go_query.strip()}%"
        no_go_results = session.exec(select(Company).where(no_go_filter).where(Company.name.ilike(needle)).order_by(Company.updated_at.desc()).limit(10)).all()
    return templates.TemplateResponse(
        "crm.html",
        {
            "request": request,
            "settings": get_settings(),
            "app_version": APP_VERSION,
            "message": message,
            "companies": companies,
            "contacts": contacts,
            "company_rows": company_rows,
            "crm_contact_count": sum(row["contact_count"] for row in company_rows),
            "company_total": company_total,
            "library": library,
            "library_label": CUSTOMER_LIBRARIES[library],
            "page": page,
            "page_count": page_count,
            "no_go_count": no_go_count,
            "no_go_query": no_go_query,
            "no_go_results": no_go_results,
            "routes_by_contact": routes_by_contact,
            "display_dt": display_dt,
        },
    )


@app.post("/crm/companies")
def create_crm_company(
    library: str = Form(...),
    company: str = Form(...),
    country: str = Form(""),
    region: str = Form(""),
    website: str = Form(""),
    company_type: str = Form(""),
    priority: str = Form("B"),
    notes: str = Form(""),
    session: Session = Depends(get_session),
):
    customer_library = _customer_library(library)
    company_name = company.strip()
    if not company_name:
        return _redirect_to(f"/crm?library={customer_library}", "公司名称不能为空。")
    existing = session.exec(select(Company).where(Company.name == company_name)).first()
    if existing is not None:
        return _redirect_to(
            f"/crm?library={_customer_library(existing.customer_library)}",
            f"CRM 已有公司：{existing.name}；未改变其所属客户库。",
        )
    record = Company(
        name=company_name,
        customer_library=customer_library,
        country=country.strip() or None,
        region=region.strip() or None,
        website=website.strip() or None,
        company_type=company_type.strip() or None,
        priority=priority.strip() or "B",
        notes=notes.strip() or None,
        source="CRM manual entry",
        status="new",
    )
    session.add(record)
    session.commit()
    return _redirect_to(f"/crm?library={customer_library}", f"已录入{CUSTOMER_LIBRARIES[customer_library]}：{company_name}。")


@app.post("/crm/no-go/import")
async def import_no_go_company_list(
    file: UploadFile | None = None,
    session: Session = Depends(get_session),
    library: str = Form(""),
):
    return_path = f"/crm?library={library}" if library in CUSTOMER_LIBRARIES else "/crm"
    if file is None or not file.filename:
        return _redirect_to(return_path, "请选择 NO-GO 公司文件。")
    payload = await file.read()
    if len(payload) > 5 * 1024 * 1024:
        return _redirect_to(return_path, "NO-GO 文件超过 5 MB，请缩小后重试。")
    try:
        names = parse_no_go_company_file(payload, file.filename)
    except ValueError as exc:
        return _redirect_to(return_path, str(exc))
    source_label = Path(file.filename).name
    try:
        result = import_no_go_companies(session, names, source_label)
    except ValueError as exc:
        return _redirect_to(return_path, str(exc))
    return _redirect_to(
        return_path,
        "NO-GO 公司导入完成："
        f"输入={result['input']}，新增={result['created']}，拉黑现有={result['updated']}，"
        f"已在名单={result['already_no_go']}，重复={result['duplicates']}。",
    )


@app.post("/crm/no-go/feedback")
def send_no_go_feedback(session: Session = Depends(get_session)):
    try:
        result = send_nogo_feedback(session)
    except ValueError as exc:
        return _redirect_to("/crm", str(exc))
    return _redirect_to("/crm", f"NO-GO 反馈已{ '演练生成' if result['status'] == 'dry_run' else '发送' }：{result['count']} 条；默认第一发件邮箱 {result['sender']}。不计入营销日额度。")


@app.get("/rules")
def rules_page(request: Request, message: str = "", session: Session = Depends(get_session)):
    rules = session.exec(select(FollowUpRule).order_by(FollowUpRule.delay_days)).all()
    email_templates = session.exec(
        select(EmailTemplate).where(mail_template_filter()).order_by(EmailTemplate.created_at.desc())
    ).all()
    return templates.TemplateResponse(
        "rules.html",
        {
            "request": request,
            "settings": get_settings(),
            "app_version": APP_VERSION,
            "message": message,
            "rules": rules,
            "cadence": get_followup_cadence(session),
            "templates": email_templates,
        },
    )


@app.get("/compliance")
def compliance_page(request: Request, message: str = "", session: Session = Depends(get_session)):
    suppressions = session.exec(select(Suppression).order_by(Suppression.created_at.desc()).limit(200)).all()
    return templates.TemplateResponse(
        "compliance.html",
        {
            "request": request,
            "settings": get_settings(),
            "app_version": APP_VERSION,
            "message": message,
            "suppressions": suppressions,
            "display_dt": display_dt,
        },
    )


@app.post("/import")
async def import_file(file: UploadFile, session: Session = Depends(get_session)):
    payload = await file.read()
    protected_cc = PrepCC()
    try:
        result = import_contacts(session, payload, file.filename or "customers.xlsx", protected_cc=protected_cc)
    except ValueError as exc:
        return _redirect(f"{exc} Previous draft prep selections are unchanged.")
    prep_count = _set_draft_prep_contacts(session, result["contact_ids"], protected_cc=protected_cc)
    return _redirect(
        f"BD Excel imported. source={result['source_label']}, sheets={result['valid_sheets']}, "
        f"rows_with_email={result['processed_rows']}, companies+{result['created_companies']}/~{result['updated_companies']}, "
        f"contacts+{result['created_contacts']}/~{result['updated_contacts']}, routes+{result['created_routes']}/~{result['updated_routes']}, "
        f"generic_team={result['generic_contacts']}, skipped_no_email={result['skipped_no_email']}, prep={prep_count}"
    )


@app.post("/api/imports/bd-database-json")
async def import_bd_database_json(file: UploadFile, session: Session = Depends(get_session)):
    payload = await file.read()
    try:
        result = import_bd_json_candidates(session, payload, file.filename or "bd-database.json")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    prep_count = _set_draft_prep_contacts(session, result["contact_ids"])
    return {
        "batch_id": result.get("batch_id", ""),
        "source_system": result.get("source_system", ""),
        "selection_rule": result.get("selection_rule", ""),
        "processed": result["processed_rows"],
        "created_companies": result["created_companies"],
        "updated_companies": result["updated_companies"],
        "created_contacts": result["created_contacts"],
        "updated_contacts": result["updated_contacts"],
        "created_routes": result["created_routes"],
        "updated_routes": result["updated_routes"],
        "duplicate_routes": result["duplicates"],
        "draft_prep_items": prep_count,
        "skipped": result.get("skipped", {}),
    }


@app.post("/draft-prep/clear")
def clear_draft_prep(session: Session = Depends(get_session)):
    discard_prep(session)
    session.commit()
    return _redirect("Draft prep list cleared.")


@app.post("/draft-prep/{contact_id}/remove")
def remove_draft_prep_contact(contact_id: int, session: Session = Depends(get_session)):
    discard_prep(session, [contact_id])
    session.commit()
    return _redirect("Removed from draft prep list. CRM record was kept.")


@app.post("/draft-prep/add-from-crm")
def add_draft_prep_from_crm(
    contact_ids: list[int] = Form(default=[]),
    crm_library: str = Form("all"),
    session: Session = Depends(get_session),
):
    if not contact_ids:
        return _redirect("Please select at least one CRM contact.")
    selected_libraries = _customer_libraries_for_contacts(session, contact_ids)
    existing_libraries = {
        _customer_library(library) for library in session.exec(
            select(Company.customer_library).select_from(DraftPrepItem)
            .join(Contact, DraftPrepItem.contact_id == Contact.id)
            .join(Company, Contact.company_id == Company.id)
            .distinct()
        )
    }
    requested_library = crm_library if crm_library in CUSTOMER_LIBRARIES else "all"
    if len(selected_libraries) != 1 or (requested_library != "all" and selected_libraries != {requested_library}):
        return _redirect("CRM selection must contain contacts from exactly one customer library.")
    if existing_libraries and existing_libraries != selected_libraries:
        return _redirect("Draft prep already contains another customer library. Clear or finish it before switching campaigns.")
    added = _add_draft_prep_contacts(session, contact_ids)
    skipped = len(set(contact_ids)) - added
    if skipped:
        return _redirect(f"已加入准备区 {added} 位 CRM 联系人，跳过 {skipped} 位（已在准备区或不再符合条件）。")
    return _redirect(f"Added {added} CRM contact(s) to draft prep.")


def _would_remove_bounced_email(session: Session, normalized_email: str) -> bool:
    # Match cleanup_bounced_contacts before changing the CRM or preparation list.
    bounced = select(BounceRecord.id).where(
        func.lower(func.trim(BounceRecord.recipient_email)) == normalized_email
    ).exists()
    return session.exec(select(Suppression.id).where(
        func.lower(Suppression.email) == normalized_email,
        Suppression.expires_at.is_(None),
        bounced,
    ).limit(1)).first() is not None


def _manual_email_owners(session: Session, email: str) -> list[int]:
    # Older CRM files can differ in case, whitespace or Unicode composition.
    # Two matches already establish ambiguity. Only stream the identity columns.
    key = email_match_key(email)
    local = key.partition("@")[0]
    owners = []
    rows = session.exec(select(Contact.id, Contact.email).execution_options(yield_per=512))
    try:
        for contact_id, stored in rows:
            # IDN validation cannot change the NFC-normalized, lowercase local part.
            if email_local_key(stored) != local:
                continue
            if email_match_key(stored) == key:
                owners.append(contact_id)
                if len(owners) == 2:
                    break
    finally:
        rows.close()
    return owners


@app.post("/draft-prep/add")
def add_draft_prep_contact(
    company: str = Form(...),
    full_name: str = Form(...),
    email: str = Form(...),
    position: str = Form(""),
    country: str = Form(""),
    region: str = Form(""),
    priority: str = Form("B"),
    session: Session = Depends(get_session),
):
    company_name = company.strip()
    full_name = full_name.strip()
    email_check = validate_contact_email(email, check_deliverability=False)
    normalized_email = email_check.normalized_email or email.strip().lower()
    if not company_name or not full_name or email_check.is_blocking:
        return _redirect("Company, contact name and valid email are required.")
    if _would_remove_bounced_email(session, normalized_email):
        return _redirect(BOUNCED_EMAIL_NOTICE)

    owners = _manual_email_owners(session, normalized_email)
    if len(owners) > 1:
        return _redirect("该邮箱对应多名 CRM 联系人，请先核对。未加入准备区。")
    contact = session.get(Contact, owners[0]) if owners else None
    if contact is not None and contact.status != "active":
        return _redirect("该邮箱的联系人已停用，未加入准备区。")
    if contact is None:
        matches = session.exec(select(Company).where(Company.name == company_name).limit(2)).all()
        if len(matches) > 1:
            return _redirect("CRM 中有多家同名公司，未加入准备区。请先核对公司名称。")
        company_record = matches[0] if matches else None
        if company_record is None:
            company_record = Company(
                name=company_name,
                country=country.strip() or None,
                region=region.strip() or None,
                priority=priority.strip() or "B",
            )
            session.add(company_record)
            session.commit()
            session.refresh(company_record)
        else:
            company_record.country = country.strip() or company_record.country
            company_record.region = region.strip() or company_record.region
            company_record.priority = priority.strip() or company_record.priority
        contact = Contact(
            company_id=company_record.id,
            full_name=full_name,
            first_name=full_name.split(" ")[0],
            position=position.strip() or None,
            email=normalized_email,
            is_primary=session.exec(select(Contact.id).where(Contact.company_id == company_record.id).limit(1)).first() is None,
            status="active",
        )
        company_record.updated_at = utc_now()
        session.add(contact)
        session.add(company_record)
        session.commit()
        session.refresh(contact)

    _sync_primary_email_route(session, contact)
    session.commit()
    if not session.exec(select(DraftPrepItem).where(DraftPrepItem.contact_id == contact.id)).first():
        session.add(DraftPrepItem(contact_id=contact.id))
        session.commit()
    return _redirect("Customer added to draft prep list.")


@app.post("/draft-prep/{contact_id}/update")
def update_draft_prep_contact(
    contact_id: int,
    company: str = Form(...),
    full_name: str = Form(...),
    email: str = Form(...),
    position: str = Form(""),
    country: str = Form(""),
    region: str = Form(""),
    priority: str = Form("B"),
    session: Session = Depends(get_session),
):
    # Recipient edits and queue transitions must agree on the same current row.
    with QUEUE_PROCESSING_LOCK:
        contact = session.get(Contact, contact_id, populate_existing=True)
        if contact is None:
            return _redirect("Contact not found.")
        email_check = validate_contact_email(email, check_deliverability=False)
        normalized_email = email_check.normalized_email or email.strip().lower()
        if email_check.is_blocking:
            return _redirect("Please enter a valid email before saving.")
        email_to_save = normalized_email
        if normalized_email != contact.email:
            protected_draft = session.exec(select(EmailDraft.id).where(
                EmailDraft.contact_id == contact.id,
                EmailDraft.status.in_(("queued", "sending", "send_unknown")),
            ).limit(1)).first()
            if protected_draft is not None:
                if email_match_key(normalized_email) != email_match_key(contact.email):
                    return _redirect("Contact has queued or unresolved delivery. Cancel queued drafts and verify in-flight delivery before changing this email.")
                # The queue snapshot stores the original spelling of the recipient.
                email_to_save = contact.email
        if _would_remove_bounced_email(session, normalized_email):
            return _redirect(BOUNCED_EMAIL_NOTICE)
        if any(owner != contact_id for owner in _manual_email_owners(session, normalized_email)):
            return _redirect("Another CRM contact already uses this email.")
        company_name = company.strip()
        previous_company = session.get(Company, contact.company_id)
        same_company = previous_company is not None and (previous_company.name or "").strip() == company_name
        if previous_company and not same_company:
            has_history = session.exec(select(EmailDraft.id).where(EmailDraft.contact_id == contact.id).limit(1)).first() is not None
            has_history = has_history or session.exec(select(SendRecord.id).where(SendRecord.contact_id == contact.id).limit(1)).first() is not None
            if has_history:
                return _redirect("Contact has draft/send history; resolve company reassignment separately.")
        if not company_name or not full_name.strip():
            return _redirect("Company and contact name are required.")
        # The edit form carries a name, but different libraries can share it.
        if same_company:
            company_record = previous_company
        else:
            matches = session.exec(select(Company).where(Company.name == company_name).limit(2)).all()
            if len(matches) > 1:
                return _redirect("CRM 中有多家同名公司，本次修改未保存。请先核对公司名称。")
            company_record = matches[0] if matches else None
        if company_record is None:
            company_record = Company(name=company_name)
            session.add(company_record)
            session.flush()
        company_record.country = country.strip() or company_record.country
        company_record.region = region.strip() or company_record.region
        company_record.priority = priority.strip() or company_record.priority
        company_record.updated_at = utc_now()
        # The scan commits "bounced" before cleanup. Check both states in the
        # write itself, without excluding legacy rows with a NULL status.
        name = full_name.strip()
        changed = session.exec(update(Contact).where(
            Contact.id == contact_id,
            func.coalesce(Contact.status, "").not_in(("bounced", "bounced_email_removed")),
        ).values(
            company_id=company_record.id, full_name=name, first_name=name.split(" ")[0],
            position=position.strip() or None, email=email_to_save, updated_at=utc_now(),
        ))
        if changed.rowcount != 1:
            session.rollback()
            return _redirect("原邮箱已因退信停用。请通过「手动添加客户」录入新邮箱。")
        _sync_primary_email_route(session, contact)
        session.commit()
    return _redirect("Draft prep customer updated.")


@app.get("/templates/{template_id}/preview")
def template_preview(template_id: int, session: Session = Depends(get_session)):
    row = session.exec(
        select(EmailTemplate.subject, EmailTemplate.cc_enabled, EmailTemplate.cc_emails, EmailTemplate.body_html)
        .where(EmailTemplate.id == template_id, EmailTemplate.is_active.is_(True), mail_template_filter())
    ).first()
    if row is None:
        raise HTTPException(404, "模板不存在或已停用")
    return {"subject": row.subject, "cc": (row.cc_emails or "-") if row.cc_enabled else "未启用",
            "body": row.body_html}


@app.get("/templates")
def templates_page(request: Request, message: str = "", session: Session = Depends(get_session)):
    email_templates = session.exec(
        select(EmailTemplate)
        .where(mail_template_filter(), EmailTemplate.is_active.is_(True))
        .order_by(EmailTemplate.created_at.desc())
    ).all()
    signature_template = get_signature_template(session)
    return templates.TemplateResponse(
        "templates.html",
        {
            "request": request,
            "settings": get_settings(),
            "app_version": APP_VERSION,
            "message": message,
            "templates": email_templates,
            "signature_template": signature_template,
            "default_signature_template_name": DEFAULT_SIGNATURE_TEMPLATE_NAME,
        },
    )


@app.get("/planner")
def planner_page(request: Request, message: str = "", session: Session = Depends(get_session)):
    first_touch_templates = session.exec(
        select(EmailTemplate)
        .where(EmailTemplate.template_type == "first_touch", EmailTemplate.is_active.is_(True))
        .order_by(EmailTemplate.name)
    ).all()
    policies = {
        policy.template_id: policy
        for policy in session.exec(select(TemplateRotationPolicy)).all()
    }
    return templates.TemplateResponse(
        "planner.html",
        {
            "request": request,
            "settings": get_settings(),
            "app_version": APP_VERSION,
            "message": message,
            "template_rows": [
                {"template": template, "policy": policies.get(template.id)}
                for template in first_touch_templates
            ],
        },
    )


@app.post("/planner/policies/{template_id}")
def save_planner_policy(
    template_id: int,
    scope: str = Form("general"),
    match_keywords: str = Form(""),
    priority: int = Form(100),
    is_enabled: bool = Form(False),
    session: Session = Depends(get_session),
):
    try:
        update_rotation_policy(
            session,
            template_id,
            scope=scope,
            match_keywords=match_keywords,
            priority=priority,
            is_enabled=is_enabled,
        )
    except ValueError as exc:
        return _redirect_to("/planner", str(exc))
    session.commit()
    return _redirect_to("/planner", "模板轮换策略已保存。")


@app.post("/api/planner/run")
def run_integrated_planner(
    customer_library: str = Form(""),
    limit: int = Form(5000),
    session: Session = Depends(get_session),
):
    """Read-only planning endpoint; it cannot create a draft, queue item, or send."""
    bounded_limit = max(1, min(limit, 5000))
    try:
        plan = build_batch_plan(session, customer_library=customer_library, limit=bounded_limit)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return JSONResponse(plan)


@app.post("/templates")
def create_template(
    name: str = Form(...),
    template_type: str = Form("first_touch"),
    subject: str = Form(...),
    body_html: str = Form(...),
    body_text: str = Form(""),
    cc_enabled: bool = Form(False),
    cc_emails: str = Form(""),
    target_countries: str = Form("通用"),
    target_types: str = Form("通用"),
    product_tags: str = Form("通用"),
    session: Session = Depends(get_session),
):
    body_html = _normalize_template_body(body_html)
    body_text = body_text or _editor_body_text(body_html)
    try:
        _create_mail_template_version(
            session,
            name=name,
            template_type=template_type,
            subject=subject,
            body_html=body_html,
            body_text=body_text,
            cc_enabled=cc_enabled,
            cc_emails=cc_emails,
            target_countries=target_countries,
            target_types=target_types,
            product_tags=product_tags,
        )
    except TemplateFieldResolutionError as exc:
        return _redirect_to("/templates", str(exc))
    session.commit()
    return _redirect_to("/templates", "Template version saved with a new immutable ID.")


@app.post("/templates/signature")
def save_signature_template(
    name: str = Form(DEFAULT_SIGNATURE_TEMPLATE_NAME),
    body_html: str = Form(...),
    body_text: str = Form(""),
    session: Session = Depends(get_session),
):
    body_html = _normalize_template_body(body_html)
    if not body_html:
        return _redirect_to("/templates", "Signature body is empty.")
    body_text = body_text or _editor_body_text(body_html)
    error = _save_signature_version(session, body_html, body_text, name)
    return _redirect_to("/templates", error or "Signature template saved.")


@app.post("/templates/signature/import-docx")
async def import_signature_template_file(
    file: UploadFile,
    name: str = Form(DEFAULT_SIGNATURE_TEMPLATE_NAME),
    session: Session = Depends(get_session),
):
    if not (file.filename or "").lower().endswith(".docx"):
        return _redirect_to("/templates", "Please upload a .docx signature template file.")
    payload = await file.read()
    try:
        body_html = parse_docx_signature_html(payload, include_text=True)
    except ValueError as exc:
        return _redirect_to("/templates", str(exc))
    body_html = _normalize_template_body(body_html)
    body_text = _editor_body_text(body_html)
    error = _save_signature_version(session, body_html, body_text, name)
    return _redirect_to("/templates", error or "Signature DOCX imported into the shared template store.")


def _editable_mail_template(session: Session, template_id: int, source_created_at: str | None) -> EmailTemplate | None:
    template = session.get(EmailTemplate, template_id, populate_existing=True)
    if template is None or not template.is_active or is_signature_template(template):
        return None
    # An unused template may be deleted and its numeric ID reused while a form is open.
    if source_created_at is not None:
        created_at = template.created_at.isoformat() if template.created_at else "unknown"
        if source_created_at != created_at:
            return None
    return template


@app.post("/templates/{template_id}/settings")
def update_template(
    template_id: int,
    name: str = Form(...),
    template_type: str = Form("first_touch"),
    subject: str = Form(...),
    body_html: str = Form(...),
    body_text: str = Form(""),
    cc_enabled: bool = Form(False),
    cc_emails: str = Form(""),
    target_countries: str = Form("通用"),
    target_types: str = Form("通用"),
    product_tags: str = Form("通用"),
    is_active: bool = Form(False),
    session: Session = Depends(get_session),
    source_created_at: Annotated[str | None, Form()] = None,
):
    template = _editable_mail_template(session, template_id, source_created_at)
    if template is None:
        return _redirect_to("/templates", "Template changed or unavailable. Refresh the template list and try again.")
    body_html = _normalize_template_body(body_html)
    body_text = body_text or _editor_body_text(body_html)
    try:
        new_template = _create_mail_template_version(
            session,
            name=name,
            template_type=template_type,
            subject=subject,
            body_html=body_html,
            body_text=body_text,
            cc_enabled=cc_enabled,
            cc_emails=cc_emails,
            target_countries=target_countries,
            target_types=target_types,
            product_tags=product_tags,
            is_active=is_active,
            replaces_template_id=template.id,
        )
    except TemplateFieldResolutionError as exc:
        return _redirect_to("/templates", str(exc))
    session.commit()
    return _redirect_to(
        "/templates",
        f"Template version saved. Previous ID={template.id}; new ID={new_template.id}.",
    )


@app.post("/templates/{template_id}/delete")
def delete_template(
    template_id: int,
    session: Session = Depends(get_session),
    source_created_at: Annotated[str | None, Form()] = None,
):
    template = _editable_mail_template(session, template_id, source_created_at)
    if template is None:
        return _redirect_to("/templates", "Template changed or unavailable. Refresh the template list and try again.")

    draft_count = session.exec(select(func.count(EmailDraft.id)).where(EmailDraft.template_id == template_id)).one()
    send_count = session.exec(
        select(func.count(SendRecord.id)).where(
            (SendRecord.template_id == template_id)
            | (SendRecord.signature_template_id == template_id)
        )
    ).one()
    rule_count = session.exec(select(func.count(FollowUpRule.id)).where(FollowUpRule.template_id == template_id)).one()
    # Keep the saved cadence's template ID reserved even before its first draft.
    if get_followup_cadence(session).template_id == template_id:
        rule_count += 1
    policy_count = session.exec(
        select(func.count(TemplateRotationPolicy.id)).where(TemplateRotationPolicy.template_id == template_id)
    ).one()
    handoff_count = session.exec(
        select(func.count(QueueHandoffRun.id)).where(QueueHandoffRun.template_id == template_id)
    ).one()
    if draft_count or send_count or rule_count or policy_count or handoff_count:
        template.is_active = False
        template.updated_at = utc_now()
        session.add(template)
        session.commit()
        return _redirect_to(
            "/templates",
            f"Template is used by {draft_count} draft(s), {send_count} send record(s), "
            f"{rule_count} follow-up rule(s), {policy_count} rotation policy record(s), and "
            f"{handoff_count} queue handoff(s), so it was deactivated instead of deleted.",
        )

    template_name = template.name
    session.delete(template)
    session.commit()
    return _redirect_to("/templates", f"Template deleted: {template_name}")


@app.post("/templates/import")
async def import_template_file(
    file: UploadFile,
    name: str = Form(...),
    template_type: str = Form("first_touch"),
    subject: str = Form(...),
    body_text: str = Form(""),
    target_countries: str = Form("通用"),
    target_types: str = Form("通用"),
    product_tags: str = Form("通用"),
    session: Session = Depends(get_session),
):
    payload = await file.read()
    try:
        body_html = payload.decode("utf-8-sig")
    except UnicodeDecodeError:
        return _redirect_to("/templates", "Template file must be UTF-8 encoded.")
    if not body_html.strip():
        return _redirect_to("/templates", "Template file is empty.")
    text_file = (file.filename or "").lower().endswith((".txt", ".md", ".markdown"))
    body_html = _normalize_template_body(body_html, text_file=text_file)
    body_text = body_text or _editor_body_text(body_html)
    try:
        _create_mail_template_version(
            session,
            name=name,
            template_type=template_type,
            subject=subject,
            body_html=body_html,
            body_text=body_text,
            cc_enabled=False,
            cc_emails=None,
            target_countries=target_countries,
            target_types=target_types,
            product_tags=product_tags,
        )
    except TemplateFieldResolutionError as exc:
        return _redirect_to("/templates", str(exc))
    session.commit()
    return _redirect_to("/templates", "Template imported as a new immutable version.")


@app.post("/templates/import-docx")
async def import_docx_template_file(
    file: UploadFile,
    name: str = Form(""),
    template_type: str = Form("first_touch"),
    subject: str = Form(""),
    target_countries: str = Form("通用"),
    target_types: str = Form("通用"),
    product_tags: str = Form("通用"),
    session: Session = Depends(get_session),
):
    if not (file.filename or "").lower().endswith(".docx"):
        return _redirect_to("/templates", "Please upload a .docx template file.")
    template_name = name.strip() or _template_name_from_upload(file.filename)
    if not template_name:
        return _redirect_to("/templates", "Template name is empty.")
    payload = await file.read()
    try:
        subject, body_html, body_text = parse_docx_email_template(payload, fallback_subject=subject)
    except ValueError as exc:
        return _redirect_to("/templates", str(exc))
    try:
        _create_mail_template_version(
            session,
            name=template_name,
            template_type=template_type,
            subject=subject,
            body_html=body_html,
            body_text=body_text,
            cc_enabled=False,
            cc_emails=None,
            target_countries=target_countries,
            target_types=target_types,
            product_tags=product_tags,
        )
    except TemplateFieldResolutionError as exc:
        return _redirect_to("/templates", str(exc))
    session.commit()
    return _redirect_to("/templates", f"DOCX template imported as a new immutable version. Subject: {subject}")


@app.post("/senders")
def create_sender(
    name: str = Form(...),
    email: str = Form(...),
    smtp_host: str = Form(...),
    smtp_port: int = Form(587),
    smtp_username: str = Form(""),
    smtp_password: str = Form(""),
    password_env: str = Form(""),
    daily_limit: int = Form(30),
    window_start: str = Form("09:30"),
    window_end: str = Form("17:30"),
    send_timezone: str = Form("Europe/London"),
    send_windows: str = Form("09:30-11:30, 14:00-16:30"),
    interval_mode: str = Form("random"),
    random_delay_min_seconds: str = Form("180"),
    random_delay_max_seconds: str = Form("600"),
    fixed_delay_seconds: str = Form("300"),
    enable_open_tracking: bool = Form(False),
    session: Session = Depends(get_session),
):
    try:
        start, end, zone, windows = _parse_sender_schedule(window_start, window_end, send_timezone, send_windows)
        delay_min, delay_max = _parse_delay_settings(
            interval_mode, random_delay_min_seconds, random_delay_max_seconds, fixed_delay_seconds,
        )
    except ValueError as exc:
        return _redirect_to("/settings", str(exc))
    address = email.strip().lower()
    sender = SenderAccount(
        name=name,
        email=address,
        smtp_host=smtp_host,
        smtp_port=smtp_port,
        smtp_username=smtp_username or address,
        password_env=password_env or None,
        smtp_password_encrypted=encrypt_secret(smtp_password) if smtp_password else None,
        daily_limit=daily_limit,
        window_start=start,
        window_end=end,
        send_timezone=zone,
        send_windows_json=windows,
        random_delay_min_seconds=delay_min,
        random_delay_max_seconds=delay_max,
        enable_open_tracking=enable_open_tracking,
    )
    session.add(sender)
    session.commit()
    return _redirect_to("/settings", "Sender account saved.")


@app.post("/senders/{sender_id}/daily-limit")
def update_sender_daily_limit(
    sender_id: int,
    daily_limit: int = Form(...),
    session: Session = Depends(get_session),
):
    sender = session.get(SenderAccount, sender_id)
    if sender is None:
        return _redirect_to("/settings", "Sender account not found.")
    if daily_limit < 1:
        return _redirect_to("/settings", "Daily max must be at least 1.")
    if daily_limit > 10000:
        return _redirect_to("/settings", "Daily max is too high for this local BD tool.")
    sender.daily_limit = daily_limit
    sender.updated_at = utc_now()
    session.add(sender)
    session.commit()
    advice = get_sending_limit_advice(sender)
    return _redirect_to("/settings", f"Daily max updated to {daily_limit}. Suggested BD volume for this mailbox: {advice.recommended_daily_limit}/day.")


@app.post("/senders/{sender_id}/window")
def update_sender_window(
    sender_id: int,
    window_start: str = Form(...),
    window_end: str = Form(...),
    session: Session = Depends(get_session),
):
    sender = session.get(SenderAccount, sender_id)
    if sender is None:
        return _redirect_to("/settings", "Sender account not found.")
    try:
        parsed_window_start, parsed_window_end = _parse_sender_window(window_start, window_end)
        parsed_windows = parse_sender_windows_text(
            f"{parsed_window_start.strftime('%H:%M')}-{parsed_window_end.strftime('%H:%M')}")
    except ValueError as exc:
        return _redirect_to("/settings", str(exc))
    sender.window_start = parsed_window_start
    sender.window_end = parsed_window_end
    sender.send_windows_json = parsed_windows
    sender.updated_at = utc_now()
    session.add(sender)
    session.flush()
    rescheduled = _reschedule_sender_queue(session, sender)
    session.commit()
    session.refresh(sender)
    if sender.window_start != parsed_window_start or sender.window_end != parsed_window_end:
        return _redirect_to("/settings", "Sender window save failed. Please retry after restarting the app.")
    return _redirect_to(
        "/settings",
        f"Sender window updated to {format_sender_windows(sender)}. Rescheduled queued drafts: {rescheduled}.",
    )


@app.post("/senders/{sender_id}/settings")
def update_sender_settings(
    sender_id: int,
    name: str = Form(...),
    email: str = Form(...),
    smtp_host: str = Form(...),
    smtp_port: int = Form(587),
    smtp_username: str = Form(""),
    smtp_password: str = Form(""),
    password_env: str = Form(""),
    daily_limit: int = Form(30),
    window_start: str = Form("09:30"),
    window_end: str = Form("17:30"),
    send_timezone: str | None = Form(None),
    send_windows: str | None = Form(None),
    interval_mode: str = Form("random"),
    random_delay_min_seconds: str = Form("180"),
    random_delay_max_seconds: str = Form("600"),
    fixed_delay_seconds: str = Form("300"),
    enable_open_tracking: bool = Form(False),
    is_active: bool = Form(False),
    session: Session = Depends(get_session),
):
    sender = session.get(SenderAccount, sender_id)
    if sender is None:
        return _redirect_to("/settings", "Sender account not found.")
    if daily_limit < 1:
        return _redirect_to("/settings", "Daily max must be at least 1.")
    try:
        # 旧客户端可能不传多时段和时区。缺少字段时保留当前设置，显式留空则按表单解析。
        start, end, zone, windows = _parse_sender_schedule(
            window_start, window_end,
            send_timezone if isinstance(send_timezone, str) else sender.send_timezone or get_settings().app_timezone,
            send_windows if isinstance(send_windows, str) else format_sender_windows(sender),
        )
        delay_min, delay_max = _parse_delay_settings(
            interval_mode, random_delay_min_seconds, random_delay_max_seconds, fixed_delay_seconds,
        )
    except ValueError as exc:
        return _redirect_to("/settings", str(exc))

    address = email.strip().lower()
    sender.name = name
    sender.email = address
    sender.smtp_host = smtp_host
    sender.smtp_port = smtp_port
    sender.smtp_username = smtp_username or address
    if smtp_password:
        sender.smtp_password_encrypted = encrypt_secret(smtp_password)
    sender.password_env = password_env or None
    sender.daily_limit = daily_limit
    sender.window_start = start
    sender.window_end = end
    sender.send_timezone = zone
    sender.send_windows_json = windows
    sender.random_delay_min_seconds = delay_min
    sender.random_delay_max_seconds = delay_max
    sender.enable_open_tracking = enable_open_tracking
    sender.is_active = is_active
    sender.updated_at = utc_now()
    session.add(sender)
    session.flush()
    rescheduled = _reschedule_sender_queue(session, sender)
    session.commit()
    session.refresh(sender)
    if sender.send_timezone != zone or format_sender_windows(sender) != format_sender_windows(
        SenderAccount(
            name="verification",
            email="verification@example.com",
            smtp_host="localhost",
            send_windows_json=windows,
        )
    ):
        return _redirect_to("/settings", "Sender settings saved, but send-window verification failed. Please retry after restarting the app.")
    return _redirect_to(
        "/settings",
        f"Sender settings updated. Timezone: {sender.send_timezone}; windows: {format_sender_windows(sender)}. Rescheduled queued drafts: {rescheduled}.",
    )


@app.post("/drafts/generate")
def generate_drafts(
    template_id: int = Form(...),
    contact_ids: list[int] = Form(default=[]),
    session: Session = Depends(get_session),
):
    template = session.get(EmailTemplate, template_id)
    if template is None:
        return _redirect("Template not found.")
    if is_signature_template(template):
        return _redirect("Signature templates cannot be used to generate email drafts.")

    if not contact_ids:
        return _redirect("Please select at least one contact before generating drafts.")

    stats = {"processed": 0, "created": 0, "updated": 0, "auto_approved": 0, "exceptions": 0, "skipped": 0}
    for index in range(0, len(contact_ids), DRAFT_GENERATE_BATCH_SIZE):
        batch = contact_ids[index : index + DRAFT_GENERATE_BATCH_SIZE]
        _merge_generate_stats(stats, _generate_drafts_for_contacts(session, template, batch, from_prep=True))
    return _redirect(
        f"Generated/updated {stats['created'] + stats['updated']} draft(s) in batches. "
        f"Auto-approved {stats['auto_approved']}, exceptions {stats['exceptions']}, skipped {stats['skipped']}."
    )


@app.post("/drafts/generate-batch")
def generate_drafts_batch(
    template_id: int = Form(...),
    contact_ids: list[int] = Form(default=[]),
    session: Session = Depends(get_session),
):
    template = session.get(EmailTemplate, template_id)
    if template is None:
        return {"ok": False, "message": "Template not found."}
    if is_signature_template(template):
        return {"ok": False, "message": "Signature templates cannot be used to generate email drafts."}
    if not contact_ids:
        return {"ok": False, "message": "Please select at least one contact before generating drafts."}
    batch = contact_ids[:DRAFT_GENERATE_BATCH_SIZE]
    stats = _generate_drafts_for_contacts(session, template, batch, from_prep=True)
    return {
        "ok": True,
        "batch_size": DRAFT_GENERATE_BATCH_SIZE,
        "requested": len(batch),
        "stats": stats,
    }


@app.post("/drafts/{draft_id}/approve")
def approve(draft_id: int, session: Session = Depends(get_session)):
    try:
        approve_draft(session, draft_id)
        return _redirect("Draft approved.")
    except ValueError as exc:
        return _redirect(str(exc))


@app.post("/drafts/bulk-approve")
def bulk_approve_drafts(draft_ids: list[int] = Form(default=[]), session: Session = Depends(get_session)):
    if not draft_ids:
        return _redirect("Please select at least one audit exception.")
    approved = approve_drafts(session, draft_ids)
    return _redirect(f"Marked {approved} exception draft(s) as sendable.")


@app.post("/drafts/bulk-delete")
def bulk_delete_drafts(draft_ids: list[int] = Form(default=[]), session: Session = Depends(get_session)):
    if not draft_ids:
        return _redirect("Please select at least one draft to delete.")
    deleted = 0
    with QUEUE_PROCESSING_LOCK:
        for draft_id in dict.fromkeys(draft_ids):
            draft = session.get(EmailDraft, draft_id, populate_existing=True)
            if draft is None or draft.status in {"queued", "sent", "sending", "send_unknown"}:
                continue
            session.delete(draft)
            deleted += 1
        session.commit()
    return _redirect(f"Deleted {deleted} draft(s).")


@app.post("/drafts/{draft_id}/attachments")
def update_draft_attachments(
    draft_id: int,
    attachment_paths: str = Form(""),
    session: Session = Depends(get_session),
):
    with QUEUE_PROCESSING_LOCK:
        return _update_attachments_locked(session, draft_id, attachment_paths)


def _update_attachments_locked(session: Session, draft_id: int, attachment_paths: str):
    draft = session.get(EmailDraft, draft_id, populate_existing=True)
    if draft is None or draft.status not in {"approved", "pending_review"}:
        return _redirect("Attachments can only be edited before queueing.")
    draft.attachment_paths = serialize_attachment_paths(attachment_paths)
    issues = audit_draft(session, draft)
    draft.status = "pending_review"
    draft.error_message = "; ".join(issues) or "Attachments updated. Review and approve before queueing."
    draft.approved_at = None
    draft.updated_at = utc_now()
    session.add(draft)
    session.add(
        EmailEvent(
            draft_id=draft.id,
            event_type="attachments_updated",
            metadata_json=draft.attachment_paths,
        )
    )
    session.commit()
    count = len(parse_attachment_paths(draft.attachment_paths))
    return _redirect(f"Draft attachment path(s) saved: {count}.")


@app.post("/drafts/{draft_id}/queue")
def queue(
    draft_id: int,
    sender_id: int = Form(...),
    session: Session = Depends(get_session),
):
    try:
        queue_draft(session, draft_id, sender_id)
        sync_power_awake(session)
        return _redirect("Draft queued.")
    except ValueError as exc:
        return _redirect(str(exc))


@app.post("/send/start")
def start_send_batch(
    sender_id: int | None = Form(None),
    sender_ids: list[int] = Form(default=[]),
    send_template_id: str = Form(""),
    send_mode: str = Form("single"),
    draft_ids: list[int] = Form(default=[]),
    force_recent_send: bool = Form(False),
    session: Session = Depends(get_session),
):
    with QUEUE_PROCESSING_LOCK:
        return _start_send_batch_locked(
            session, sender_id, sender_ids, send_template_id, send_mode, draft_ids, force_recent_send,
        )


def _start_send_batch_locked(session: Session, sender_id: int | None, sender_ids: list[int],
                             send_template_id: str, send_mode: str, draft_ids: list[int], force_recent_send: bool):
    # Direct Python callers see FastAPI's Form default object; HTTP callers
    # receive a real bool. Only an explicit True is an override.
    force_recent_send = force_recent_send is True
    if not draft_ids:
        return _redirect("Please select at least one approved draft before starting.")
    selected_sender_ids = sender_ids or ([sender_id] if sender_id is not None else [])
    selected_sender_ids = list(dict.fromkeys(selected_sender_ids))
    senders = [session.get(SenderAccount, selected_sender_id) for selected_sender_id in selected_sender_ids]
    senders = [
        sender
        for sender in senders
        if sender is not None and sender.is_active and sender.email != PLACEHOLDER_SENDER_EMAIL
    ]
    if not senders:
        return _redirect("Sender account not found.")
    if send_mode not in {"single", "rotate"}:
        send_mode = "single"
    if send_mode == "single":
        senders = senders[:1]
    local_exclusions: list[str] = []
    draft_ids = list(dict.fromkeys(draft_ids))
    # The roster only needs identifiers and status. Keep the user's order
    # for domain deduplication and sender rotation. Intake rereads each payload.
    roster = session.exec(
        select(EmailDraft).where(EmailDraft.id.in_(draft_ids))
        .options(load_only(EmailDraft.id, EmailDraft.contact_id, EmailDraft.company_id, EmailDraft.status))
        .execution_options(populate_existing=True)
    ).all()
    by_id = {draft.id: draft for draft in roster}
    selected_drafts = [by_id.get(draft_id) for draft_id in draft_ids]
    missing_draft_ids = [draft_id for draft_id, draft in zip(draft_ids, selected_drafts) if draft is None]
    if missing_draft_ids:
        local_exclusions.extend(f"Draft #{draft_id}: missing before handoff" for draft_id in missing_draft_ids)
    local_exclusions.extend(f"Draft #{draft.id}: not approved" for draft in selected_drafts if draft is not None and draft.status != "approved")
    selected_drafts = [draft for draft in selected_drafts if draft is not None and draft.status == "approved"]
    selected_drafts, duplicate_exclusions = _dedupe_batch_drafts(session, selected_drafts)
    local_exclusions.extend(duplicate_exclusions)
    if not selected_drafts:
        return _redirect("Blocked: no confirmed draft remains after local roster exclusions.")
    selected_template_id = int(send_template_id) if send_template_id.strip() else None
    if selected_template_id is not None:
        send_template = session.get(EmailTemplate, selected_template_id)
        if send_template is None:
            return _redirect("Selected send template not found.")
        if is_signature_template(send_template):
            return _redirect("Signature templates cannot be used as send templates.")
    try:
        handoff = create_queue_handoff_locked(
            session,
            [draft.id for draft in selected_drafts],
            [sender.id for sender in senders],
            selected_template_id,
            send_mode,
            allow_recent_duplicate=force_recent_send,
        )
    except ValueError as exc:
        return _redirect(str(exc))
    sync_power_awake(session)
    exclusion_note = f" Local roster exclusions: {len(local_exclusions)}." if local_exclusions else ""
    return _redirect(
        f"Started sending: {handoff.total_count} draft(s) accepted as one queue intake. "
        f"It will import continuously in batches of {handoff.batch_size} with no further confirmation." 
        f"{exclusion_note}"
    )


@app.post("/queue/cancel")
def cancel_queue_items(draft_ids: list[int] = Form(default=[]), session: Session = Depends(get_session)):
    if not draft_ids:
        return _redirect("Please select at least one queued draft to cancel.")
    cancelled_ids = set()
    skipped = 0
    with QUEUE_PROCESSING_LOCK:
        for draft_id in dict.fromkeys(draft_ids):
            # A waiting request may have cached a row before the worker sent it.
            draft = session.get(EmailDraft, draft_id, populate_existing=True)
            if draft is None or draft.status != "queued":
                skipped += 1
                continue
            try:
                cancel_queued_draft(session, draft)
                cancelled_ids.add(draft_id)
            except ValueError:
                skipped += 1
        if cancelled_ids:
            exclude_cancelled_handoff_drafts(session, cancelled_ids)
        session.commit()
    sync_power_awake(session)
    return _redirect(f"Cancelled queued draft(s): {len(cancelled_ids)}. Skipped: {skipped}.")


@app.post("/queue/cancel-all")
def cancel_all_queue(session: Session = Depends(get_session)):
    with QUEUE_PROCESSING_LOCK:
        drafts = session.exec(select(EmailDraft).where(EmailDraft.status == "queued")
                              .execution_options(populate_existing=True)).all()
        for draft in drafts:
            cancel_queued_draft(session, draft)
        handoffs = session.exec(select(QueueHandoffRun).where(QueueHandoffRun.status.in_(("pending", "running")))
                                .execution_options(populate_existing=True)).all()
        for handoff in handoffs:
            handoff.status = "cancelled"
            handoff.updated_at = utc_now()
            session.add(handoff)
        session.commit()
    sync_power_awake(session)
    return _redirect(f"Cancelled all queued drafts: {len(drafts)}. Cancelled pending batches: {len(handoffs)}.")


@app.post("/queue/pause")
def pause_queue(session: Session = Depends(get_session)):
    with QUEUE_PROCESSING_LOCK:
        # The last delivery may have finished while this request waited.
        if not reconcile_queue_state(session)["has_queue"]:
            return _redirect("当前没有待发送队列。")
        set_app_setting(session, "queue_paused", "true")
    sync_power_awake(session)
    return _redirect("发送队列已暂停。")


@app.post("/queue/resume")
def resume_queue(session: Session = Depends(get_session)):
    # Start the write transaction before inspecting the queue so a delayed
    # resume cannot overwrite a pause committed after that inspection.
    session.exec(update(AppSetting).where(
        AppSetting.key == "queue_paused", func.lower(AppSetting.value) == "true"
    ).values(value="false", updated_at=utc_now()))
    queue_state = reconcile_queue_state(session)
    if not queue_state["has_queue"]:
        session.rollback()
        return _redirect("当前没有待发送队列，已回到开始发送。")
    session.commit()
    result = process_due_queue(session, limit=1)
    sync_power_awake(session)
    if result.get("paused"):
        return _redirect("发送队列已暂停，点击继续发送后再处理。")
    return _redirect(
        f"发送队列已继续。立即处理：sent={result['sent']}, failed={result['failed']}, skipped={result['skipped']}。"
    )


@app.post("/drafts/{draft_id}/mark-replied")
def mark_replied(draft_id: int, session: Session = Depends(get_session)):
    draft = session.get(EmailDraft, draft_id)
    if draft is None:
        return _redirect("Draft not found.")
    company = session.get(Company, draft.company_id)
    if company:
        company.status = "replied"
        company.last_contact_at = utc_now()
        company.updated_at = utc_now()
        session.add(company)
    session.add(EmailEvent(draft_id=draft.id, event_type="manual_reply"))
    session.commit()
    return _redirect("Company marked as replied. Follow-ups will stop.")


@app.post("/queue/process")
def process_queue_now(session: Session = Depends(get_session)):
    result = process_due_queue(session)
    if result.get("paused"):
        sync_power_awake(session)
        return _redirect("发送队列已暂停，点击继续发送后再处理。")
    sync_power_awake(session)
    return _redirect(f"Queue processed: sent={result['sent']}, failed={result['failed']}, skipped={result['skipped']}.")


@app.get("/queue/handoff/status")
def queue_handoff_status(session: Session = Depends(get_session)):
    """Read-only progress for the current or most recent one-click intake."""
    handoff = session.exec(
        select(QueueHandoffRun).order_by(QueueHandoffRun.created_at.desc(), QueueHandoffRun.id.desc())
    ).first()
    if handoff is None:
        return {"status": "idle", "total": 0, "cursor": 0, "queued": 0, "excluded": 0, "last_error": None}
    return {
        "id": handoff.id,
        "status": handoff.status,
        "total": handoff.total_count,
        "cursor": handoff.cursor,
        "queued": handoff.queued_count,
        "excluded": handoff.excluded_count,
        "batch_size": handoff.batch_size,
        "last_error": handoff.last_error,
        "updated_at": handoff.updated_at,
    }


@app.post("/followups/scan")
def scan_followups_now(session: Session = Depends(get_session)):
    result = scan_followups(session)
    return _redirect(f"Follow-up scan created {result['followup_drafts']} pending-review draft(s).")


@app.post("/followups/generate-batch")
def generate_followup_batch(
    template_id: int = Form(...),
    limit: int = Form(250),
    priorities: str = Form("A,B,C"),
    session: Session = Depends(get_session),
):
    try:
        result = generate_dual_counter_followups(
            session,
            template_id=template_id,
            priorities=priorities,
            limit=limit,
        )
    except ValueError as exc:
        return _redirect_to("/rules", str(exc))
    return _redirect_to(
        "/rules",
        f"双计数器手动批次已生成 {result['followup_drafts']} / {limit} 封待审核草稿；未启用自动跟进，未发送邮件。",
    )


@app.post("/followup-rules")
def create_followup_rule(
    name: str = Form(...),
    delay_days: int = Form(...),
    template_id: int = Form(...),
    priorities: str = Form("A,B,C"),
    session: Session = Depends(get_session),
):
    return _redirect_to("/rules", "旧版固定延迟规则已停用；请使用双计数器跟进规则。")


@app.post("/followup-cadence")
def update_followup_cadence(
    enabled: bool = Form(False),
    template_id: int | Literal[""] | None = Form(None),
    priorities: str = Form("A,B,C"),
    session: Session = Depends(get_session),
):
    try:
        cadence = save_followup_cadence(
            session,
            enabled=enabled,
            template_id=None if template_id == "" else template_id,
            priorities=priorities,
        )
    except ValueError as exc:
        return _redirect_to("/rules", str(exc))
    state = "已启用" if cadence.enabled else "已保存为停用"
    return _redirect_to(
        "/rules",
        f"双计数器跟进规则{state}：同一联系人每次成功发送后增加 {cadence.contact_step_hours}h；"
        f"更换联系人时，公司级最短间隔 {cadence.company_switch_min_hours}h。",
    )


@app.post("/suppressions")
def add_suppression(email: str = Form(...), reason: str = Form("blacklist"), session: Session = Depends(get_session)):
    normalized = email.strip().lower()
    rule = session.exec(select(Suppression).where(func.lower(Suppression.email) == normalized)).first()
    if rule is None:
        rule = Suppression(email=normalized, reason=reason)
    rule.reason = reason
    rule.expires_at = None
    session.add(rule)
    session.commit()
    return _redirect("Suppression saved.")


@app.get("/tracking/open/{tracking_id}.png")
def open_tracking(tracking_id: str, request: Request, session: Session = Depends(get_session)):
    draft = session.exec(select(EmailDraft).where(EmailDraft.tracking_id == tracking_id)).first()
    if draft:
        session.add(
            EmailEvent(
                draft_id=draft.id,
                event_type="open",
                metadata_json=json.dumps({"user_agent": request.headers.get("user-agent", "")[:200]}),
            )
        )
        session.commit()
    return Response(content=PIXEL, media_type="image/gif", headers={"Cache-Control": "no-store"})


@app.get("/reports/sending.xlsx")
def report(session: Session = Depends(get_session)):
    path = export_sending_report(session)
    if not path.exists():
        raise HTTPException(status_code=404, detail="Report not found.")
    return FileResponse(path, filename=path.name)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/api/sync/bd-database/status")
def bd_database_sync_status(session: Session = Depends(get_session)):
    status = get_bd_master_sync_status(session, get_settings().bd_database_path)
    status["scheduler_running"] = scheduler.running
    return status


features.install(app, templates)
