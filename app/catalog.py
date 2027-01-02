"""Template, policy and settings views. No dispatch dependencies on ordinary reads."""

from contextlib import closing
from datetime import datetime, time
import sqlite3
from types import SimpleNamespace

from starlette.responses import JSONResponse

from app.config import get_settings
from app.mail_store import database
from app.seed import FIRST_NAME, FOLLOW_NAME
from app.services import signatures
from app.services.sender_windows import (
    _sender_day_bounds,
    format_sender_windows,
    sender_timezone,
)
from app.services.sending_limits import (
    DEFAULT_RECOMMENDED_DAILY_LIMIT,
    get_sending_limit_advice,
)
from app.time_utils import utc_now
from app.version import APP_VERSION

PLACEHOLDER_SENDER_EMAIL = "your.name@example.com"


def preview(row):
    return {
        "subject": row.subject,
        "cc": (row.cc_emails or "-") if row.cc_enabled else "未启用",
        "body": row.body_html,
    }


def usage_item(sender, counts):
    sent, unresolved = counts
    return dict(
        sender=sender,
        sent_today=sent,
        unresolved_today=unresolved,
        remaining=max(sender.daily_limit - sent - unresolved, 0),
        advice=get_sending_limit_advice(sender),
        send_timezone=sender_timezone(sender).key,
        send_windows=format_sender_windows(sender),
    )


def settings_context(source, usage, paused, desktop):
    from app.services.linkedin_library_config import library_info

    config = source.config
    html = ""
    if config.get("enabled", True):
        html = signatures.render_signature_html(
            config, signatures.signature_context(config), source=source
        )
    return dict(
        desktop_mode=desktop,
        sender_usage=usage,
        default_recommended_daily_limit=DEFAULT_RECOMMENDED_DAILY_LIMIT,
        queue_paused=paused,
        signature=dict(
            config,
            country_rules_text=signatures.country_rules_to_text(config),
            sender_rules_text=signatures.sender_rules_to_text(config),
        ),
        signature_preview_html=html,
        linkedin_library=library_info(get_settings()),
    )


def initialized(db):
    # Startup normally seeds these rows. Don't invent IDs or show a fictional empty list.
    return (
        all(
            db.execute(
                "SELECT 1 FROM email_templates WHERE name=? LIMIT 1", (name,)
            ).fetchone()
            for name in (FIRST_NAME, FOLLOW_NAME)
        )
        and db.execute("SELECT 1 FROM follow_up_rules LIMIT 1").fetchone() is not None
    )


def _signature(db):
    record = db.execute(
        """SELECT name, body_html, body_text FROM email_templates
        WHERE template_type=? AND is_active=1 ORDER BY updated_at DESC LIMIT 1""",
        (signatures.SIGNATURE_TEMPLATE_TYPE,),
    ).fetchone()
    return SimpleNamespace(**record) if record else None


def _settings(db):
    options = dict(
        db.execute(
            "SELECT key,value FROM app_settings WHERE key IN (?,?)",
            (signatures.SIGNATURE_SETTING_KEY, "queue_paused"),
        )
    )
    source = signatures.SignatureSource(
        signatures.parse_signature_config(
            options.get(signatures.SIGNATURE_SETTING_KEY)
        ),
        _signature(db),
    )
    return settings_context(
        source, _sender_usage(db), options.get("queue_paused", "false").lower() == "true", False
    )


def _sender_usage(db):
    usage = []
    # Recovery check in the same snapshot excludes every unresolved attempt.
    # Match the ORM's SQLite DateTime binding and sender-local day, including DST.
    for row in db.execute(
        """SELECT sender_account_id id,name,email,smtp_host,smtp_port,
          smtp_username,password_env,coalesce(smtp_password_encrypted,'')<>'' smtp_password_encrypted,
          daily_limit,window_start,window_end,send_timezone,send_windows_json,
          random_delay_min_seconds,random_delay_max_seconds,enable_open_tracking,is_active
          FROM sender_accounts WHERE email<>? ORDER BY email""",
        (PLACEHOLDER_SENDER_EMAIL,),
    ):
        sender = SimpleNamespace(**row)
        sender.window_start = time.fromisoformat(sender.window_start)
        sender.window_end = time.fromisoformat(sender.window_end)
        bounds = tuple(
            t.replace(tzinfo=None).isoformat(" ", timespec="microseconds")
            for t in _sender_day_bounds(sender, utc_now())
        )
        sent = db.execute(
            """SELECT count(activity_id) FROM activity_records
            WHERE sender_account_id=? AND sent_at>=? AND sent_at<?""",
            (sender.id, *bounds),
        ).fetchone()[0]
        usage.append(usage_item(sender, (sent, 0)))
    return usage


