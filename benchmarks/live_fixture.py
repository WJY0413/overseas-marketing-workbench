"""Use the frozen first-receipt fixture, creating a private process for each page."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import socket
import socketserver
import subprocess
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic_ns, sleep

from receive50 import APP, FakeServer, Listening, commands, get, ms, visit


def engine(pw, name):
    options = {}
    if name == "chromium":
        options = dict(executable_path="/usr/bin/chromium", args=["--disable-background-networking"])
    return getattr(pw, name).launch(**options)


@contextmanager
def trial(browser, python, root, mode, second=False):
    class Fixture(FakeServer):
        total = 50 if mode in ("manual", "idle_start") else 0
        sessions = 0
        listening = Listening()
        push = Event()

    commands.clear()
    accounts = {"sample":{"host":"fixture.invalid", "username":"fixture"}}
    if second:
        accounts["secondary"] = {"host":"fixture.invalid", "username":"fixture2"}
    with TemporaryDirectory() as work, socketserver.ThreadingTCPServer(
        ("127.0.0.1", 0), Fixture
    ) as server:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        url = f"http://127.0.0.1:{port}/inbox"
        env = dict(
            PATH=os.environ["PATH"], HOME=work, PYTHONPATH=str(Path(root).resolve()),
            WORKBENCH_DATA_DIR=work, DRY_RUN_EMAIL="true",
            WORKBENCH_IDLE_ACCOUNT="" if mode == "manual" else "sample",
            WORKBENCH_INBOXES=json.dumps(accounts), PYTHONNOUSERSITE="1",
        )
        context = browser.new_context(viewport={"width":1280,"height":800})
        page = context.new_page()
        page.set_default_timeout(10000)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        thread = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            start = monotonic_ns()
            proc = subprocess.Popen(
                [str(Path(python).absolute()), "-B", "-P", "-c", APP, str(port), str(server.server_address[1])],
                cwd=work, env=env,
            )
            try:
                yield page, url, port, start, Fixture, proc
                assert not errors, errors
            finally:
                # Close the client before stopping only this disposable service.
                try:
                    context.close()
                finally:
                    proc.terminate()
                    proc.wait(timeout=20)
        finally:
            server.shutdown()
            thread.join()


def open_empty(page, url, port, start, fixture, proc):
    for _ in range(1200):
        try:
            get(port, "/health")
            break
        except OSError:
            sleep(0.01)
    else:
        raise TimeoutError("health")
    assert fixture.listening.wait(10)
    visit(page,url)
    assert not page.locator(".mail-list .mail-row").count()
    assert not commands and fixture.sessions == 1


def publish(fixture, total):
    fixture.listening.clear()
    start = monotonic_ns()
    fixture.total = total
    fixture.push.set()
    assert fixture.listening.wait(10)
    return ms(start,fixture.listening.when)
