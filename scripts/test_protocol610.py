"""Wire-level lost final 250. Only loopback, ephemeral test certificate and synthetic profile."""

import json
import os
from pathlib import Path
import re
import socket
import socketserver
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from urllib.parse import urlencode
from http.client import HTTPConnection

ROOT = Path(__file__).resolve().parents[1]
LOOP = "127.0.0.1"
BOOT = """
import sys,os
def offline(event,args):
    if event == 'socket.connect' and args[1]!=('127.0.0.1',int(os.environ['FIXTURE_PORT'])):
        raise PermissionError("Only synthetic SMTP permitted")
sys.addaudithook(offline)
from app.services import queue
from types import SimpleNamespace
queue.validate_contact_email=lambda *a,**kw: SimpleNamespace(is_blocking=False)
from app.server import serve
from app.db import create_db_and_tables, engine
from app.models import SenderAccount, Company, Contact
from sqlmodel import Session
from datetime import time
create_db_and_tables()
with Session(engine) as s:
    if not s.get(Contact,1):
        s.add(Company(id="A",name="Synthetic",domain="example.test"))
        s.add(Contact(company_id="A",email="demo@example.test"))
        s.add(SenderAccount(name="Fixture",email="sender@example.test",smtp_host="127.0.0.1",
            smtp_port=int(os.environ["FIXTURE_PORT"]),password_env="SMTP_TEST_PASSWORD",
            window_start=time.min,window_end=time.max,random_delay_min_seconds=0,random_delay_max_seconds=0))
        s.commit()
serve(int(os.environ["WORKBENCH_PORT"]))
"""


class SMTP(socketserver.StreamRequestHandler):
    def finish(self):
        try:
            super().finish()
        finally:
            if isinstance(self.connection, ssl.SSLSocket):
                self.connection.close()

    def handle(self):
        def say(line):
            self.wfile.write(line + b"\r\n")

        say(b"220 fixture")
        while line := self.rfile.readline():
            cmd = line.split()[0].upper()
            if cmd == b"EHLO":
                say(b"250-fixture")
                say(
                    b"250 AUTH PLAIN"
                    if isinstance(self.connection, ssl.SSLSocket)
                    else b"250 STARTTLS"
                )
            elif cmd == b"STARTTLS":
                say(b"220 start")
                self.finish()
                self.request = self.server.tls.wrap_socket(
                    self.connection, server_side=True
                )
                self.setup()
            elif cmd == b"AUTH":
                say(b"235 ok")
            elif cmd == b"RCPT" and self.server.outcome == "failed":
                self.server.rejected += 1
                say(b"550 fixture rejected recipient")
            elif cmd == b"QUIT":
                say(b"221 bye")
                return
            elif cmd in (b"MAIL", b"RCPT", b"RSET"):
                say(b"250 ok")
            elif cmd == b"DATA":
                say(b"354 continue")
                while data := self.rfile.readline():
                    if data == b".\r\n":
                        self.server.accepted += 1
                        if self.server.outcome == "sent":
                            say(b"250 accepted")
                            break
                        self.connection.close()  # withhold the final 250
                        return
            else:
                say(b"500 unsupported")


