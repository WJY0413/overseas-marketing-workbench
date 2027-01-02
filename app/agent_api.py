"""Local tools. No arbitrary SQL, file paths, raw HTML, approval or direct send tool."""

import base64
import hashlib
import hmac
import json
import secrets
import time
from html import escape

from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse, RedirectResponse

from app.agent_client import BY_NAME, validate
from app.config import get_settings
from app.mail_store import agent_read, has_table, transaction
from app.version import APP_VERSION

_SIGNING_KEY = secrets.token_bytes(32)


def delivery_status(status):
    label = {
        "send_unknown": "接受状态未知、待核实",
        "sending": "正在提交，请勿重发",
        "sent": "发送服务器已接受，最终投递未确认",
        "queued": "已入队，尚未发送",
    }.get(status, status)
    return {"status": status, "label": label}


def inspect_local(name, args):
    if name == "operation":
        with transaction() as db:
            if has_table(db, "agent_drafts"):
                row = db.execute(
                    """SELECT d.draft_id, d.status FROM agent_drafts a JOIN email_drafts d
                    ON d.tracking_id=a.tracking_id AND d.draft_id=a.draft_id WHERE a.queue_key=?""",
                    (args["key"],),
                ).fetchone()
                if row:
                    return dict(
                        draft_id=row["draft_id"], **delivery_status(row["status"])
                    )
            raise ValueError("Unknown operation")

    if name == "status":
        config = get_settings()
        with transaction() as db:
            senders = (
                [
                    dict(r)
                    for r in db.execute(
                        "SELECT sender_account_id AS id,email FROM sender_accounts"
                    )
                ]
                if has_table(db, "sender_accounts")
                else []
            )
        return dict(
            version=APP_VERSION,
            dry_run=config.dry_run_email,
            senders=senders,
            inboxes=list(config.workbench_inboxes),
            books=list(config.workbench_books),
        )
    if name in ("queue", "history"):
        with transaction() as db:
            if not has_table(db, "email_drafts"):
                return {}
            if name == "queue":
                return dict(
                    db.execute(
                        "SELECT status,count(*) FROM email_drafts GROUP BY status"
                    )
                )
            return dict(
                db.execute("""SELECT smtp_status,count(*) FROM activity_records
                WHERE source_system='bd_email_workbench' GROUP BY smtp_status""")
            )
    if name == "contacts":
        from app.services.address_book import SIZE, search

        return search(**args)[:SIZE]
    from app.services import inbox

    if name == "attachment":
        filename, data = inbox.read(**args)
        if len(data) > 1024 * 1024:
            raise ValueError("Use the inbox for files larger than 1 MiB")
        return dict(filename=filename, base64=base64.b64encode(data).decode("ascii"))
    return {
        "sync": inbox.sync,
        "search": inbox.search,
        "thread": inbox.thread,
        "mark": inbox.mark,
        "read": inbox.read,
    }[name](**args)


