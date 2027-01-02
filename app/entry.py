"""Mail-first ASGI application. Load BD workflows once, fail closed on unsafe startup."""

import asyncio
import os
import re
import sqlite3
from contextlib import asynccontextmanager, closing
from pathlib import Path

from anyio import to_thread
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.staticfiles import StaticFiles

from app import agent_api, features
from app.config import get_settings
from app.mail_store import MAIL_TABLES, database, tables_in
from app.views import ui
from app.version import APP_VERSION

ROOT = Path(__file__).resolve().parent


def needs_dispatch():
    config = get_settings()
    if (
        config.database_url
        or config.bd_database_path
        or config.bounce_scan_enabled
        or config.bundled_nogo_seed_library_path.is_file()
        or not config.dry_run_email
        or os.getenv("WORKBENCH_EAGER") == "1"
    ):
        return True
    path = database()
    if not path.exists():
        return False
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return _requires_recovery(db)


def _requires_recovery(db):
    tables = tables_in(db)
    if tables <= MAIL_TABLES:
        return False
    if "mirror_metadata" in tables or "unified_schema_version" in tables:
        return True
    if (
        not {
            "app_settings",
            "queue_handoff_runs",
            "email_drafts",
            "sender_accounts",
            "contacts",
        }
        <= tables
    ):
        return True
    from app.services.cadence_defaults import CADENCE_SETTING_KEY

    # Never defer recovery, stale approvals, scheduled work or a configured cadence.
    return bool(
        db.execute("""SELECT 1 WHERE
        NOT EXISTS(SELECT 1 FROM app_settings WHERE key='queue_approval_migration_v1' AND value='done')
        OR EXISTS(SELECT 1 FROM app_settings WHERE key=?)
        OR EXISTS(SELECT 1 FROM email_drafts WHERE status IN ('queued','sending','send_unknown','approved'))
        OR EXISTS(SELECT 1 FROM queue_handoff_runs WHERE status IN ('pending','running'))""", (CADENCE_SETTING_KEY,)).fetchone()
    )


