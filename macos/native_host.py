"""Private child of the AppKit process. No global daemon, credentials or fixed port."""

import asyncio
from contextlib import contextmanager
import hmac
import json
import os
from pathlib import Path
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
                pairs.extend([(b"content-security-policy", POLICY.encode()),
                              (b"referrer-policy", b"same-origin"),
                              (b"x-content-type-options", b"nosniff"),
                              (b"x-dns-prefetch-control", b"off")])
                if first and message["status"] == 200:
                    pairs.append((b"set-cookie",
                                  f"wb_native={self.session}; Path=/; HttpOnly; SameSite=Strict".encode()))
                message = dict(message, headers=pairs)
            await send(message)

        clean = [(k, v) for k, v in scope["headers"] if k not in (b"x-workbench-launch", b"cookie")]
        await self.app(dict(scope, headers=clean, wb_native=True), receive, protect)


def run(profile):
    if not all(stat.S_ISFIFO(os.fstat(fd).st_mode) for fd in (0, 1)):
        raise RuntimeError("Requires private parent pipes")
    os.umask(0o077)
    data = profile_at(profile)
    os.chdir(profile)
    os.environ.clear()
    os.environ.update(HOME=str(profile), PATH="/usr/bin:/bin:/usr/sbin:/sbin",
                      WORKBENCH_DATA_DIR=str(data), DRY_RUN_EMAIL="true", DATABASE_URL="",
                      WORKBENCH_NATIVE_SETUP="1", WORKBENCH_AGENT_WRITE="false", BOUNCE_SCAN_ENABLED="false",
                      BD_DATABASE_SQLITE_PATH="", BD_DATABASE_JSON_PATH="", LINKEDIN_MASTER_SQLITE_PATH="")
    from desktop import single_instance

    with single_instance(data), sockets() as (ui, agent):
        port = ui.getsockname()[1]
        grant, key = secrets.token_hex(32), secrets.token_hex(32)
        os.environ.update(WORKBENCH_AGENT_TOKEN=key, PUBLIC_BASE_URL=f"http://{LOOP}:{port}")
        import uvicorn
        from app.entry import app
        from starlette.routing import Route
        from app.onboarding import page, show_on_launch
        from app.server import LocalServer
        from app.version import APP_VERSION

        # Register only inside the authenticated native child, before the catch-all mount.
        app.router.routes.insert(0, Route("/welcome", page, methods=["GET", "POST"]))
        app.state.welcome = show_on_launch()

        class Child(LocalServer):
            async def main_loop(self):
                loop = asyncio.get_running_loop()

                def parent_closed():
                    loop.remove_reader(0)
                    self.request_exit()

                loop.add_reader(0, parent_closed)
                try:
                    # Uvicorn has finished lifespan startup, recovery and socket registration.
                    ready = dict(port=port, grant=grant, version=APP_VERSION, welcome=app.state.welcome)
                    try:
                        print(json.dumps(ready), flush=True)
                    except BrokenPipeError:
                        self.should_exit = True
                        return
                    await super().main_loop()
                finally:
                    loop.remove_reader(0)

        server = Child(uvicorn.Config(
            Gate(app, port, grant, key), host=LOOP, port=port, ws="none", loop="asyncio",
            http="h11", access_log=False, date_header=False, proxy_headers=False,
            log_level="warning", lifespan="on",
        ))
        server.run(sockets=[ui, agent])
        if not server.started:
            raise RuntimeError("Startup failed")


if __name__ == "__main__":
    sys.path[:0] = [str(ROOT), str(ROOT.parent / "packages")]
    if len(sys.argv) != 3 or sys.argv[1] not in ("--serve", "--mcp"):
        raise SystemExit("Expected native role and absolute profile path")
    profile = Path(sys.argv[2])
    if sys.argv[1] == "--mcp":
        import runpy

        os.environ.clear()
        os.environ["WORKBENCH_NATIVE_PROFILE"] = str(profile)
        runpy.run_path(str(ROOT / "workbench_mcp.py"), run_name="__main__")
    else:
        run(profile)