def setup():
    with transaction() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS agent_drafts(
            request_key TEXT PRIMARY KEY, digest TEXT NOT NULL, draft_id INTEGER NOT NULL,
            tracking_id TEXT NOT NULL UNIQUE, sender_id INTEGER NOT NULL, grant_digest TEXT,
            expires INTEGER, queue_key TEXT UNIQUE, scheduled TEXT)""")


def _bound(session, row):
    from app.models import Contact, EmailDraft, SenderAccount
    from app.services.delivery_guard import delivery_inputs

    draft = session.get(EmailDraft, row["draft_id"])
    sender = session.get(SenderAccount, row["sender_id"])
    if (
        not draft
        or draft.tracking_id != row["tracking_id"]
        or not sender
        or not sender.is_active
    ):
        raise ValueError("Draft or sender no longer available")
    contact = session.get(Contact, draft.contact_id)
    mode = "dry_run" if get_settings().dry_run_email else "live"
    data = delivery_inputs(draft, contact, mode, sender)
    digest = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
    return draft, sender, contact, digest


def _signature(digest, expires):
    return hmac.new(_SIGNING_KEY, f"{digest}/{expires}".encode(), "sha256").hexdigest()


def change(name, args):
    from sqlalchemy import text
    from sqlmodel import Session

    from app.db import engine
    from app.models import Contact, EmailDraft, EmailEvent, SenderAccount
    from app.services.queue import (
        QUEUE_PROCESSING_LOCK,
        _queue_draft_locked,
        record_approval,
    )

    setup()
    with QUEUE_PROCESSING_LOCK, Session(engine) as session:
        if name == "draft":
            digest = hashlib.sha256(
                json.dumps(args, sort_keys=True).encode()
            ).hexdigest()
            row = (
                session.execute(
                    text("SELECT * FROM agent_drafts WHERE request_key=:key"), args
                )
                .mappings()
                .first()
            )
            if row:
                if row["digest"] != digest:
                    raise ValueError("Request key already used with different input")
                return {"draft_id": row["draft_id"], "replayed": True}
            contact = session.get(Contact, args["contact_id"])
            sender = session.get(SenderAccount, args["sender_id"])
            if (
                not contact
                or contact.status != "active"
                or not sender
                or not sender.is_active
            ):
                raise ValueError("Choose an active CRM contact and sender")
            if (
                not args["body"].strip()
                or not args["subject"].strip()
                or any(c in args["subject"] for c in "\r\n")
            ):
                raise ValueError("Missing body or invalid subject")
            draft = EmailDraft(
                company_id=contact.company_id,
                contact_id=contact.id,
                subject=args["subject"],
                body_text=args["body"],
                body_html="<p>" + escape(args["body"]).replace("\n", "<br>") + "</p>",
                error_message="助手草稿，需人工核对收件人与内容。",
            )
            session.add(draft)
            session.flush()
            session.execute(
                text("""INSERT INTO agent_drafts(request_key,digest,draft_id,tracking_id,sender_id)
                VALUES (:key,:digest,:id,:tracking,:sender_id)"""),
                dict(
                    key=args["key"],
                    digest=digest,
                    id=draft.id,
                    tracking=draft.tracking_id,
                    sender_id=sender.id,
                ),
            )
            session.add(EmailEvent(draft_id=draft.id, event_type="agent_draft_created"))
            result = dict(draft_id=draft.id, review="/agent/review")
        else:
            row = (
                session.execute(
                    text("""SELECT a.*, d.status AS delivery_status FROM agent_drafts a JOIN email_drafts d
                ON d.tracking_id=a.tracking_id AND d.draft_id=a.draft_id WHERE a.draft_id=:draft_id"""),
                    args,
                )
                .mappings()
                .first()
            )
            if not row:
                raise ValueError("Unknown agent draft")
            if name == "queue_approved" and row["queue_key"] == args["key"]:
                return dict(
                    draft_id=row["draft_id"],
                    scheduled=row["scheduled"],
                    replayed=True,
                    **delivery_status(row["delivery_status"]),
                )
            draft, sender, contact, digest = _bound(session, row)
            if row["queue_key"]:
                raise ValueError(
                    "Already queued. Check activity before any further action."
                )
            if name == "approve":
                if (
                    draft.status not in {"pending_review", "approved"}
                    or args["expires"] < time.time()
                    or not hmac.compare_digest(
                        args["signature"], _signature(digest, args["expires"])
                    )
                ):
                    raise ValueError("Review has expired or changed")
                record_approval(session, draft)
                session.execute(
                    text("""UPDATE agent_drafts SET grant_digest=:digest, expires=:expires
                    WHERE tracking_id=:tracking"""),
                    dict(
                        digest=digest,
                        expires=args["expires"],
                        tracking=draft.tracking_id,
                    ),
                )
                session.add(
                    EmailEvent(
                        draft_id=draft.id,
                        event_type="human_approved_agent_queue",
                        metadata_json=json.dumps(
                            dict(
                                sender_id=sender.id,
                                expires=args["expires"],
                                digest=digest,
                            )
                        ),
                    )
                )
                result = dict(approved=draft.id)
            else:
                if (
                    draft.status != "approved"
                    or digest != row["grant_digest"]
                    or (row["expires"] or 0) < time.time()
                ):
                    raise ValueError(
                        "Human approval required for this exact message, mode and sender"
                    )
                if session.execute(
                    text("SELECT 1 FROM agent_drafts WHERE queue_key=:key"), args
                ).first():
                    raise ValueError("Queue key already used")
                from app.scheduler import scheduler

                if not scheduler.running:
                    raise ValueError("Dispatch unavailable")
                _queue_draft_locked(session, draft.id, sender.id, commit=False)
                when = draft.scheduled_at.isoformat()
                session.execute(
                    text("""UPDATE agent_drafts SET queue_key=:key,scheduled=:scheduled
                    WHERE tracking_id=:tracking"""),
                    dict(key=args["key"], scheduled=when, tracking=draft.tracking_id),
                )
                session.add(EmailEvent(draft_id=draft.id, event_type="agent_queued"))
                result = dict(
                    draft_id=draft.id, scheduled=when, **delivery_status("queued")
                )
        session.commit()
        return result


def pending():
    from sqlalchemy import text
    from sqlmodel import Session

    from app.db import engine
    from app.services.mailer import parse_attachment_paths

    setup()
    with Session(engine) as session:
        rows = (
            session.execute(
                text("""SELECT a.*, d.status AS delivery_status FROM agent_drafts a JOIN email_drafts d
            ON d.tracking_id=a.tracking_id AND d.draft_id=a.draft_id WHERE d.status IN ('pending_review','approved')
            AND a.queue_key IS NULL AND (a.expires IS NULL OR a.expires<CAST(strftime('%s','now') AS INTEGER) OR d.status='pending_review') ORDER BY d.draft_id DESC LIMIT 25""")
            )
            .mappings()
            .all()
        )
        result = []
        for row in rows:
            try:
                draft, sender, contact, digest = _bound(session, row)
            except ValueError:
                continue
            expires = int(time.time()) + 900
            result.append(
                dict(
                    draft=draft,
                    sender=sender.email,
                    recipient=contact.email,
                    files=parse_attachment_paths(draft.attachment_paths),
                    expires=expires,
                    signature=_signature(digest, expires),
                )
            )
        return result


def install(app, templates, core):
    async def endpoint(request):
        config = get_settings()
        key = config.workbench_agent_token
        if (
            len(key) < 32
            or not key.isascii()
            or not hmac.compare_digest(
                request.headers.get("authorization", "").encode(),
                ("Bearer " + key).encode(),
            )
        ):
            return JSONResponse({"error": "Integration disabled or unauthorized"}, 403)
        try:
            raw = bytearray()
            async for chunk in request.stream():
                if len(raw) + len(chunk) > 256000:
                    raise ValueError("Request too large")
                raw.extend(chunk)
            message = json.loads(raw)
            name, args = message["name"], message["arguments"]
            validate(name, args)
            if (
                not BY_NAME[name]["annotations"]["readOnlyHint"]
                and not config.workbench_agent_write
            ):
                raise ValueError("Writable integration disabled")
            op = name.removeprefix("workbench_")
            if op in ("draft", "queue_approved"):
                await core.activate()
                result = await run_in_threadpool(change, op, args)
            else:
                token = agent_read.set(BY_NAME[name]["annotations"]["readOnlyHint"])
                try:
                    result = await run_in_threadpool(inspect_local, op, args)
                finally:
                    agent_read.reset(token)
            return JSONResponse(result, headers={"Cache-Control": "no-store"})
        except (KeyError, TypeError, ValueError, RuntimeError):
            return JSONResponse(
                {
                    "error": "Request rejected. Check input, approval, mode and local status."
                },
                409,
            )

    async def review(request):
        settings = get_settings()
        if (
            not settings.workbench_agent_write
            or len(settings.workbench_agent_token) < 32
        ):
            return JSONResponse({"error": "Integration disabled"}, 403)
        await core.activate()
        if request.method == "POST":
            if request.headers.get("origin") != "http://" + request.headers.get(
                "host", ""
            ):
                return JSONResponse({"error": "Local confirmation required"}, 403)
            form = await request.form()
            try:
                await run_in_threadpool(
                    change,
                    "approve",
                    dict(
                        draft_id=int(form["draft_id"]),
                        expires=int(form["expires"]),
                        signature=form["signature"],
                    ),
                )
            except (ValueError, TypeError, KeyError):
                return JSONResponse({"error": "Review expired or changed"}, 409)
            return RedirectResponse("/agent/review", 303)
        return templates.TemplateResponse(
            request,
            "agent_review.html",
            dict(
                app_version=APP_VERSION,
                rows=await run_in_threadpool(pending),
                dry_run=settings.dry_run_email,
            ),
            headers={"Cache-Control": "no-store", "X-Frame-Options": "DENY"},
        )

    app.add_route("/api/agent", endpoint, methods=["POST"])
    app.add_route("/agent/review", review, methods=["GET", "POST"])