class Protocol(unittest.TestCase):
    def test_lost_final_reply(self):
        self.run_outcome("send_unknown")

    def test_acknowledged_and_rejected_do_not_become_unknown_after_restart(self):
        for status in ("sent", "failed"):
            with self.subTest(status=status):
                self.run_outcome(status)

    def run_outcome(self, status):
        with (
            tempfile.TemporaryDirectory() as work,
            socketserver.ThreadingTCPServer((LOOP, 0), SMTP) as smtp,
        ):
            (Path(work) / "openssl.cnf").write_text(
                "[req]\ndistinguished_name=dn\nx509_extensions=ext\n[dn]\n[ext]\nsubjectAltName=IP:127.0.0.1\n"
            )
            subprocess.run(
                [
                    "openssl",
                    "req",
                    "-x509",
                    "-newkey",
                    "rsa:2048",
                    "-nodes",
                    "-days",
                    "1",
                    "-subj",
                    "/CN=fixture",
                    "-config",
                    "openssl.cnf",
                    "-keyout",
                    "key.pem",
                    "-out",
                    "cert.pem",
                ],
                check=True,
                cwd=work,
                stderr=subprocess.PIPE,
            )
            smtp.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            smtp.tls.load_cert_chain(Path(work) / "cert.pem", Path(work) / "key.pem")
            smtp.outcome = status
            smtp.accepted = smtp.rejected = 0
            threading.Thread(target=smtp.serve_forever, daemon=True).start()
            try:
                self.exercise(work, smtp)
            finally:
                smtp.shutdown()

    def exercise(self, work, smtp):
        env = dict(
            PATH=os.environ["PATH"],
            PYTHONPATH=str(ROOT),
            HOME=work,
            WORKBENCH_DATA_DIR=work,
            SSL_CERT_FILE=str(Path(work) / "cert.pem"),
            FIXTURE_PORT=str(smtp.server_address[1]),
            WORKBENCH_AGENT_TOKEN="test-" * 8,
            WORKBENCH_AGENT_WRITE="true",
            DRY_RUN_EMAIL="false",
            SMTP_TEST_PASSWORD="fake",
        )
        key = "one-submission-test"

        def http(path, body=None, headers=None):
            conn = HTTPConnection(LOOP, port, timeout=8)
            try:
                conn.request("POST" if body else "GET", path, body, headers or {})
                res = conn.getresponse()
                data = res.read().decode()
                self.assertIn(res.status, (200, 303), data[:500])
                return data
            finally:
                conn.close()

        def api(name, **args):
            return json.loads(
                http(
                    "/api/agent",
                    json.dumps(dict(name="workbench_" + name, arguments=args)),
                    {
                        "Authorization": "Bearer " + env["WORKBENCH_AGENT_TOKEN"],
                        "Content-Type": "application/json",
                    },
                )
            )

        for start in range(2):
            with socket.socket() as sock:
                sock.bind((LOOP, 0))
                port = sock.getsockname()[1]
            env["WORKBENCH_PORT"] = str(port)
            proc = subprocess.Popen([sys.executable, "-c", BOOT], cwd=work, env=env)
            try:
                for _ in range(600):
                    try:
                        http("/health")
                        break
                    except OSError:
                        if proc.poll() is not None:
                            self.fail("Service stopped")
                        time.sleep(0.025)
                if not start:
                    api(
                        "draft",
                        contact_id=1,
                        sender_id=1,
                        key="wire-draft-01",
                        subject="Test",
                        body="Hello world",
                    )
                    form = dict(
                        re.findall(
                            'name="(draft_id|expires|signature)" value="([^"]+)"',
                            http("/agent/review"),
                        )
                    )
                    http(
                        "/agent/review",
                        urlencode(form),
                        {
                            "Origin": f"http://{LOOP}:{port}",
                            "Content-Type": "application/x-www-form-urlencoded",
                        },
                    )
                    api("queue_approved", draft_id=1, key=key)
                    for _ in range(100):
                        state = api("operation", key=key)
                        if state["status"] not in ("sending", "queued"):
                            break
                        time.sleep(0.05)
                    self.assertEqual(state["status"], smtp.outcome, state)
                else:
                    req = dict(
                        id=1,
                        method="tools/call",
                        params=dict(
                            name="workbench_queue_approved",
                            arguments=dict(draft_id=1, key=key),
                        ),
                    )
                    output = subprocess.check_output(
                        [sys.executable, "-I", "-B", str(ROOT / "workbench_mcp.py")],
                        input=json.dumps(req) + "\n",
                        text=True,
                        env=env,
                        cwd=work,
                    )
                    reply = json.loads(
                        json.loads(output)["result"]["content"][0]["text"]
                    )
                    self.assertTrue(reply["replayed"])
                    if smtp.outcome == "send_unknown":
                        self.assertEqual(reply["label"], "接受状态未知、待核实")
                        self.assertIn(reply["label"], http("/"))
                    if smtp.outcome == "sent":
                        self.assertIn("最终投递未确认", reply["label"])
                    self.assertEqual(reply["status"], smtp.outcome)
                    self.assertEqual(api("operation", key=key)["status"], smtp.outcome)
                    self.assertEqual(api("history"), {"sent": 1} if smtp.outcome == "sent" else {})
                    plugin = """
from scripts.build_hermes import build
from pathlib import Path
build(Path("workbench"))
from workbench import register
class Context:
    tools={}
    def register_tool(self,**kwargs):
        self.tools[kwargs["name"]]=kwargs["handler"]
ctx=Context()
register(ctx)
print(ctx.tools["workbench_queue_approved"]({"draft_id":1,"key":"one-submission-test"}))
"""
                    output = subprocess.check_output(
                        [sys.executable, "-c", plugin], env=env, cwd=work, text=True
                    )
                    self.assertEqual(json.loads(output), reply)
                self.assertEqual((smtp.accepted, smtp.rejected), (0, 1) if smtp.outcome == "failed" else (1, 0))
            finally:
                proc.terminate()
                proc.wait(timeout=12)
        self.assertEqual((smtp.accepted, smtp.rejected), (0, 1) if smtp.outcome == "failed" else (1, 0))
