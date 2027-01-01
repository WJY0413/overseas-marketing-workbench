"""Manual CRM entry. No contact creation, suppression mutation or queue operations."""

from uuid import uuid4


def _local_company_id() -> str:
    return f"WB{uuid4().hex[:16].upper()}"


def _local_domain() -> str:
    return f"wb-{uuid4().hex}.email-workbench-local.invalid"


def register(
    lookup,
    insert,
    library,
    company,
    country="",
    region="",
    website="",
    company_type="",
    priority="B",
    notes="",
):
    from urllib.parse import quote
    from starlette.responses import RedirectResponse
    from app.services.crm_rules import CUSTOMER_LIBRARIES, _customer_library

    target = _customer_library(library)
    name = company.strip()
    if not name:
        message = "公司名称不能为空。"
    elif existing := lookup(name):
        target = _customer_library(existing.customer_library)
        message = f"CRM 已有公司：{existing.name}；未改变其所属客户库。"
    else:
        insert(
            dict(
                name=name,
                customer_library=target,
                country=country.strip() or None,
                region=region.strip() or None,
                website=website.strip() or None,
                company_type=company_type.strip() or None,
                priority=priority.strip() or "B",
                notes=notes.strip() or None,
                source="CRM manual entry",
                status="new",
            )
        )
        message = f"已录入{CUSTOMER_LIBRARIES[target]}：{name}。"
    return RedirectResponse(
        f"/crm?library={target}&message={quote(message, safe=':/(),;')}",
        status_code=303,
    )


# Only the built-in local schema is eligible. Unknown columns, triggers, external
# databases and recovery states must use the existing migration-aware handler.
_COLUMNS = frozenset(
    """company_id domain standard_company_name website country rating
customer_library company_type company_intro source company_remark status is_blacklisted
blacklist_reason connected primary_business_region branch_location_count contact_count
source_record_count activity_record_count created_at updated_at raw_json last_contact_at
next_follow_up_at opportunity_stage crm_owner""".split()
)


def local_insert(form, requires_recovery):
    import os
    import sqlite3
    from contextlib import closing
    from types import SimpleNamespace
    from app.config import get_settings
    from app.mail_store import database, dispatch_lock
    from app.time_utils import utc_now

    config = get_settings()
    if (
        os.name != "posix"
        or config.database_url
        or config.bd_database_path
        or not config.dry_run_email
        or config.bounce_scan_enabled
        or config.bundled_nogo_seed_library_path.is_file()
        or not form.get("library")
        or not form.get("company")
        or not set(form)
        <= {
            "library",
            "company",
            "country",
            "region",
            "website",
            "company_type",
            "priority",
            "notes",
        }
        or len(form.multi_items()) != len(form)
    ):
        return None
    path = database()
    if path != config.data_dir.resolve() / "workbench.db" or not path.is_file():
        return None
    with (
        dispatch_lock(path),
        closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=4)) as db,
        db,
    ):
        db.execute("BEGIN IMMEDIATE")
        if (
            requires_recovery(db)
            or {r[1] for r in db.execute("PRAGMA table_xinfo(companies)")} != _COLUMNS
            or db.execute(
                "SELECT 1 FROM sqlite_master WHERE tbl_name='companies' AND type='trigger'"
            ).fetchone()
        ):
            return None

        def lookup(name):
            row = db.execute(
                "SELECT standard_company_name,customer_library FROM companies WHERE standard_company_name=? LIMIT 1",
                (name,),
            ).fetchone()
            if row:
                return SimpleNamespace(name=row[0], customer_library=row[1])

        def insert(values):
            now = utc_now().replace(tzinfo=None).isoformat(" ", timespec="microseconds")
            db.execute(
                """INSERT INTO companies (
                company_id,domain,standard_company_name,website,country,rating,customer_library,
                company_type,source,company_remark,status,primary_business_region,is_blacklisted,
                connected,branch_location_count,contact_count,source_record_count,activity_record_count,
                created_at,updated_at,raw_json) VALUES (:id,:domain,:name,:website,:country,:priority,
                :customer_library,:company_type,:source,:notes,:status,:region,0,0,0,0,0,0,:now,:now,'{}')""",
                dict(values, id=_local_company_id(), domain=_local_domain(), now=now),
            )

        # Never replay on an insert/commit error, even if the result is uncertain.
        return register(lookup, insert, **form)
