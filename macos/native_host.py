"""Private child of the AppKit process. No global daemon, credentials or fixed port."""

import asyncio
from contextlib import contextmanager
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import socket
import stat
import sys

ROOT = Path(__file__).resolve().parent
LOOP = "127.0.0.1"
SOCKET = "agent.sock"
MARKER = "Workbench Native 6.1.0\n"
POLICY = (
    "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; "
    "form-action 'self'; frame-ancestors 'none'; worker-src 'none'"
)


# Only an authenticated, successful saved-draft document may be embedded.
# Keep both sandbox layers. Untrusted email HTML cannot load remote resources,
# submit forms, run script, change its base URL or embed another document.
PREVIEW_POLICY = (
    "sandbox; default-src 'none'; img-src data:; style-src 'unsafe-inline'; "
    "form-action 'none'; base-uri 'none'; frame-ancestors 'self'"
)


def private(path, kind):
    info = path.lstat()
    if not kind(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("Private Workbench profile required")


def profile_at(path):
    if not path.is_absolute() or path.is_symlink():
        raise ValueError("Invalid native profile")
    marker = path / ".native-profile"
    try:
        path.mkdir(parents=True, mode=0o700)
    except FileExistsError:
        private(path, stat.S_ISDIR)
        private(marker, stat.S_ISREG)
        if marker.read_text() != MARKER:
            raise ValueError("Unknown profile")
    else:
        with marker.open("x") as f:
            f.write(MARKER)
    data = path / "data"
    data.mkdir(mode=0o700, exist_ok=True)
    private(data, stat.S_ISDIR)
    for name in (path / ".env", data / "native-setup.json", data / "desktop.lock", data / "workbench.db",
                 data / "workbench.db-wal", data / "workbench.db-shm", data / ".secret_key"):
        if name.is_symlink():
            raise ValueError("Profile link refused")
    return data


@contextmanager
def sockets():
    # The caller holds the profile lock. Relative bind avoids short Darwin sun_path limits.
    path = Path(SOCKET)
    with socket.socket() as ui, socket.socket(socket.AF_UNIX) as agent:
        ui.bind((LOOP, 0))
        if path.is_symlink() or path.exists():
            private(path, stat.S_ISSOCK)
            path.unlink()
        agent.bind(SOCKET)
        try:
            yield ui, agent
        finally:
            if path.is_socket() and not path.is_symlink():
                path.unlink()


def release_bundle():
    """The test identity and loose source checkouts never authorize transport."""
    import plistlib

    path = ROOT.parents[1] / "Info.plist"
    if not path.is_file():
        return False
    info = plistlib.loads(path.read_bytes())
    return (info.get("CFBundleIdentifier") == "local.workbench.mail.native"
            and info.get("CFBundleVersion") == "631.2")


def set_delivery_mode(live):
    """Called only by the interactive owner's private AppKit control request."""
    from app.config import get_settings
    from app.db import engine
    from app.scheduler import scheduler
    from app.services.app_settings import set_app_setting
    from app.services.queue import QUEUE_PROCESSING_LOCK
    from app.services.queue_state import reconcile_queue_state
    from sqlmodel import Session

    with QUEUE_PROCESSING_LOCK:
        if not scheduler.running and live:
            return False
        with Session(engine) as db:
            if reconcile_queue_state(db)["has_queue"]:
                # A mode change is never a resume instruction. An incompatible
                # approval remains unusable even after a later manual resume.
                set_app_setting(db, "queue_paused", "true")
        os.environ["DRY_RUN_EMAIL"] = "false" if live else "true"
        get_settings.cache_clear()
        try:
            if get_settings().dry_run_email == live:
                raise ValueError("Inconsistent native delivery mode")
        except Exception:
            os.environ["DRY_RUN_EMAIL"] = "true"
            get_settings.cache_clear()
            raise
        scheduler.changed.set()
        return True


class Gate:
    """Only the one-use AppKit launch grant may create a UI session."""

    def __init__(self, app, port, grant, agent_key):
        self.app = app
        self.port = port
        self.host = f"{LOOP}:{port}"
        self.grant = grant
        self.session = secrets.token_hex(32)
        self.agent_key = agent_key
        self.writers = 0
        self.switching = False
        # Never sent to the WebView. The private pipe gives this only to AppKit.
        self.control = secrets.token_hex(32) if release_bundle() else None

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        from starlette.requests import Request
        from starlette.responses import PlainTextResponse

        deny = PlainTextResponse("Private Workbench", 403)
        req = Request(scope)
        headers = req.headers
        path = scope["path"]
        # Uvicorn 0.34 with proxy headers disabled reports no IP tuple on AF_UNIX.
        # Only this process's two pre-bound sockets are passed to that server.
        if scope["server"] is None and scope["client"] is None:
            if (scope["method"] != "POST" or scope["raw_path"] != b"/api/agent"
                    or headers.getlist("host") != [LOOP] or "origin" in headers
                    or "authorization" in headers or "cookie" in headers):
                return await deny(scope, receive, send)
            auth = (b"authorization", b"Bearer " + self.agent_key.encode())
            return await self.app(dict(scope, headers=[*scope["headers"], auth]), receive, send)

        if (scope["server"] != (LOOP, self.port) or not scope["client"]
                or scope["client"][0] != LOOP or headers.getlist("host") != [self.host]
                or path.startswith("/api/agent") or "authorization" in headers
                or headers.get("sec-fetch-site") in {"cross-site", "same-site"}
                or (("origin" in headers or req.method not in ("GET", "HEAD"))
                    and headers.getlist("origin") != ["http://" + self.host])):
            return await deny(scope, receive, send)

        if path.startswith("/native/mode/"):
            if (not self.control or self.grant is not None or req.method != "POST"
                    or scope["raw_path"] not in (b"/native/mode/live", b"/native/mode/practice")
                    or scope.get("query_string") or "cookie" in headers
                    or len(headers.getlist("x-workbench-control")) != 1
                    or not hmac.compare_digest(headers["x-workbench-control"].encode(), self.control.encode())):
                return await deny(scope, receive, send)
            from app.entry import core
            from starlette.concurrency import run_in_threadpool

            # One ASGI loop owns the admission counter. Never change mode
            # underneath an already submitted form, feedback or approval.
            if self.writers or self.switching:
                return await PlainTextResponse("Busy", 409)(scope, receive, send)
            self.switching = True
            try:
                await core.activate()
                live = path == "/native/mode/live"
                changed = await run_in_threadpool(set_delivery_mode, live)
            finally:
                self.switching = False
            response = PlainTextResponse("live" if live else "practice", status_code=200 if changed else 409,
                                         headers={"Cache-Control": "no-store"})
            return await response(scope, receive, send)
        if "x-workbench-control" in headers:
            return await deny(scope, receive, send)

        first = (self.grant is not None and req.method == "GET" and path in ("/inbox", "/welcome")
                 and not scope["query_string"] and "cookie" not in headers
                 and hmac.compare_digest(headers.get("x-workbench-launch", "").encode(), self.grant.encode()))
        if first:
            self.grant = None
        elif (len(headers.getlist("cookie")) != 1
              or not hmac.compare_digest(req.cookies.get("wb_native", "").encode(), self.session.encode())):
            return await deny(scope, receive, send)

        async def protect(message):
            if message["type"] == "http.response.start":
                pairs = [(k, v) for k, v in message["headers"] if k.lower() != b"referrer-policy"]
                preview = (
                    req.method == "GET" and message["status"] == 200
                    and re.fullmatch(r"/drafts/[0-9]{1,18}/preview", path)
                    and any(k.lower() == b"content-type" and v.split(b";")[0] == b"text/html"
                            for k, v in pairs)
                )
                policy = PREVIEW_POLICY if preview else POLICY
                pairs.extend([(b"content-security-policy", policy.encode()),
                              (b"referrer-policy", b"no-referrer" if preview else b"same-origin"),
                              (b"x-content-type-options", b"nosniff"),
                              (b"x-dns-prefetch-control", b"off")])
                if first and message["status"] == 200:
                    pairs.append((b"set-cookie",
                                  f"wb_native={self.session}; Path=/; HttpOnly; SameSite=Strict".encode()))
                message = dict(message, headers=pairs)
            await send(message)

        clean = [(k, v) for k, v in scope["headers"] if k not in (b"x-workbench-launch", b"cookie")]
        from app.config import get_settings
        writing = req.method not in ("GET", "HEAD")
        if path.rstrip("/") == "/settings/send-mode" or (writing and self.switching):
            return await deny(scope, receive, send)
        if writing:
            self.writers += 1
        try:
            await self.app(dict(scope, headers=clean, wb_native=True, wb_live=not get_settings().dry_run_email,
                                wb_release=bool(self.control)), receive, protect)
        finally:
            if writing:
                self.writers -= 1


UI_SOCKET = "ui.sock"
IDLE_SECONDS = 6


def attach():
    """Proxy a private AppKit parent pipe to the existing headless owner."""
    import selectors
    import time

    with socket.socket(socket.AF_UNIX) as lease:
        for _ in range(40):
            try:
                private(Path(UI_SOCKET), stat.S_ISSOCK)
                lease.connect(UI_SOCKET)
                break
            except (FileNotFoundError, ConnectionRefusedError):
                time.sleep(.025)
        else:
            raise RuntimeError("No available headless owner")
        lease.sendall(b"Workbench/631.2\n")
        lease.settimeout(12)
        with lease.makefile("rb") as stream:
            line = stream.readline(513)
            if not line.endswith(b"\n") or len(line) > 512:
                raise RuntimeError("Native UI already attached")
            sys.stdout.buffer.write(line)
            sys.stdout.buffer.flush()
            lease.settimeout(None)
            with selectors.DefaultSelector() as sel:
                sel.register(0, selectors.EVENT_READ)
                sel.register(lease, selectors.EVENT_READ)
                if any(key.fd == 0 for key, _ in sel.select()):
                    lease.shutdown(socket.SHUT_WR)
                    lease.settimeout(20)
                    stream.read(1)  # wait for lock and endpoint cleanup
                else:
                    raise RuntimeError("Disconnected from native owner")


@contextmanager
def lease_socket(enabled):
    if not enabled:
        yield None
        return
    path = Path(UI_SOCKET)
    if path.is_symlink() or path.exists():
        private(path, stat.S_ISSOCK)
        path.unlink()
    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(UI_SOCKET)
        listener.listen(2)
        try:
            yield listener
        finally:
            if path.is_socket() and not path.is_symlink():
                path.unlink()


def run(profile, agent_only=False):
    if not agent_only and not all(stat.S_ISFIFO(os.fstat(fd).st_mode) for fd in (0, 1)):
        raise RuntimeError("Requires private parent pipes")
    os.umask(0o077)
    data = profile_at(profile)
    os.chdir(profile)
    os.environ.clear()
    os.environ.update(HOME=str(profile), PATH="/usr/bin:/bin:/usr/sbin:/sbin",
                      WORKBENCH_DATA_DIR=str(data), DRY_RUN_EMAIL="true", DATABASE_URL="",
                      WORKBENCH_NATIVE_SETUP="1", WORKBENCH_AGENT_WRITE="false")
    # A relocatable OpenSSL build may have no system CA file. Use the
    # verified CA bundle already packaged with this application for mail TLS.
    ca = ROOT.parent / "packages/certifi/cacert.pem"
    if ca.is_file():
        os.environ["SSL_CERT_FILE"] = str(ca)
    if not release_bundle():
        os.environ.update(BOUNCE_SCAN_ENABLED="false", BD_DATABASE_SQLITE_PATH="",
                          BD_DATABASE_JSON_PATH="", LINKEDIN_MASTER_SQLITE_PATH="")
    else:
        # Only the operator's private, explicitly selected profile can opt into
        # legacy integrations. Never inherit credentials or mode from the shell.
        from dotenv import dotenv_values
        config = dotenv_values(profile / ".env", interpolate=False)
        for name in ("WORKBENCH_NOGO_FEEDBACK_TO", "LARK_CLI_HOME"):
            if config.get(name):
                os.environ[name] = config[name]
    from desktop import single_instance, DuplicateInstance

    try:
        with single_instance(data), lease_socket(agent_only) as listener, sockets() as (ui, agent):
            serve(ui, agent, listener)
    except DuplicateInstance:
        if agent_only:
            raise SystemExit(75)
        attach()


def serve(ui, agent, listener):
    port = ui.getsockname()[1]
    grant, key = secrets.token_hex(32), secrets.token_hex(32)
    os.environ.update(WORKBENCH_AGENT_TOKEN=key, PUBLIC_BASE_URL=f"http://{LOOP}:{port}")
    import uvicorn
    from app.entry import app, start_interactive
    from starlette.routing import Route
    from app.onboarding import page, show_on_launch
    from app.server import LocalServer
    from app.version import APP_VERSION

    app.router.routes.insert(0, Route("/welcome", page, methods=["GET", "POST"]))
    app.state.agent_only = listener is not None
    if not app.state.agent_only:
        app.state.welcome = show_on_launch()

    def greeting():
        hello = dict(port=port, grant=grant, version=APP_VERSION, welcome=app.state.welcome)
        if gate.control:
            hello["control"] = gate.control
        return json.dumps(hello)

    class Child(LocalServer):
        timer = None
        attached = False
        active = 0

        def idle(self):
            if self.timer:
                self.timer.cancel()
            if listener and not self.attached and not self.active:
                self.timer = asyncio.get_running_loop().call_later(IDLE_SECONDS, self.request_exit)

        async def handle(self, reader, writer):
            accepted = False
            try:
                if (await asyncio.wait_for(reader.readline(), 2) != b"Workbench/631.2\n"
                        or self.attached or self.should_exit):
                    return
                self.attached = accepted = True
                self.idle()
                app.state.welcome = show_on_launch()
                await start_interactive(app)
                # No TCP listener exists before AppKit acquires the private lease.
                loop = asyncio.get_running_loop()
                def protocol():
                    return self.config.http_protocol_class(
                        config=self.config, server_state=self.server_state,
                        app_state=self.lifespan.state, _loop=loop,
                    )
                self.servers.append(await loop.create_server(protocol, sock=ui.dup()))
                writer.write((greeting() + "\n").encode())
                await writer.drain()
                await reader.read(1)
            finally:
                if accepted:
                    self.request_exit()
                    # Retain the proxy connection until this private process exits.
                    self.lease_socket = writer.get_extra_info("socket").dup()
                writer.close()

        async def main_loop(self):
            loop = asyncio.get_running_loop()
            if listener:
                async with await asyncio.start_unix_server(self.handle, sock=listener.dup(), limit=128):
                    self.idle()
                    await super().main_loop()
                return

            def parent_closed():
                loop.remove_reader(0)
                self.request_exit()

            loop.add_reader(0, parent_closed)
            try:
                print(greeting(), flush=True)
                await super().main_loop()
            except BrokenPipeError:
                self.should_exit = True
            finally:
                loop.remove_reader(0)

    gate = Gate(app, port, grant, key)

    async def counted(scope, receive, send):
        if not listener or scope["type"] != "http":
            return await gate(scope, receive, send)
        server.active += 1
        server.idle()
        try:
            await gate(scope, receive, send)
        finally:
            server.active -= 1
            server.idle()

    server = Child(uvicorn.Config(
        counted, host=LOOP, port=port, ws="none", loop="asyncio",
        http="h11", access_log=False, date_header=False, proxy_headers=False,
        log_level="warning", lifespan="on",
    ))
    server.run(sockets=[agent] if listener else [ui, agent])
    if not server.started:
        raise RuntimeError("Startup failed")



def _discard_partial(path):
    # No recursive removal of unrecognized contents, even with a valid tag.
    private(path, stat.S_ISDIR)
    entries = {".native-profile", "data"}
    names = {"native-setup.json", "workbench.db", "workbench.db-wal",
             "workbench.db-shm", "workbench.db-journal"}
    if any(p.name not in entries for p in path.iterdir()):
        raise ValueError("Unexpected import file")
    data = path/"data"
    if data.is_symlink() or data.exists():
        private(data, stat.S_ISDIR)
        files = list(data.iterdir())
        for p in files:
            if p.name not in names:
                raise ValueError("Unexpected staged data")
            private(p, stat.S_ISREG)
        for p in files:
            p.unlink()
        data.rmdir()
    (path/".native-profile").unlink(missing_ok=True)
    path.rmdir()


def _publish_profile(staging, profile):
    # Atomic and exclusive even if another launcher creates the destination
    # between the existence check and the end of the SQLite backup.
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    source, dest = os.fsencode(staging), os.fsencode(profile)
    if sys.platform == "darwin":
        result = libc.renamex_np(source, dest, 4)  # RENAME_EXCL
    elif sys.platform.startswith("linux"):
        result = libc.renameat2(-100, source, -100, dest, 1)  # AT_FDCWD, RENAME_NOREPLACE
    else:
        raise OSError("No exclusive directory rename")
    if result:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def import_preview(profile):
    """Explicit first launch only. No old authorizations, dispatch or overwrite."""
    import fcntl
    import sqlite3
    from contextlib import closing
    from app.services.cadence_defaults import CADENCE_SETTING_KEY

    if not release_bundle() or profile.name != "Workbench-6.3" or not profile.is_absolute():
        raise ValueError("Expected the standard new profile")
    old = profile.parent / "Workbench-6.1.0-Native-RC"
    data = old / "data"
    marker = old / ".native-profile"
    lock = data / "desktop.lock"
    source = data / "workbench.db"
    for path in (old, data):
        private(path, stat.S_ISDIR)
    for path in (marker, lock, source):
        private(path, stat.S_ISREG)
    if marker.read_text() != MARKER:
        raise ValueError("Unknown profile")
    os.umask(0o077)
    with lock.open("rb") as lease:
        fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for ext in ("-wal", "-shm", "-journal"):
            side = Path(str(source)+ext)
            if side.is_symlink() or side.exists():
                private(side, stat.S_ISREG)
                if ext == "-journal" and side.stat().st_size:
                    raise ValueError("Close and recover preview first")
        if profile.exists() or profile.is_symlink():
            raise FileExistsError(profile)
        # A stopped preview can have committed pages only in the WAL.
        # SQLite must read these under its normal locks. Immutable ignores WAL.
        wal = Path(str(source)+"-wal")
        query = "?mode=ro" if wal.exists() and wal.stat().st_size else "?mode=ro&immutable=1"
        # Never expose a partial profile to the launcher. Only reclaim a private,
        # explicitly tagged scratch tree while holding the old desktop's lock.
        scratch = profile.with_name(".Workbench-6.3.importing")
        tag = scratch / ".workbench-import"
        marker = b"Workbench preview import v1\n"
        if scratch.is_symlink() or scratch.exists():
            private(scratch, stat.S_ISDIR)
            private(tag, stat.S_ISREG)
            if tag.read_bytes() != marker or set(scratch.iterdir()) - {tag, scratch/"payload"}:
                raise ValueError("Unrecognized import directory")
            if (scratch/"payload").is_symlink():
                raise ValueError("Linked import directory")
            if (scratch/"payload").exists():
                _discard_partial(scratch/"payload")
        else:
            scratch.mkdir(mode=0o700)
            with tag.open("xb") as f:
                f.write(marker)
        staging = scratch / "payload"
        try:
            staging.mkdir(mode=0o700)
            target = staging / "data"
            target.mkdir(mode=0o700)
            with closing(sqlite3.connect(source.as_uri()+query,uri=True)) as src, \
                 closing(sqlite3.connect(target/"workbench.db")) as db:
                src.backup(db)
                db.execute("PRAGMA trusted_schema=OFF")
                if db.execute("SELECT 1 FROM sqlite_master WHERE type='trigger' LIMIT 1").fetchone():
                    raise ValueError("Custom source schema")
                if (db.execute("SELECT 1 FROM email_drafts WHERE status IN "
                               "('queued','sending','send_unknown') LIMIT 1").fetchone()
                        or db.execute("SELECT 1 FROM queue_handoff_runs WHERE status IN "
                                      "('pending','running') LIMIT 1").fetchone()):
                    raise ValueError("Resolve pending or uncertain deliveries first")
                db.execute("PRAGMA secure_delete=ON")
                with db:
                    db.execute("UPDATE sender_accounts SET smtp_password_encrypted=NULL,"
                               "password_env=NULL,is_active=0")
                    db.execute("UPDATE email_drafts SET status='pending_review',approved_at=NULL,"
                               "scheduled_at=NULL WHERE status='approved'")
                    db.execute("INSERT OR REPLACE INTO app_settings(key,value,updated_at) "
                               "VALUES('queue_paused','true',CURRENT_TIMESTAMP)")
                    db.execute("UPDATE app_settings SET value=json_set(value,'$.enabled',json('false')) "
                               "WHERE key=? AND json_valid(value)", (CADENCE_SETTING_KEY,))
                db.execute("VACUUM")
                if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                    raise ValueError("Damaged database")
            (target/"native-setup.json").write_text(json.dumps(
                dict(version=1, step="home", accounts={}, imported_preview=True)))
            (staging/".native-profile").write_text(MARKER)
            _publish_profile(staging, profile)
        finally:
            # After successful publication, cleanup cannot invalidate success.
            try:
                if staging.exists():
                    _discard_partial(staging)
                tag.unlink()
                scratch.rmdir()
            except OSError:
                pass


def backup_profile(profile):
    """Explicit, offline pre-upgrade backup. No implicit restore or external libraries."""
    from desktop import single_instance
    import shutil
    import sqlite3
    from contextlib import closing
    from tempfile import mkdtemp

    os.umask(0o077)
    private(profile, stat.S_ISDIR)
    private(profile / "data", stat.S_ISDIR)
    data = profile_at(profile)
    with single_instance(data):
        dest = Path(mkdtemp(prefix=profile.name + "-backup-", dir=profile.parent))
        try:
            for base, dirs, files in os.walk(profile, onerror=fail_walk):
                folder = Path(base)
                out = dest / folder.relative_to(profile)
                out.mkdir(exist_ok=True)
                for name in dirs:
                    if (folder / name).is_symlink():
                        raise ValueError("Refusing linked directory")
                for name in files:
                    path = folder / name
                    if path in (profile / SOCKET, profile / UI_SOCKET, data / "desktop.lock"):
                        continue
                    if not stat.S_ISREG(path.lstat().st_mode):
                        raise ValueError("Refusing special file")
                    if name.endswith(("-wal", "-shm", "-journal")):
                        if (folder / name.rsplit("-", 1)[0]).suffix in (".db", ".sqlite", ".sqlite3"):
                            continue
                    if path.suffix in (".db", ".sqlite", ".sqlite3"):
                        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as src, \
                             closing(sqlite3.connect(out / name)) as target:
                            src.backup(target)
                            if target.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                                raise ValueError("Invalid SQLite backup")
                    else:
                        shutil.copyfile(path, out / name)
            return dest
        except BaseException:
            shutil.rmtree(dest)
            raise


def fail_walk(error):
    raise error


if __name__ == "__main__":
    sys.path[:0] = [str(ROOT), str(ROOT.parent / "packages")]
    if len(sys.argv) != 3 or sys.argv[1] not in ("--serve", "--mcp", "--agent-host", "--backup", "--import-preview"):
        raise SystemExit("Expected native role and absolute profile path")
    profile = Path(sys.argv[2])
    if sys.argv[1] == "--import-preview":
        import_preview(profile)
    elif sys.argv[1] == "--backup":
        print(backup_profile(profile))
    elif sys.argv[1] == "--mcp":
        import runpy

        os.environ.clear()
        os.environ["WORKBENCH_NATIVE_PROFILE"] = str(profile)
        runpy.run_path(str(ROOT / "workbench_mcp.py"), run_name="__main__")
    else:
        run(profile, agent_only=sys.argv[1] == "--agent-host")
