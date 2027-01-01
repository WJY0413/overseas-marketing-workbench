"""Mail-first ASGI application. Load BD workflows once, fail closed on unsafe startup."""

import asyncio
import os
import sqlite3
from contextlib import asynccontextmanager, closing
from pathlib import Path

from anyio import to_thread
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.staticfiles import StaticFiles
from starlette.templating import Jinja2Templates

from app import agent_api, features
from app.config import get_settings
from app.mail_store import database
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
        tables = {
            r[0]
            for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        if tables <= {
            "address_cards",
            "inbox_headers",
            "inbox_state",
            "sqlite_sequence",
        }:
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
        # Never defer recovery, stale approvals, scheduled work or a configured cadence.
        return bool(
            db.execute("""SELECT 1 WHERE
            NOT EXISTS(SELECT 1 FROM app_settings WHERE key='queue_approval_migration_v1' AND value='done')
            OR EXISTS(SELECT 1 FROM app_settings WHERE key='followup_dual_counter_v1')
            OR EXISTS(SELECT 1 FROM email_drafts WHERE status IN ('queued','sending','send_unknown','approved'))
            OR EXISTS(SELECT 1 FROM queue_handoff_runs WHERE status IN ('pending','running'))""").fetchone()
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

    async def __call__(self, scope, receive, send):
        if (
            self.app is None
            and not self.failed
            and scope["path"] == "/"
            and scope["method"] == "GET"
            and not scope.get("query_string")
        ):
            from starlette.requests import Request

            from app.dashboard import snapshot

            def render():
                try:
                    data = snapshot()
                except sqlite3.OperationalError:
                    return None
                if data is not None:
                    return templates.TemplateResponse(
                        Request(scope), "index.html", data
                    )

            response = await run_in_threadpool(render)
            if response is not None:
                return await response(scope, receive, send)
        application = await self.activate()
        await application(scope, receive, send)


core = Core()


@asynccontextmanager
async def lifespan(app):
    to_thread.current_default_thread_limiter().total_tokens = 8
    if needs_dispatch():
        await core.activate()
    account = get_settings().workbench_idle_account
    watcher = None
    if account:
        from app.services.idle import Watcher

        watcher = Watcher(account)
        watcher.start()
    try:
        yield
    finally:
        if watcher:
            await run_in_threadpool(watcher.close)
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
templates = Jinja2Templates(directory=ROOT / "templates")
features.install(app, templates)

agent_api.install(app, templates, core)
app.add_route("/favicon.ico", lambda request: PlainTextResponse("", status_code=204))
app.mount("/", core)
