"""Local GET projections. No ORM imports, migrations, attachment reads or dispatch."""

import sqlite3
import string
from contextlib import closing
from datetime import datetime
from types import SimpleNamespace

from app.config import get_settings
from app.mail_store import MAIL_TABLES, database, tables_in
from app.services.crm_rules import (
    CUSTOMER_LIBRARIES,
    NO_GO_STATUSES,
    _crm_company_rows,
    _customer_library,
)
from app.time_utils import display_dt
from app.version import APP_VERSION


def _dt(value):
    return display_dt(datetime.fromisoformat(value) if value else None)


def _rows(db, statement, parameters=()):
    return [SimpleNamespace(**row) for row in db.execute(statement, parameters)]


def _crm(db, args, page):
    library = _customer_library(args.get("library", "terminal"))
    query = args.get("no_go_query", "")
    blocked = (
        "lower(trim(coalesce(status,''),?)) IN ("
        + ",".join("?" for _ in NO_GO_STATUSES)
        + ")"
    )
    params = (string.whitespace, *NO_GO_STATUSES)
    active = f"""is_blacklisted=0 AND NOT ({blocked}) AND
        (lower(trim(coalesce(customer_library,'')))='terminal')=?"""
    suppressed = f"(is_blacklisted=1 OR {blocked})"
    filters = (*params, library == "terminal")
    total, no_go_count = db.execute(
        f"""SELECT count(*) FILTER (WHERE {active}),
        count(*) FILTER (WHERE {suppressed}) FROM companies""",
        (*filters, *params),
    ).fetchone()
    pages = max(1, (total + 9) // 10)
    page = min(max(1, page), pages)
    companies = _rows(
        db,
        f"""SELECT company_id id,standard_company_name name,rating priority,
        country,primary_business_region region,company_type,source,company_remark notes,
        last_contact_at,next_follow_up_at FROM companies WHERE {active}
        ORDER BY updated_at DESC LIMIT 10 OFFSET ?""",
        (*filters, (page - 1) * 10),
    )
    contacts, routes = [], {}
    if companies:
        ids = [c.id for c in companies]
        where = "company_id IN (" + ",".join("?" for _ in ids) + ")"
        contacts = _rows(
            db,
            f"""SELECT contact_id id,company_id,contact_name full_name,
            contact_position position,primary_email email,is_primary,contact_status status
            FROM contacts WHERE {where} ORDER BY created_at DESC""",
            ids,
        )
        # Scope by company, not one host parameter per contact.
        for route in _rows(
            db,
            f"""SELECT r.contact_id,r.route_type,r.route_value,r.source,
            r.raw_cell,r.is_primary FROM contact_routes r JOIN contacts c USING(contact_id)
            WHERE c.{where} ORDER BY r.route_type,r.route_value""",
            ids,
        ):
            routes.setdefault(route.contact_id, []).append(route)
    results = []
    if query.strip():
        results = _rows(
            db,
            f"""SELECT standard_company_name name, country, company_type,
            source, updated_at FROM companies WHERE {suppressed}
            AND lower(standard_company_name) LIKE lower(?) ORDER BY updated_at DESC LIMIT 10""",
            (*params, f"%{query.strip()}%"),
        )
    return dict(
        company_rows=_crm_company_rows(companies, contacts, routes),
        company_total=total,
        library=library,
        library_label=CUSTOMER_LIBRARIES[library],
        page=page,
        page_count=pages,
        no_go_count=no_go_count,
        no_go_query=query,
        no_go_results=results,
    )


def _history(db):
    from app.services.attachment_paths import parse_attachment_paths

    total, failed = db.execute("""SELECT count(*), count(*) FILTER (
        WHERE lower(trim(coalesce(smtp_status,'')))='failed') FROM activity_records""").fetchone()
    rows = _rows(
        db,
        """SELECT a.company_id,a.contact_id,a.sent_at,a.smtp_status,a.recipient_email,
        a.sender_email,a.subject,a.template_id,a.signature_template_id,a.cc_emails,a.attachment_paths,
        c.standard_company_name company,p.contact_name contact,t.name template,s.name signature
        FROM activity_records a LEFT JOIN companies c ON c.company_id=a.company_id
        LEFT JOIN contacts p ON p.contact_id=a.contact_id
        LEFT JOIN email_templates t ON t.template_id=a.template_id
        LEFT JOIN email_templates s ON s.template_id=a.signature_template_id
        ORDER BY a.sent_at DESC LIMIT 1000""",
    )
    templates = {}
    for r in rows:
        if r.template is not None:
            templates[r.template_id] = dict(name=r.template)
        if r.signature is not None:
            templates[r.signature_template_id] = dict(name=r.signature)
    return dict(
        send_records=rows,
        send_record_count=total,
        failed_record_count=failed,
        company_by_id={
            r.company_id: dict(name=r.company) for r in rows if r.company is not None
        },
        contact_by_id={
            r.contact_id: dict(full_name=r.contact)
            for r in rows
            if r.contact is not None
        },
        template_by_id=templates,
        attachment_paths_text=lambda v: "\n".join(parse_attachment_paths(v)),
    )


def snapshot(path, args):
    config = get_settings()
    if config.database_url or config.bd_database_path:
        return None
    raw = args.get("page", "1")
    if path == "/crm" and (not raw.isdecimal() or len(raw) > 18):
        return None  # Use the full request validator for noncanonical inputs.
    data = None
    source = database()
    if source.is_file():
        with closing(
            sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=4)
        ) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            tables = tables_in(db)
            if "mirror_metadata" in tables or "unified_schema_version" in tables:
                return None
            if not tables <= MAIL_TABLES:
                data = _crm(db, args, int(raw)) if path == "/crm" else _history(db)
    if data is None:
        # A fresh mail-only profile has no BD schema yet. GET must not create one.
        if path == "/crm":
            library = _customer_library(args.get("library", "terminal"))
            data = dict(
                company_rows=[],
                company_total=0,
                library=library,
                library_label=CUSTOMER_LIBRARIES[library],
                page=1,
                page_count=1,
                no_go_count=0,
                no_go_query=args.get("no_go_query", ""),
                no_go_results=[],
            )
        else:
            data = dict(send_records=[], send_record_count=0, failed_record_count=0)
    return dict(
        settings=config,
        app_version=APP_VERSION,
        display_dt=_dt,
        message=args.get("message", ""),
        **data,
    )
