"""Run with Python driver + Playwright, the app Python as argv[1], Chromium as argv[2]."""

import importlib.util
import json
import os
import re
import socket
import socketserver
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread, Event

import psutil
from measure import get, measure, diff

ROOT = Path(__file__).resolve().parents[1]
commands = []


class FakeServer(socketserver.StreamRequestHandler):
    total = 50
    epoch = 90
    drop = False
    sessions = 0
    push = Event()
    listening = Event()

    def header(self, i):
        return f"From: Fixture <info@example.test>\r\nSubject: Fixture {i} epoch {self.epoch}\r\n"

    def wanted(self, op):
        requested = op.split()[2].decode()
        want = set()
        for x in requested.split(","):
            a, _, b = x.partition(":")
            want.update(range(int(a), int(b or a) + 1))
        return sorted(u for u in want if u <= self.total)

    def handle(self):
        type(self).sessions += 1
        self.request.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

        def write(line):
            self.wfile.write(line + b"\r\n")

        write(b"* OK fixture")
        while line := self.rfile.readline():
            tag, cmd = line.rstrip().split(b" ", 1)
            op = cmd.upper()
            if op.startswith(b"LOGIN"):
                pass
            elif op == b"CAPABILITY":
                write(b"* CAPABILITY IMAP4rev1 IDLE")
            elif op == b"IDLE":
                import select

                write(b"+ idling")
                self.listening.set()
                while not select.select([self.request], [], [], 0.01)[0]:
                    if self.push.is_set():
                        self.push.clear()
                        write(b"* %d EXISTS" % self.total)
                if not self.rfile.readline():
                    return
                self.listening.clear()
            elif op.startswith(b"EXAMINE"):
                write(b"* %d EXISTS" % self.total)
                write(b"* OK [UIDVALIDITY %d] epoch" % self.epoch)
            elif op.startswith(b"FETCH "):
                for i in self.wanted(b"UID " + op):
                    write(b"* %d FETCH (UID %d)" % (i, i))
            elif op.startswith(b"UID SEARCH"):
                start = int(re.search(rb"(\d+):\*", op).group(1))
                write(
                    b"* SEARCH "
                    + b" ".join(
                        str(i).encode()
                        for i in range(min(start, self.total), self.total + 1)
                    )
                )
            elif op.startswith(b"UID FETCH"):
                if b"HEADER.FIELDS" in op:
                    commands.append("headers")
                    fields = op.split(b"PEEK[")[1].split(b"]")[0]
                    for i in self.wanted(op):
                        data = (
                            self.header(i)
                            + f"Message-ID: <{i}@example.test>\r\nReferences: <root@example.test>\r\n\r\n"
                        ).encode()
                        write(
                            b"* %d FETCH (UID %d FLAGS () BODY[" % (i, i)
                            + fields
                            + b"]<0> {%d}" % len(data)
                        )
                        write(data + b")")
                        if self.drop:
                            return
                elif b"BODYSTRUCTURE" in op:
                    commands.append("structure")
                    write(
                        b'* 50 FETCH (UID 50 BODYSTRUCTURE (("TEXT" "PLAIN" NIL NIL NIL "7BIT" 11 1)("APPLICATION" "PDF" NIL NIL NIL "BASE64" 8 NIL ("ATTACHMENT" ("FILENAME" "demo.pdf"))) "MIXED"))'
                    )
                elif b"PEEK[1]" in op or b"PEEK[2]" in op:
                    part = 1 if b"PEEK[1]" in op else 2
                    commands.append("body" if part == 1 else "file")
                    data = b"Hello world" if part == 1 else b"SGVsbG8="
                    write(b"* 50 FETCH (UID 50 BODY[%d]<0> {%d}" % (part, len(data)))
                    write(data + b")")
                elif b"FLAGS" in op:
                    commands.append("flags")
                    for i in self.wanted(op):
                        write(b"* %d FETCH (UID %d FLAGS ())" % (i, i))
                else:
                    raise AssertionError(op[:30])
            elif op == b"LOGOUT":
                write(b"* BYE closing")
                write(tag + b" OK bye")
                return
            else:
                raise AssertionError(op[:30])
            write(tag + b" OK complete")


