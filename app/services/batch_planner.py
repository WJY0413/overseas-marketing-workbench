"""Read-only campaign planning driven by persisted template policies.

This deliberately has no template-ID compatibility list.  A template becomes
eligible because its current policy says so; successful use of that same
template for the company is the only rotation exclusion.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterator
from datetime import datetime, timedelta
from heapq import merge

import sqlite3
from types import SimpleNamespace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sqlmodel import Session
    from app.models import Company, Contact, Suppression, TemplateRotationPolicy

from app.services.crm_rules import is_no_go_company
from app.services.email_quality import validate_contact_email
from app.services.crm_rules import email_match_key, primary_contact_rank
from app.services.rotation import (
    SCOPE_GENERAL, SCOPE_MANUAL_ONLY, SCOPE_SPORTS_LINE_MARKING, VALID_SCOPES,
    SPECIALIST_DEFAULT_KEYWORDS, _normal, ensure_rotation_policies, ensure_rotation_policy,
)
from app.services.render_validation import template_references_field
from app.services.suppression import suppression_matches_email
from app.services.template_targeting import product_match_score, template_matches_target
from app.time_utils import persisted_utc, utc_now

SUCCESS_STATUSES = {"sent", "delivered", "accepted"}
ACTIVE_DRAFT_STATUSES = {"pending_review", "approved", "queued", "sending", "send_unknown"}
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
COMPANY_SUCCESS_COOLDOWN_HOURS = 48
RECIPIENT_SUCCESS_COOLDOWN_DAYS = 7
PLANNER_BATCH_SIZE = 125
EMAIL_PLANNER_LIBRARIES = {"terminal", "dealer"}


def _keyword_list(value: str | None) -> list[str]:
    return [item.strip().casefold() for item in (value or "").split(",") if item.strip()]


def _matches_policy(company: Company, policy: TemplateRotationPolicy) -> bool:
    if not policy.is_enabled or policy.scope == SCOPE_MANUAL_ONLY:
        return False
    if policy.scope == SCOPE_GENERAL:
        return True
    context = " ".join(
        _normal(value)
        for value in (company.name, company.company_type, company.source, company.notes, company.company_intro)
    )
    keywords = _keyword_list(policy.match_keywords) or _keyword_list(SPECIALIST_DEFAULT_KEYWORDS)
    return any(keyword in context for keyword in keywords)


def _company_is_no_go(company: Company) -> bool:
    return is_no_go_company(company)


_SuppressionIndex = dict[str, list[tuple[int, "Suppression"]]]


def _is_suppressed(contact: Contact, suppressions: _SuppressionIndex) -> bool:
    # Validated addresses can match only their own mailbox or their exact @domain.
    email = (contact.email or "").strip().casefold()
    domain = "@" + email.rpartition("@")[2]
    matches = merge(suppressions.get(email, ()), suppressions.get(domain, ()))
    return any(suppression_matches_email(item, contact.email) for _, item in matches)


def _eligible_primary_contact(
    contact: Contact | None, suppressions: _SuppressionIndex,
) -> tuple[Contact | None, str | None]:
    if contact is None:
        return None, "no_active_contact"
    if (contact.email_send_status or "include").casefold() != "include":
        return None, "contact_not_included"
    if _normal(contact.priority_roll_status) == "success_locked":
        return None, "source_success_locked"
    email = (contact.email or "").strip()
    # Planner performs deterministic, zero-network eligibility checks.  The
    # handoff's single recipient audit performs the bounded DNS check before a
    # draft can queue, so previewing thousands of companies stays responsive.
    email_check = validate_contact_email(email, check_deliverability=False)
    if email_check.is_blocking:
        return None, "primary_email_quality_invalid"
    if not EMAIL_RE.match(email):
        return None, "primary_email_invalid"
    if _is_suppressed(contact, suppressions):
        return None, "primary_recipient_suppressed"
    return contact, None


def _rows(db, sql, params=(), *, dates=()):
    """Stream projections from the cold SQLite snapshot with ORM-equivalent dates."""
    for row in db.execute(sql, params):
        item = SimpleNamespace(**row)
        for name in dates:
            if row[name] is not None:
                setattr(item, name, datetime.fromisoformat(row[name]))
        yield item


def _latest_successes(session: Session, *, company_since: datetime | None = None,
                      recipient_since: datetime | None = None) -> tuple[dict[str, datetime], dict[str, datetime], dict[str, set[int]]]:
    """Limit cooldown maps to their windows. Template exclusions cover all history."""
    if isinstance(session, sqlite3.Connection):
        records = _rows(session, """SELECT company_id,recipient_email,template_id,smtp_status,
                           sent_at,activity_date FROM activity_records""", dates=("sent_at", "activity_date"))
        return _history_maps(records, company_since, recipient_since)
    from sqlmodel import select
    from app.models import SendRecord

    history = select(
        SendRecord.company_id, SendRecord.recipient_email, SendRecord.template_id,
        SendRecord.smtp_status, SendRecord.sent_at, SendRecord.activity_date,
    ).execution_options(yield_per=PLANNER_BATCH_SIZE)
    return _history_maps(session.exec(history), company_since, recipient_since)


def _history_maps(records, company_since, recipient_since):
    latest_company: dict[str, datetime] = {}
    latest_recipient: dict[str, datetime] = {}
    used_templates: dict[str, set[int]] = defaultdict(set)
    for record in records:
        if (record.smtp_status or "").casefold() not in SUCCESS_STATUSES:
            continue
        sent_at = persisted_utc(record.sent_at or record.activity_date)
        if sent_at is None:
            continue
        company_id = record.company_id
        if company_id and (company_since is None or sent_at >= company_since):
            if company_id not in latest_company or sent_at > latest_company[company_id]:
                latest_company[company_id] = sent_at
        if recipient_since is None or sent_at >= recipient_since:
            recipient_email = email_match_key(record.recipient_email)
            if recipient_email and (recipient_email not in latest_recipient or sent_at > latest_recipient[recipient_email]):
                latest_recipient[recipient_email] = sent_at
        if record.template_id is not None:
            used_templates[company_id].add(record.template_id)
    return latest_company, latest_recipient, used_templates


def _primary_contacts(session: Session, company_ids: list[str]) -> dict[str, Contact]:
    best: dict[str, Contact] = {}
    if not company_ids:
        return best
    if isinstance(session, sqlite3.Connection):
        marks = ",".join("?" for _ in company_ids)
        contacts = _rows(session, f"""SELECT contact_id id,company_id,primary_email email,
                is_primary,priority_contact_rank,email_send_status,priority_roll_status
                FROM contacts WHERE company_id IN ({marks}) AND contact_status='active'""", company_ids)
    else:
        from sqlmodel import select
        from app.models import Contact

        contacts = session.exec(
            select(Contact.id, Contact.company_id, Contact.email, Contact.is_primary,
                   Contact.priority_contact_rank, Contact.email_send_status, Contact.priority_roll_status)
            .where(Contact.company_id.in_(company_ids), Contact.status == "active")
            .execution_options(yield_per=PLANNER_BATCH_SIZE)
        )
    for contact in contacts:
        previous = best.get(contact.company_id)
        if previous is None or primary_contact_rank(contact) < primary_contact_rank(previous):
            best[contact.company_id] = contact
    return best


def _planner_candidates(
    session: Session, customer_library: str, active_company_ids: set[str],
    latest_company_success: dict[str, datetime], company_cooldown_cutoff: datetime,
) -> Iterator[tuple[Company, Contact | None, str | None]]:
    if isinstance(session, sqlite3.Connection):
        op = "=" if customer_library == "terminal" else "!="
        cursor = session.execute(f"""SELECT company_id id,standard_company_name name,country,
                   company_type,source,company_remark notes,company_intro,status,is_blacklisted
                   FROM companies WHERE lower(trim(coalesce(customer_library,''))) {op} 'terminal'
                   ORDER BY rating,standard_company_name""")
        batches = ([SimpleNamespace(**row) for row in rows]
                   for rows in iter(lambda: cursor.fetchmany(PLANNER_BATCH_SIZE), []))
    else:
        from sqlalchemy import func
        from sqlmodel import select
        from app.models import Company

        companies = session.exec(
            select(Company.id, Company.name, Company.country, Company.company_type, Company.source,
                   Company.notes, Company.company_intro, Company.status, Company.is_blacklisted)
            .where(
                (func.lower(func.trim(func.coalesce(Company.customer_library, ""))) == "terminal")
                if customer_library == "terminal" else
                (func.lower(func.trim(func.coalesce(Company.customer_library, ""))) != "terminal")
            )
            .order_by(Company.priority, Company.name)
            .execution_options(yield_per=PLANNER_BATCH_SIZE)
        )
        batches = companies.partitions(PLANNER_BATCH_SIZE)
    for batch in batches:
        reasons = {}
        for company in batch:
            if company.id in active_company_ids:
                reasons[company.id] = "active_draft"
            elif _company_is_no_go(company):
                reasons[company.id] = "no_go_company"
            elif (sent := latest_company_success.get(company.id)) and sent >= company_cooldown_cutoff:
                reasons[company.id] = "company_48h_cooldown"
        primary = _primary_contacts(session, [c.id for c in batch if c.id not in reasons])
        # Read in batches but emit every decision in the original company order.
        for company in batch:
            yield company, primary.get(company.id), reasons.get(company.id)


def build_batch_plan(
    session: Session,
    *,
    customer_library: str,
    limit: int | None = None,
    preview_backfill: bool = False,
) -> dict:
    """Build a read-only plan; it never creates drafts, queue rows, or sends."""
    customer_library = (customer_library or "").strip().lower()
    if customer_library not in EMAIL_PLANNER_LIBRARIES:
        raise ValueError("Email planning requires the terminal or dealer customer library.")
    started_at = utc_now()
    if isinstance(session, sqlite3.Connection):
        from app.catalog import _planner

        if not preview_backfill:
            raise ValueError("SQLite snapshot requires startup policy projection")
        items = _planner(session)["template_rows"]
        templates = [SimpleNamespace(**item["template"]) for item in items]
        policies = {item["template"]["id"]: SimpleNamespace(**item["policy"]) for item in items}
    else:
        from sqlalchemy.orm import load_only
        from sqlmodel import select
        from app.models import EmailDraft, EmailTemplate, Suppression, TemplateRotationPolicy

        policies = {
            policy.template_id: policy
            for policy in session.exec(select(TemplateRotationPolicy)).all()
        }
        template_query = select(EmailTemplate).where(
            EmailTemplate.is_active == True, EmailTemplate.template_type == "first_touch",
        )
        # Backfill checks region variables in the actual source. A warm preview
        # needs only the rotation metadata, even for multi-megabyte templates.
        if not preview_backfill:
            template_query = template_query.options(load_only(
                EmailTemplate.id, EmailTemplate.name, EmailTemplate.target_countries,
                EmailTemplate.target_types, EmailTemplate.product_tags,
            ))
        templates = session.exec(template_query).all()
        if preview_backfill:
            # Project the same startup rules without modifying a persisted policy,
            # even when the profile still needs its first policy backfill.
            from app.services.rotation import policy_values

            policies = {
                t.id: SimpleNamespace(**policy_values(t, policies.get(t.id)))
                for t in templates
            }
    enabled_templates = [
        template for template in templates
        if (policy := policies.get(template.id)) and _matches_policy_placeholder(policy)
    ]
    enabled_templates.sort(key=lambda item: (policies[item.id].priority, item.id or 0))
    # Preserve rule order and duplicates. The matcher still checks each expiry.
    suppressions: _SuppressionIndex = defaultdict(list)
    if isinstance(session, sqlite3.Connection):
        rules = _rows(session, "SELECT email,expires_at FROM suppressions", dates=("expires_at",))
        marks = ",".join("?" for _ in ACTIVE_DRAFT_STATUSES)
        active_company_ids = {r[0] for r in session.execute(
            f"SELECT company_id FROM email_drafts WHERE status IN ({marks})", tuple(ACTIVE_DRAFT_STATUSES)
        )}
    else:
        rules = session.exec(select(Suppression.email, Suppression.expires_at)
                             .execution_options(yield_per=PLANNER_BATCH_SIZE))
        active_company_ids = set(session.exec(
            select(EmailDraft.company_id).where(EmailDraft.status.in_(ACTIVE_DRAFT_STATUSES))
        ).all())
    for index, item in enumerate(rules):
        key = (item.email or "").strip().casefold()
        if key:
            suppressions[key].append((index, item))
    company_cooldown_cutoff = started_at - timedelta(hours=COMPANY_SUCCESS_COOLDOWN_HOURS)
    recipient_cooldown_cutoff = started_at - timedelta(days=RECIPIENT_SUCCESS_COOLDOWN_DAYS)

    latest_company_success, latest_recipient_success, used_templates = _latest_successes(
        session, company_since=company_cooldown_cutoff, recipient_since=recipient_cooldown_cutoff,
    )
    planned: list[dict] = []
    total_newly_queueable = 0
    excluded: list[dict] = []
    already_arranged: list[dict] = []
    candidates = _planner_candidates(
        session, customer_library, active_company_ids, latest_company_success, company_cooldown_cutoff,
    )
    for company, primary, reason in candidates:
        if reason:
            target = already_arranged if reason == "active_draft" else excluded
            target.append({"company_id": company.id, "company": company.name, "reason": reason})
            continue
        contact, contact_reason = _eligible_primary_contact(primary, suppressions)
        if contact is None:
            excluded.append({"company_id": company.id, "company": company.name, "reason": contact_reason})
            continue
        if (last_success := latest_recipient_success.get(email_match_key(contact.email))) and last_success >= recipient_cooldown_cutoff:
            excluded.append({"company_id": company.id, "company": company.name, "reason": "recipient_7d_cooldown"})
            continue
        compatible = [
            template for template in enabled_templates
            if _matches_policy(company, policies[template.id]) and template_matches_target(template, company)
        ]
        unused = [template for template in compatible if template.id not in used_templates.get(company.id, ())]
        # Product tags are an advisory preference only: a non-match remains
        # eligible once country and customer-type tags have passed.
        unused.sort(key=lambda template: (product_match_score(template, company), policies[template.id].priority, template.id or 0))
        if not unused:
            excluded.append({
                "company_id": company.id,
                "company": company.name,
                "reason": "no_compatible_unused_template",
            })
            continue
        total_newly_queueable += 1
        if limit is not None and len(planned) >= limit:
            continue
        chosen = unused[0]
        planned.append({
            "company_id": company.id,
            "company": company.name,
            "contact_id": contact.id,
            "recipient_email": contact.email,
            "template_id": chosen.id,
            "template_name": chosen.name,
            "available_template_ids": [template.id for template in unused],
        })
    return {
        "ok": True,
        "read_only": True,
        "customer_library": customer_library,
        "generated_at": started_at.isoformat(),
        "summary": {
            "already_arranged": len(already_arranged),
            "newly_queueable": len(planned),
            "total_newly_queueable": total_newly_queueable,
            "plan_truncated": total_newly_queueable > len(planned),
            "excluded": len(excluded),
            "no_compatible_unused_template": sum(
                1 for item in excluded if item["reason"] == "no_compatible_unused_template"
            ),
            "company_48h_cooldown": sum(1 for item in excluded if item["reason"] == "company_48h_cooldown"),
            "recipient_7d_cooldown": sum(1 for item in excluded if item["reason"] == "recipient_7d_cooldown"),
            "source_success_locked": sum(1 for item in excluded if item["reason"] == "source_success_locked"),
            "enabled_rotation_templates": len(enabled_templates),
        },
        "planned": planned,
        "already_arranged": already_arranged,
        "excluded": excluded,
    }


def _matches_policy_placeholder(policy: TemplateRotationPolicy) -> bool:
    """Filter disabled/manual policies before per-company context is available."""
    return policy.is_enabled and policy.scope != SCOPE_MANUAL_ONLY


def update_rotation_policy(
    session: Session,
    template_id: int,
    *,
    scope: str,
    match_keywords: str | None,
    priority: int,
    is_enabled: bool,
) -> TemplateRotationPolicy:
    from app.models import EmailTemplate

    if scope not in VALID_SCOPES:
        raise ValueError("Unknown template rotation scope.")
    template = session.get(EmailTemplate, template_id, populate_existing=True)
    if template is None or template.template_type != "first_touch":
        raise ValueError("Template must be a first-touch template.")
    if not template.is_active:
        raise ValueError("该模板已停用，请刷新后选择当前模板。")
    if template_references_field(template, "region"):
        raise ValueError("Templates that require company region cannot participate in automatic rotation.")
    policy = ensure_rotation_policy(session, template)
    policy.scope = scope
    policy.match_keywords = ",".join(_keyword_list(match_keywords)) or None
    policy.priority = max(0, priority)
    policy.is_enabled = is_enabled
    policy.updated_at = utc_now()
    session.add(policy)
    return policy


def preview(session: Session, customer_library: str, limit: int, *, before_startup: bool = False):
    """One request contract for the deferred and initialized applications."""
    from starlette.responses import JSONResponse

    try:
        result = build_batch_plan(
            session,
            customer_library=customer_library,
            limit=max(1, min(limit, 5000)),
            preview_backfill=before_startup,
        )
    except ValueError as exc:
        return JSONResponse({"detail": str(exc)}, status_code=422)
    return JSONResponse(result)