def _senders(db):
    return dict(sender_usage=_sender_usage(db),
                default_recommended_daily_limit=DEFAULT_RECOMMENDED_DAILY_LIMIT)


def _planner(db):
    from app.services.rotation import policy_values

    rows = []
    for row in db.execute("""SELECT t.template_id id,t.name,t.target_countries,t.target_types,t.product_tags,
        t.subject,t.body_html,t.body_text,p.policy_id,p.scope,p.match_keywords,p.priority,p.is_enabled
        FROM email_templates t LEFT JOIN template_rotation_policies p USING(template_id)
        WHERE t.template_type='first_touch' AND t.is_active=1 ORDER BY t.name"""):
        item = SimpleNamespace(**row)
        policy = policy_values(item, item if item.policy_id is not None else None)
        # Keep only the displayed fields, even for templates with large inline images.
        rows.append(
            dict(
                template={
                    k: row[k]
                    for k in (
                        "id",
                        "name",
                        "target_countries",
                        "target_types",
                        "product_tags",
                    )
                },
                policy=policy,
            )
        )
    return dict(template_rows=rows)


def _templates(db):
    items = []
    for row in db.execute(
        """SELECT template_id id,name,template_type,subject,body_html,body_text,
          cc_enabled,cc_emails,target_countries,target_types,product_tags,is_active,created_at
          FROM email_templates WHERE template_type<>? AND is_active=1 ORDER BY created_at DESC""",
        (signatures.SIGNATURE_TEMPLATE_TYPE,),
    ):
        item = dict(row)
        if item["created_at"]:
            item["created_at"] = datetime.fromisoformat(item["created_at"])
        items.append(item)
    return dict(
        templates=items,
        signature_template=_signature(db),
        default_signature_template_name=signatures.DEFAULT_SIGNATURE_TEMPLATE_NAME,
    )


def _compliance(db):
    from app.time_utils import display_dt

    suppressions = [
        SimpleNamespace(email=email, reason=reason,
                        created_at=datetime.fromisoformat(created) if created else None)
        for email, reason, created in db.execute(
            "SELECT email,reason,created_at FROM suppressions ORDER BY created_at DESC LIMIT 200"
        )
    ]
    return dict(suppressions=suppressions, display_dt=display_dt)


def _rules(db):
    # Any configured cadence must pass through normal startup and scheduling.
    # This view is only valid inside read()'s recovery-checked snapshot.
    from app.services.cadence_defaults import FollowUpCadence

    rules = db.execute(
        "SELECT name,delay_days,template_id,priorities FROM follow_up_rules ORDER BY delay_days"
    ).fetchall()
    templates = db.execute(
        """SELECT template_id id,name,template_type,is_active FROM email_templates
           WHERE template_type='follow_up' AND is_active=1 ORDER BY created_at DESC"""
    ).fetchall()
    return dict(rules=rules, cadence=FollowUpCadence(), templates=templates)


def read(request, views, requires_recovery):
    path = database()
    if not path.is_file():
        return None
    route = request.scope["path"]
    with closing(
        sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=4)
    ) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        if requires_recovery(db) or not initialized(db):
            return None
        if route.startswith("/templates/"):
            row = db.execute(
                """SELECT subject,cc_enabled,cc_emails,body_html FROM email_templates
                   WHERE template_id=? AND is_active=1 AND template_type<>?""",
                (int(route.split("/")[2]), signatures.SIGNATURE_TEMPLATE_TYPE),
            ).fetchone()
            return JSONResponse(
                preview(SimpleNamespace(**row))
                if row
                else {"detail": "模板不存在或已停用"},
                status_code=200 if row else 404,
                headers={"Cache-Control": "no-store"},
            )
        data = {"/compliance": _compliance, "/rules": _rules, "/templates": _templates, "/planner": _planner, "/settings": _settings, "/senders": _senders}[
            route
        ](db)
    data.update(
        settings=get_settings(),
        app_version=APP_VERSION,
        message=request.query_params.get("message", ""),
    )
    return views.TemplateResponse(
        request, route[1:] + ".html", data, headers={"Cache-Control": "no-store"}
    )