class Core:
    def __init__(self):
        self.lock = asyncio.Lock()
        self.app = None
        self.failed = False

    def load(self):
        from app import main

        main.startup()
        return main.app

    async def activate(self):
        async with self.lock:
            if self.failed:
                raise RuntimeError(
                    "Business startup failed, inspect profile before restart"
                )
            if self.app is None:
                self.failed = True
                self.app = await run_in_threadpool(self.load)
                self.failed = False
            return self.app

    async def handle_form(self, path, form):
        async with self.lock:
            if self.app is not None or self.failed:
                return None
            if path == "/api/planner/run":
                from app.catalog import preview_plan

                return await run_in_threadpool(preview_plan, form, _requires_recovery)
            if path == "/crm/companies":
                from app.services.company_entry import local_insert

                return await run_in_threadpool(local_insert, form, _requires_recovery)
            from app.catalog import local_save

            return await run_in_threadpool(local_save, path, form, _requires_recovery)

    async def __call__(self, scope, receive, send):
        if (
            scope["type"] == "http"
            and scope["method"] == "POST"
            and (
                scope["path"] in ("/crm/companies", "/templates", "/api/planner/run")
                or re.fullmatch(r"/templates/[0-9]{1,18}/settings", scope["path"])
            )
            and self.app is None
            and not self.failed
        ):
            from starlette.requests import Request

            request = Request(scope, receive)
            length = request.headers.get("content-length", "")
            is_plan = scope["path"] == "/api/planner/run"
            content_type = request.headers.get("content-type", "").split(";")[0]
            if (
                (
                    content_type == "application/x-www-form-urlencoded"
                    or (is_plan and content_type == "multipart/form-data")
                )
                and length.isascii()
                and length.isdecimal()
                and len(length) <= 5
                and int(length) <= 65536
            ):
                body = await request.body()
                async with request.form() as form:
                    response = await self.handle_form(scope["path"], form)
                    if response is not None:
                        return await response(scope, receive, send)
                # No transaction was applied. Let the canonical form validator run.
                original = receive

                async def replay():
                    nonlocal body
                    if body is None:
                        return await original()
                    data, body = body, None
                    return {"type": "http.request", "body": data, "more_body": False}

                receive = replay

        if (
            self.app is None
            and not self.failed
            and scope["type"] == "http"
            and (
                scope["path"]
                in ("/", "/crm", "/send-records", "/templates", "/settings", "/planner",
                    "/senders", "/rules", "/compliance", "/queue/handoff/status")
                or re.fullmatch(r"/(?:templates|drafts)/[0-9]{1,18}/preview", scope["path"])
            )
            and scope["method"] == "GET"
            and (scope["path"] != "/" or not scope.get("query_string"))
        ):
            from starlette.requests import Request

            request = Request(scope)
            path = scope["path"]

            def render():
                try:
                    if path.startswith("/drafts/"):
                        from app.dashboard import saved_preview

                        return saved_preview(int(path.split("/")[2]), _requires_recovery)
                    if path == "/queue/handoff/status":
                        from app.handoff_view import snapshot

                        state = snapshot(_requires_recovery)
                        if state is not None:
                            return JSONResponse(state, headers={"Cache-Control": "no-store"})
                        return None
                    if path.startswith("/templates") or path in (
                        "/senders",
                        "/rules",
                        "/compliance",
                        "/settings",
                        "/planner",
                    ):
                        from app.catalog import read

                        return read(request, templates, _requires_recovery)
                    if path == "/":
                        from app.dashboard import snapshot

                        name, data = "index", snapshot()
                    else:
                        from app.crm_view import snapshot

                        name = "crm" if path == "/crm" else "send_records"
                        data = snapshot(path, request.query_params)
                    if data is not None:
                        return templates.TemplateResponse(
                            request,
                            name + ".html",
                            data,
                            headers={"Cache-Control": "no-store"},
                        )
                except sqlite3.OperationalError:
                    # Old or incomplete schema must use the migration-aware handler.
                    return None

            response = await run_in_threadpool(render)
            if (response is None and scope.get("wb_native")
                    and path in ("/", "/templates", "/settings", "/planner", "/senders", "/rules", "/compliance")):
                # A fresh profile needs persistent template IDs. Only the native build
                # has an empty catalog generated by this exact version of the ORM.
                from app.first_catalog import prepare

                async with self.lock:
                    if self.app is None and not self.failed:
                        await run_in_threadpool(prepare)
                        # Also re-read if another request initialized the profile.
                        response = await run_in_threadpool(render)
            if response is not None:
                return await response(scope, receive, send)
        application = await self.activate()
        await application(scope, receive, send)


core = Core()


async def start_interactive(app):
    """Recovery and background inbox access require an interactive owner."""
    if needs_dispatch():
        await core.activate()
    settings = get_settings()
    accounts = settings.background_accounts
    if accounts:
        from app.services import idle, inbox

        inbox.configure_background(accounts)
        app.state.watcher = idle.Group(accounts)
        app.state.watcher.start()


@asynccontextmanager
async def lifespan(app):
    to_thread.current_default_thread_limiter().total_tokens = 8
    app.state.watcher = None
    try:
        if not getattr(app.state, "agent_only", False):
            await start_interactive(app)
        yield
    finally:
        if app.state.watcher:
            await run_in_threadpool(app.state.watcher.close)
        if core.app:
            from app.main import shutdown

            await run_in_threadpool(shutdown)


app = Starlette(lifespan=lifespan)


@app.middleware("http")
async def guard(request, call_next):
    host = request.headers.get("host", "")
    if (
        host.split(":")[0] not in {"localhost", "127.0.0.1", "testserver"}
        or request.headers.get("origin", "http://" + host) != "http://" + host
        or request.headers.get("sec-fetch-site") == "cross-site"
    ):
        return PlainTextResponse("Local Workbench only", 403)
    response = await call_next(request)
    if request.url.path == "/agent/review":
        response.headers["Content-Security-Policy"] = (
            "frame-ancestors 'none'; form-action 'self'"
        )
    return response


async def status(request):
    return JSONResponse(
        {"status": "ok", "core": core.app is not None, "version": APP_VERSION}
    )


app.add_route("/health", status)
app.mount("/static", StaticFiles(directory=ROOT / "static"))
templates = ui()
features.install(app, templates)

agent_api.install(app, templates, core)
app.add_route("/favicon.ico", lambda request: PlainTextResponse("", status_code=204))
app.mount("/", core)