APP = """
import sys
from contextlib import contextmanager
def audit(event,args):
    if event=='socket.connect' and args[1]!=('127.0.0.1',int(sys.argv[2])):
        raise PermissionError("No other sockets")
sys.addaudithook(audit)
from app.server import serve
from app.services import inbox
@contextmanager
def connect(account):
    from imapclient import IMAPClient
    with IMAPClient('127.0.0.1',port=int(sys.argv[2]),ssl=False,timeout=4) as client:
        client.login('fixture','fixture')
        yield client,client.select_folder('INBOX',readonly=True)
inbox.connect=connect
serve(int(sys.argv[1]))
"""


def timed(fn, n=10):
    samples = []
    for _ in range(n):
        start = time.monotonic()
        fn()
        samples.append(round((time.monotonic() - start) * 1000, 3))
    return samples


def run():
    from playwright.sync_api import sync_playwright
    with (
        TemporaryDirectory() as work,
        socketserver.ThreadingTCPServer(("127.0.0.1", 0), FakeServer) as server,
    ):
        Thread(target=server.serve_forever, daemon=True).start()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        env = dict(
            PATH=os.environ["PATH"],
            PYTHONPATH=str(ROOT),
            HOME=work,
            WORKBENCH_DATA_DIR=work,
            WORKBENCH_INBOXES=json.dumps(
                {"sample": {"username": "a", "host": "invalid"}}
            ),
            WORKBENCH_AGENT_TOKEN="fixture-" * 5,
            WORKBENCH_AGENT_WRITE="true",
            WORKBENCH_PORT=str(port),
            DRY_RUN_EMAIL="true",
        )
        proc = subprocess.Popen(
            [sys.argv[1], "-c", APP, str(port), str(server.server_address[1])],
            cwd=work,
            env=env,
        )
        try:
            for _ in range(1000):
                try:
                    get(port, "/health")
                    break
                except OSError:
                    time.sleep(0.01)
            stats = {}
            process = psutil.Process(proc.pid)
            base = f"http://127.0.0.1:{port}"
            with sync_playwright() as pw:
                engine = os.environ.get("WB_BROWSER", "chromium")
                browser = getattr(pw, engine).launch(
                    **({"executable_path": sys.argv[2]} if engine == "chromium" else {})
                )
                stats["browser"] = [engine, browser.version]
                page = browser.new_page()
                page.set_default_timeout(8000)
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.goto(base + "/inbox")
                assert not commands
                before = measure(process)
                start = time.monotonic()
                page.get_by_role("button", name="刷新 · sample").click()
                assert "Fixture 50" in page.content(), page.locator(
                    "body"
                ).inner_text()[:500]
                stats["click_sync50_ms"] = (time.monotonic() - start) * 1000
                stats["sync_delta"] = diff(before, measure(process))
                assert commands == ["headers"]
                page.keyboard.press("/")
                assert page.locator("[name=q]").evaluate(
                    "el => document.activeElement === el"
                )
                page.locator(".mail-row").first.focus()
                page.keyboard.press("ArrowDown")
                assert (
                    page.locator(".mail-row")
                    .nth(1)
                    .evaluate("el=>document.activeElement===el")
                )
                assert page.get_by_role("img", name="未读").count() == 50
                stats["layout"] = []
                for width in [320, 375, 768, 1280]:
                    page.set_viewport_size(dict(width=width, height=780))
                    page.emulate_media(
                        color_scheme="dark" if width in (375, 1280) else "light"
                    )
                    assert page.evaluate(
                        "document.documentElement.scrollWidth<=innerWidth"
                    ), width
                    assert page.locator(".detail").is_visible() == (width > 700)
                    stats["layout"].append(width)
                page.set_viewport_size(dict(width=375, height=780))
                page.locator(".mail-row").first.click()
                assert page.locator("pre").inner_text() == "Hello world"
                assert "file" not in commands
                assert not page.locator(".mail-list").is_visible()
                assert page.locator(".back").is_visible()
                page.set_viewport_size(dict(width=1280, height=780))
                with page.expect_download() as download:
                    page.get_by_text("下载 demo.pdf", exact=False).click()
                assert Path(download.value.path()).read_bytes() == b"Hello"
                page.get_by_role("button", name="标为已读").click()
                assert page.locator(".mail-row i").count() == 49
                page.locator('a[href="/address-book"]').click()
                page.locator("summary").click()
                page.locator("[name=name]").fill("Synthetic")
                page.locator("[name=email]").fill("card@example.test")
                page.get_by_role("button", name="保存联系人").click()
                assert page.locator("td").first.inner_text() == "Synthetic"
                assert not errors, errors
                stats["mail_view"] = measure(process)
                browser.close()
            start = time.monotonic()
            mcp = subprocess.Popen(
                [sys.argv[1], "-I", "-B", str(ROOT / "workbench_mcp.py")],
                cwd=work,
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                text=True,
            )
            try:

                def request(method="tools/call", name="workbench_search", args=None):
                    mcp.stdin.write(
                        json.dumps(
                            dict(
                                id=1,
                                method=method,
                                params=dict(
                                    name=name, arguments=args or {"account": "sample"}
                                ),
                            )
                        )
                        + "\n"
                    )
                    mcp.stdin.flush()
                    response = json.loads(mcp.stdout.readline())["result"]
                    assert not response.get("isError"), response
                    return response

                request("initialize")
                stats["mcp_init_ms"] = (time.monotonic() - start) * 1000
                stats["mcp_search_ms"] = timed(request)
                stats["mcp_sync_no_change_ms"] = timed(
                    lambda: request(name="workbench_sync")
                )
                stats["mcp"] = measure(psutil.Process(mcp.pid))
                if os.getenv("WB_WIRE"):

                    def result():
                        return json.loads(request()["content"][0]["text"])

                    original = result()[0]["id"]
                    sessions = FakeServer.sessions
                    before = measure(process)
                    time.sleep(12)
                    stats["configured_idle_12s"] = diff(before, measure(process))
                    stats["idle_imap_connections"] = FakeServer.sessions - sessions
                    assert sessions == FakeServer.sessions
                    FakeServer.total = 52
                    FakeServer.drop = True
                    try:
                        request(name="workbench_sync")
                    except AssertionError as e:
                        assert "isError" in str(e)
                    else:
                        raise AssertionError("drop was ignored")
                    assert result()[0]["uid"] == 50
                    FakeServer.total = 54
                    FakeServer.drop = False
                    time.sleep(2.2)
                    start = time.monotonic()
                    request(name="workbench_sync")
                    stats["recover_four_ms"] = (time.monotonic() - start) * 1000
                    request(name="workbench_sync")
                    assert [x["uid"] for x in result()] == list(range(54, 4, -1))
                    FakeServer.epoch = 91
                    FakeServer.total = 4
                    request(name="workbench_sync")
                    after = result()
                    assert [x["uid"] for x in after] == [4, 3, 2, 1]
                    assert all(
                        "epoch 91" in x["subject"] and x["id"] > original for x in after
                    )
                    stats["recovery"] = [
                        "partial response kept cursor 50",
                        "caught up 51-54",
                        "replay stable",
                        "epoch 91 isolated 1-4",
                    ]
            finally:
                mcp.stdin.close()
                mcp.wait(timeout=5)
            sys.path.insert(0, str(ROOT))
            from scripts.build_hermes import build

            path = Path(work) / "workbench"
            build(path)
            spec = importlib.util.spec_from_file_location(
                "fixture_plugin", path / "__init__.py"
            )
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module

            class Context:
                tools = {}

                def register_tool(self, **kwargs):
                    self.tools[kwargs["name"]] = kwargs["handler"]

            os.environ.update(env)
            plugin_before = measure(psutil.Process())
            start = time.monotonic()
            spec.loader.exec_module(module)
            module.register(Context())
            stats["plugin_register_ms"] = (time.monotonic() - start) * 1000

            def plugin():
                rows = json.loads(
                    Context.tools["workbench_search"]({"account": "sample"})
                )
                assert len(rows) == (4 if os.getenv("WB_WIRE") else 50)

            stats["plugin_search_ms"] = timed(plugin)
            stats["plugin_host_delta"] = diff(plugin_before, measure(psutil.Process()))
            stats["fetch_counts"] = {x: commands.count(x) for x in set(commands)}
            stats["after"] = measure(process)
            print(json.dumps(stats, indent=2))
        finally:
            proc.terminate()
            proc.wait(timeout=10)
            server.shutdown()


if __name__ == "__main__":
    run()
