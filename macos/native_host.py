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


class Gate:
    """Only the one-use AppKit launch grant may create a UI session."""

    def __init__(self, app, port, grant, agent_key):
        self.app = app
        self.port = port
        self.host = f"{LOOP}:{port}"
        self.grant = grant
        self.session = secrets.token_hex(32)
        self.agent_key = agent_key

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
        await self.app(dict(scope, headers=clean, wb_native=True), receive, protect)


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
        lease.sendall(b"Workbench/620.3\n")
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
                      WORKBENCH_NATIVE_SETUP="1", WORKBENCH_AGENT_WRITE="false", BOUNCE_SCAN_ENABLED="false",
                      BD_DATABASE_SQLITE_PATH="", BD_DATABASE_JSON_PATH="", LINKEDIN_MASTER_SQLITE_PATH="")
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
        return json.dumps(dict(port=port, grant=grant, version=APP_VERSION, welcome=app.state.welcome))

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
                if (await asyncio.wait_for(reader.readline(), 2) != b"Workbench/620.3\n"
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


if __name__ == "__main__":
    sys.path[:0] = [str(ROOT), str(ROOT.parent / "packages")]
    if len(sys.argv) != 3 or sys.argv[1] not in ("--serve", "--mcp", "--agent-host"):
        raise SystemExit("Expected native role and absolute profile path")
    profile = Path(sys.argv[2])
    if sys.argv[1] == "--mcp":
        import runpy

        os.environ.clear()
        os.environ["WORKBENCH_NATIVE_PROFILE"] = str(profile)
        runpy.run_path(str(ROOT / "workbench_mcp.py"), run_name="__main__")
    else:
        run(profile, agent_only=sys.argv[1] == "--agent-host")