def local_save(route, form, requires_recovery):
    """Restrict this adapter to the editor's unambiguous, small URL-encoded forms."""
    import os
    from pathlib import Path
    from app.mail_store import dispatch_lock

    config = get_settings()
    if (
        os.name != "posix"
        or config.database_url
        or config.bd_database_path
        or not config.dry_run_email
        or config.bounce_scan_enabled
        or config.bundled_nogo_seed_library_path.is_file()
    ):
        return None
    allowed = {
        "name",
        "subject",
        "body_html",
        "body_text",
        "cc_emails",
        "cc_enabled",
        "template_type",
        "target_countries",
        "target_types",
        "product_tags",
    }
    edit = route != "/templates"
    if edit:
        allowed.update(("is_active", "source_created_at"))
        if not form.get("source_created_at"):
            return None
    if (
        len(form.multi_items()) != len(form)
        or not set(form) <= allowed
        or not all(form.get(k) for k in ("name", "subject", "body_html"))
        or any(k in form and form[k] != "true" for k in ("cc_enabled", "is_active"))
    ):
        return None
    fields = {k: v for k, v in form.items() if v}
    fields["cc_enabled"] = "cc_enabled" in form
    if edit:
        fields.update(
            template_id=int(route.split("/")[2]), is_active="is_active" in form
        )

    path = database()
    if path != config.data_dir.resolve() / "workbench.db" or not path.is_file():
        return None
    from app.db import engine
    from app.models import EmailTemplate, FollowUpRule, TemplateRotationPolicy
    from app.services.rotation import ensure_rotation_policies
    from app.services.template_editor import save_form
    from sqlmodel import Session

    if (
        engine.url.get_backend_name() != "sqlite"
        or Path(engine.url.database).resolve() != path
    ):
        return None
    with dispatch_lock(path), Session(engine) as session:
        # Same SQLModel engine and same writer as the full app. A return before
        # save_form rolls the session back. Never replay a write on error.
        connection = session.connection()
        connection.exec_driver_sql("BEGIN IMMEDIATE")
        db = connection.connection.driver_connection
        if requires_recovery(db):
            return None
        for model in (EmailTemplate, FollowUpRule, TemplateRotationPolicy):
            table = model.__tablename__
            if (
                set(c.name for c in model.__table__.columns)
                != {r[1] for r in db.execute(f"PRAGMA table_xinfo({table})")}
                or db.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='trigger' AND tbl_name=?",
                    (table,),
                ).fetchone()
            ):
                return None
        if not initialized(db):
            return None
        ensure_rotation_policies(
            session, editor_name=fields["name"], edit_id=fields.get("template_id")
        )
        return save_form(session, **fields)


def preview_plan(form, requires_recovery):
    """Run the existing read-only planner under one non-writing SQLite snapshot."""
    import os
    from pathlib import Path

    config = get_settings()
    if (
        config.database_url
        or config.bd_database_path
        or not config.dry_run_email
        or config.bounce_scan_enabled
        or config.bundled_nogo_seed_library_path.is_file()
        or os.getenv("WORKBENCH_EAGER") == "1"
    ):
        return None
    if (
        not set(form) <= {"customer_library", "limit"}
        or len(form.multi_items()) != len(form)
        or any(not isinstance(v, str) for v in form.values())
    ):
        return None
    limit = form.get("limit") or "5000"
    if not (limit.isascii() and limit.isdecimal() and len(limit) <= 9):
        return None
    path = database()
    if not path.is_file() or path != config.data_dir.resolve() / "workbench.db":
        return None

    from app.services.batch_planner import preview

    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            if requires_recovery(db) or not initialized(db):
                return None
            db.row_factory = sqlite3.Row
            return preview(db, form.get("customer_library", ""), int(limit), before_startup=True)
    except sqlite3.OperationalError as exc:
        # Only a pre-migration SQLite schema is eligible for the normal fallback.
        error = getattr(exc, "orig", exc)
        if str(error).startswith(("no such column:", "no such table:")):
            return None
        raise
