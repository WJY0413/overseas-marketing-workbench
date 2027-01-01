"""Run with Python driver + Playwright, the app Python as argv[1], Chromium as argv[2]."""

import importlib.util
import json
import os
import socket
import socketserver
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

import psutil
from measure import get, measure
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
commands = []


class FakeServer(socketserver.StreamRequestHandler):
    def handle(self):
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
                write(b"* CAPABILITY IMAP4rev1")
            elif op.startswith(b"EXAMINE"):
                write(b"* 50 EXISTS")
                write(b"* OK [UIDVALIDITY 90] epoch")
            elif op.startswith(b"FETCH "):
                for i in range(1, 51):
                    write(b"* %d FETCH (UID %d)" % (i, i))
            elif op.startswith(b"UID SEARCH"):
                write(b"* SEARCH 50")
            elif op.startswith(b"UID FETCH"):
                if b"HEADER.FIELDS" in op:
                    commands.append("headers")
                    fields = op.split(b"PEEK[")[1].split(b"]")[0]
                    for i in range(1, 51):
                        data = (
                            f"From: Fixture <info@example.test>\r\nSubject: Fixture {i}\r\n"
                            f"Message-ID: <{i}@example.test>\r\nReferences: <root@example.test>\r\n\r\n"
                        ).encode()
                        write(
                            b"* %d FETCH (UID %d FLAGS () BODY[" % (i, i)
                            + fields
                            + b"]<0> {%d}" % len(data)
                        )
                        write(data + b")")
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
                    for i in range(1, 51):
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
            WORKBENCH_INBOXES=json.dumps({"sample": {"username": "a", "host": "invalid"}}),
            WORKBENCH_AGENT_TOKEN="fixture-" * 5,
            WORKBENCH_AGENT_WRITE="true",
            WORKBENCH_PORT=str(port),
            DRY_RUN_EMAIL="true",
        )
        proc = subprocess.Popen(
            [sys.argv[1], "-c", APP, str(port), str(server.server_address[1])], cwd=work, env=env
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
                browser = pw.chromium.launch(executable_path=sys.argv[2])
                page = browser.new_page()
                page.set_default_timeout(8000)
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.goto(base + "/inbox")
                assert not commands
                start = time.monotonic()
                page.get_by_role("button", name="刷新 · sample").click()
                assert "Fixture 50" in page.content(), page.locator("body").inner_text()[:500]
                stats["click_sync50_ms"] = (time.monotonic() - start) * 1000
                assert commands == ["headers"]
                page.locator(".mail-row").first.click()
                assert page.locator("pre").inner_text() == "Hello world"
                assert "file" not in commands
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
                                params=dict(name=name, arguments=args or {"account": "sample"}),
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
                stats["mcp_sync_no_change_ms"] = timed(lambda: request(name="workbench_sync"))
                stats["mcp"] = measure(psutil.Process(mcp.pid))
            finally:
                mcp.stdin.close()
                mcp.wait(timeout=5)
            sys.path.insert(0, str(ROOT))
            from scripts.build_hermes import build

            path = Path(work) / "workbench"
            build(path)
            spec = importlib.util.spec_from_file_location("fixture_plugin", path / "__init__.py")
            module = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = module

            class Context:
                tools = {}

                def register_tool(self, **kwargs):
                    self.tools[kwargs["name"]] = kwargs["handler"]

            os.environ.update(env)
            start = time.monotonic()
            spec.loader.exec_module(module)
            module.register(Context())
            stats["plugin_register_ms"] = (time.monotonic() - start) * 1000

            def plugin():
                rows = json.loads(Context.tools["workbench_search"]({"account": "sample"}))
                assert len(rows) == 50

            stats["plugin_search_ms"] = timed(plugin)
            stats["fetch_counts"] = {x: commands.count(x) for x in set(commands)}
            stats["after"] = measure(process)
            print(json.dumps(stats, indent=2))
        finally:
            proc.terminate()
            proc.wait(timeout=10)
            server.shutdown()


if __name__ == "__main__":
    run()
