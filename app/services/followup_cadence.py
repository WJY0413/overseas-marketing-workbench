"""Dual-counter, review-first no-reply follow-up cadence."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, update
from sqlalchemy.orm import load_only
from sqlmodel import Session, select

from app.models import Company, Contact, EmailDraft, EmailEvent, EmailTemplate, SendRecord, Suppression
from app.services.app_settings import get_app_setting, set_app_setting
from app.services.no_go_companies import is_no_go_company
from app.services.render_validation import rendered_message_field_issues
from app.services.signatures import is_signature_template, signature_source
from app.services.suppression import active_suppression_rules, email_matches_suppression_rules
from app.services.templates import render_template
from app.time_utils import utc_now


CADENCE_SETTING_KEY = "followup_dual_counter_v1"
CONTACT_STEP_HOURS = 24
COMPANY_SWITCH_MIN_HOURS = 48
DEFAULT_PRIORITIES = ("A", "B", "C")
OPEN_DRAFT_STATUSES = ("draft", "pending_review", "approved", "queued", "sending", "send_unknown")


@dataclass(frozen=True)
class FollowUpCadence:
    enabled: bool = False
    contact_step_hours: int = CONTACT_STEP_HOURS
    company_switch_min_hours: int = COMPANY_SWITCH_MIN_HOURS
    template_id: int | None = None
    priorities: tuple[str, ...] = DEFAULT_PRIORITIES

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class FollowUpDecision:
    due_at: datetime
    contact_success_count: int
    contact_due_at: datetime | None
    company_switch_applied: bool
    company_switch_due_at: datetime | None


def _positive_int(value: object, field_name: str) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} must be a whole number.") from exc
    if parsed <= 0:
        raise ValueError(f"{field_name} must be greater than zero.")
    return parsed


def _normalise_priorities(value: object) -> tuple[str, ...]:
    if isinstance(value, str):
        parts = value.split(",")
    elif isinstance(value, (list, tuple)):
        parts = value
    else:
        raise ValueError("Priorities must be a comma-separated list.")
    priorities = tuple(dict.fromkeys(str(item).strip().upper() for item in parts if str(item).strip()))
    if not priorities:
        raise ValueError("At least one company priority is required.")
    return priorities


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def get_followup_cadence(session: Session) -> FollowUpCadence:
    raw = get_app_setting(session, CADENCE_SETTING_KEY, "")
    if not raw:
        return FollowUpCadence()
    try:
        payload = json.loads(raw)
        template_id = payload.get("template_id")
        return FollowUpCadence(
            enabled=bool(payload.get("enabled", False)),
            contact_step_hours=_positive_int(payload.get("contact_step_hours", CONTACT_STEP_HOURS), "Contact step"),
            company_switch_min_hours=_positive_int(
                payload.get("company_switch_min_hours", COMPANY_SWITCH_MIN_HOURS), "Company switch minimum"
            ),
            template_id=_positive_int(template_id, "Template ID") if template_id is not None else None,
            priorities=_normalise_priorities(payload.get("priorities", DEFAULT_PRIORITIES)),
        )
    except (TypeError, ValueError, KeyError, json.JSONDecodeError):
        return FollowUpCadence()


def save_followup_cadence(
    session: Session,
    *,
    enabled: bool,
    template_id: int | None,
    priorities: str | list[str] | tuple[str, ...],
) -> FollowUpCadence:
    normalised_priorities = _normalise_priorities(priorities)
    if enabled:
        if template_id is None:
            raise ValueError("Select an active follow-up template before enabling the cadence.")
        template = session.get(EmailTemplate, _positive_int(template_id, "Template ID"))
        if template is None or not template.is_active or template.template_type != "follow_up":
            raise ValueError("Select an active follow-up template before enabling the cadence.")
        if is_signature_template(template):
            raise ValueError("Signature templates cannot be used for follow-up cadence.")
    cadence = FollowUpCadence(
        enabled=enabled,
        template_id=_positive_int(template_id, "Template ID") if template_id is not None else None,
        priorities=normalised_priorities,
    )
    set_app_setting(session, CADENCE_SETTING_KEY, json.dumps(cadence.as_dict(), ensure_ascii=False, separators=(",", ":")))
    return cadence


def _decision_for_contact(records: list[SendRecord], contact_id: int, now: datetime) -> FollowUpDecision:
    """Apply the contact counter and, only when changing contact, the company gate."""
    current_time = _as_utc(now)
    ordered = sorted(records, key=lambda record: (_as_utc(record.sent_at), record.id or 0))
    contact_records = [record for record in ordered if record.contact_id == contact_id]
    contact_due_at = None
    due_at = current_time
    if contact_records:
        contact_due_at = _as_utc(contact_records[-1].sent_at) + timedelta(hours=len(contact_records) * CONTACT_STEP_HOURS)
        due_at = max(due_at, contact_due_at)

    latest_company_record = ordered[-1] if ordered else None
    switched = latest_company_record is not None and latest_company_record.contact_id != contact_id
    company_switch_due_at = None
    if switched:
        company_switch_due_at = _as_utc(latest_company_record.sent_at) + timedelta(hours=COMPANY_SWITCH_MIN_HOURS)
        due_at = max(due_at, company_switch_due_at)

    return FollowUpDecision(
        due_at=due_at,
        contact_success_count=len(contact_records),
        contact_due_at=contact_due_at,
        company_switch_applied=switched,
        company_switch_due_at=company_switch_due_at,
    )


def _successful_history_by_company(session: Session) -> dict[str, list[SendRecord]]:
    records = session.exec(
        select(SendRecord)
        .options(load_only(SendRecord.id, SendRecord.company_id, SendRecord.contact_id, SendRecord.sent_at))
        .where(func.lower(SendRecord.smtp_status) == "sent", SendRecord.sent_at != None)
        .order_by(SendRecord.company_id, SendRecord.sent_at, SendRecord.id)
    ).all()
    history: dict[str, list[SendRecord]] = {}
    for record in records:
        history.setdefault(record.company_id, []).append(record)
    return history


def _open_drafts_for_company(company_id):
    return select(EmailDraft.id).where(
        EmailDraft.company_id == company_id,
        EmailDraft.status.in_(OPEN_DRAFT_STATUSES),
    )


def _followup_candidates(session: Session, history: dict[str, list[SendRecord]]):
    # Use the exact latest record selected by the cadence. Bound the IN list
    # for SQLite and let the existing write-time check handle competing drafts.
    latest = [records[-1].id for records in history.values()]
    for start in range(0, len(latest), 500):
        yield from session.exec(
            select(Company, Contact)
            .select_from(SendRecord)
            .join(Company, Company.id == SendRecord.company_id)
            .join(Contact, Contact.id == SendRecord.contact_id)
            .where(
                SendRecord.id.in_(latest[start:start + 500]),
                Contact.status == "active",
                ~_open_drafts_for_company(Company.id).exists(),
            )
        )


def scan_staged_followups(session: Session) -> dict[str, int] | None:
    """Create at most one pending-review draft per eligible company from sendrecord history."""
    cadence = get_followup_cadence(session)
    if not cadence.enabled or cadence.template_id is None:
        return None
    return generate_dual_counter_followups(
        session,
        template_id=cadence.template_id,
        priorities=cadence.priorities,
    )


def generate_dual_counter_followups(
    session: Session,
    *,
    template_id: int,
    priorities: str | list[str] | tuple[str, ...],
    limit: int | None = None,
) -> dict[str, int]:
    """Create a manually capped, review-only batch using the dual-counter policy."""
    if limit is not None and limit <= 0:
        raise ValueError("Follow-up batch limit must be greater than zero.")
    normalised_priorities = _normalise_priorities(priorities)
    template = session.get(EmailTemplate, template_id)
    if template is None or not template.is_active or template.template_type != "follow_up" or is_signature_template(template):
        return {"followup_drafts": 0}

    generated = 0
    now = utc_now()
    suppression_rules = active_suppression_rules(session.exec(select(Suppression)).all(), now)
    eligible: list[tuple[int, datetime, str, Company, Contact, FollowUpDecision]] = []
    priority_rank = {"A": 0, "B": 1, "C": 2}
    history = _successful_history_by_company(session)
    for company, contact in _followup_candidates(session, history):
        priority = (company.priority or "").strip().upper()
        if is_no_go_company(company) or priority not in normalised_priorities:
            continue
        if email_matches_suppression_rules(suppression_rules, contact.email):
            continue

        decision = _decision_for_contact(history[company.id], contact.id, now)
        if decision.due_at > now:
            continue
        eligible.append((priority_rank.get(priority, 99), decision.due_at, company.id, company, contact, decision))

    selected = sorted(eligible, key=lambda item: (item[0], item[1], item[2]))
    if limit is not None:
        selected = selected[:limit]
    for _, _, _, company, contact, decision in selected:
        source = signature_source(session)
        try:
            subject, html, text, snapshot = render_template(template, company, contact, session=session, source=source)
            render_issues = rendered_message_field_issues(
                subject=subject,
                body_html=html,
                body_text=text,
                recipient_email=contact.email,
                cc_emails=template.cc_emails if template.cc_enabled else None,
            )
            render_error = "; ".join(render_issues) if render_issues else None
        except Exception as exc:
            subject, html, text = template.subject, template.body_html, template.body_text
            snapshot = json.dumps({"template_id": template.id, "render_error": str(exc)}, ensure_ascii=False)
            render_error = f"Template render error: {exc}"
        # Claim the company and recheck the open-draft gate in one write.
        # A reply, NO-GO import or competing scan may have committed during rendering.
        claimed = session.exec(
            update(Company)
            .where(
                Company.id == company.id,
                Company.status == company.status,
                Company.is_blacklisted == company.is_blacklisted,
                Company.priority == company.priority,
                ~_open_drafts_for_company(company.id).exists(),
            )
            .values(status="follow_up_due", next_follow_up_at=decision.due_at, updated_at=now)
            .execution_options(synchronize_session=False)
        )
        if claimed.rowcount != 1:
            continue
        draft = EmailDraft(
            company_id=company.id,
            contact_id=contact.id,
            template_id=template.id,
            signature_template_id=source.template.id if source.template else None,
            subject=subject,
            body_html=html,
            body_text=text,
            cc_emails=template.cc_emails if template.cc_enabled else None,
            status="pending_review",
            follow_up_step=decision.contact_success_count,
            template_snapshot=snapshot,
            error_message=render_error,
        )
        session.add(draft)
        session.flush()
        session.add(
            EmailEvent(
                draft_id=draft.id,
                event_type="followup_dual_counter_pending_review",
                metadata_json=json.dumps(
                    {
                        "policy": "dual_counter_v1",
                        "due_at": decision.due_at.isoformat(),
                        "contact_success_count": decision.contact_success_count,
                        "contact_due_at": decision.contact_due_at.isoformat() if decision.contact_due_at else None,
                        "company_switch_applied": decision.company_switch_applied,
                        "company_switch_due_at": (
                            decision.company_switch_due_at.isoformat() if decision.company_switch_due_at else None
                        ),
                    },
                    ensure_ascii=False,
                ),
            )
        )
        generated += 1
    session.commit()
    result = {"followup_drafts": generated}
    if limit is not None:
        result.update({"eligible": len(eligible), "limit": limit})
    return result
