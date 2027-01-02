"""The idle dashboard is a read projection, never an authority for delivery."""

from app.config import get_settings
from app.mail_store import has_table, transaction
from app.time_utils import display_dt, local_day_bounds_utc, local_now
from app.version import APP_VERSION


def snapshot():
    with transaction() as db:
        db.execute("BEGIN")
        if (
            not has_table(db, "email_templates")
            or db.execute("SELECT 1 FROM draft_prep_items LIMIT 1").fetchone()
        ):
            return None
        if db.execute("""SELECT 1 FROM email_drafts WHERE status IN
                ('queued','sending','send_unknown','approved') LIMIT 1""").fetchone():
            return None
        senders = db.execute("""SELECT sender_account_id id,email,is_active,daily_limit
            FROM sender_accounts WHERE email<>'your.name@example.com' ORDER BY email""").fetchall()
        templates = db.execute("""SELECT template_id id,name FROM email_templates
            WHERE template_type<>'signature' AND is_active=1 ORDER BY created_at DESC""").fetchall()
        if not templates:
            return None
        rows = db.execute("""SELECT d.draft_id id,d.company_id,d.contact_id,d.subject,d.cc_emails,
                d.error_message,d.attachment_paths,c.standard_company_name company,
                p.contact_name full_name,p.primary_email email
            FROM email_drafts d LEFT JOIN companies c ON c.company_id=d.company_id
            LEFT JOIN contacts p ON p.contact_id=d.contact_id
            WHERE d.status='pending_review' ORDER BY d.updated_at DESC LIMIT 10""").fetchall()
        if any(row["attachment_paths"] for row in rows):
            return None
        bounds = tuple(
            x.replace(tzinfo=None).isoformat(" ", timespec="microseconds") for x in local_day_bounds_utc()
        )
        today = db.execute(
            """SELECT count(*) FROM activity_records a JOIN sender_accounts s USING(sender_account_id)
            WHERE s.email<>'your.name@example.com' AND lower(trim(coalesce(a.smtp_status,'')))<>'failed'
            AND a.sent_at>=? AND a.sent_at<?""",
            bounds,
        ).fetchone()[0]
        count = db.execute("SELECT count(*) FROM email_drafts WHERE status='pending_review'").fetchone()[0]
        return dict(
            settings=get_settings(),
            app_version=APP_VERSION,
            server_now=local_now(),
            display_dt=display_dt,
            stats=dict(approved=0, queued=0, sent_today=today, audit_exceptions=count),
            queue_state=dict(
                status="idle",
                label="未开始",
                queued_count=0,
                action_url="/send/start",
                button_label="开始发送",
            ),
            queue_sort="status",
            queue_dir="asc",
            queue_view="queued",
            crm_filters=dict(followup="never", library="all"),
            browse_crm=False,
            draftable_contacts=[],
            approved_drafts=[],
            queue_drafts=[],
            unresolved_deliveries=[],
            exception_drafts=rows,
            senders=senders,
            active_templates=templates,
            contact_by_id={x["contact_id"]: x for x in rows},
            company_by_id={x["company_id"]: {"name": x["company"]} for x in rows},
        )

def draft_response(body, db=None):
    from starlette.responses import JSONResponse, Response

    if body is None:
        return JSONResponse({"detail": "Draft not found"}, status_code=404, headers={"Cache-Control": "no-store"})
    if "wb-inline:" in body:
        from app.services.inline_images import expand
        try:
            body = expand(body, db)
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=409, headers={"Cache-Control": "no-store"})
    return Response(content=body, media_type="text/html", headers={
        "Content-Security-Policy": "sandbox; default-src 'none'; img-src data: http: https:; style-src 'unsafe-inline'",
        "Cache-Control": "no-store",
    })


def saved_preview(draft_id, requires_recovery):
    from contextlib import closing
    import sqlite3
    from app.mail_store import database

    path = database()
    if not path.is_file():
        return draft_response(None)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=4)) as db:
        db.execute("BEGIN")
        if requires_recovery(db):
            return None
        if not has_table(db, "email_drafts"):
            return draft_response(None)
        row = db.execute("SELECT body_html FROM email_drafts WHERE draft_id=?", (draft_id,)).fetchone()
        return draft_response(row[0] if row else None, db)
