"""Exercise agent tools and UI via the real ASGI server, a fresh database and blocked transport."""

import os
import re
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase


class Agent(TestCase):
    def test_approval_and_restart(self):
        with TemporaryDirectory() as home:
            env = dict(
                PATH=os.environ["PATH"],
                HOME=home,
                WORKBENCH_DATA_DIR=home,
                PYTHONPATH=str(Path(__file__).resolve().parents[1]),
                DRY_RUN_EMAIL="true",
                WORKBENCH_AGENT_TOKEN="fixture-" * 5,
                WORKBENCH_AGENT_WRITE="true",
            )
            subprocess.run([sys.executable, __file__, "create"], cwd=home, env=env, check=True)
            subprocess.run([sys.executable, __file__, "restart"], cwd=home, env=env, check=True)


if __name__ == "__main__":
    from types import SimpleNamespace
    from unittest.mock import patch

    from sqlmodel import Session
    from starlette.testclient import TestClient

    from app.db import engine
    from app.entry import app, needs_dispatch
    from app.mail_store import transaction
    from app.models import Company, Contact, EmailDraft, SenderAccount

    auth = {"authorization": "Bearer " + os.environ["WORKBENCH_AGENT_TOKEN"]}

    def call(name, **args):
        return client.post(
            "/api/agent", json={"name": "workbench_" + name, "arguments": args}, headers=auth
        )

    key = "test-queue-00001"
    with (
        patch("socket.socket.connect", side_effect=AssertionError("Network forbidden")),
        patch("app.services.queue.validate_contact_email", return_value=SimpleNamespace(is_blocking=False)),
        TestClient(app) as client,
    ):
        if sys.argv[1] == "restart":
            assert client.get("/health").json()["core"]
            assert call("queue_approved", draft_id=1, key=key).json()["replayed"]
            with transaction() as db:
                assert (
                    db.execute(
                        "SELECT count(*) FROM email_events WHERE event_type='agent_queued'"
                    ).fetchone()[0]
                    == 1
                )
                assert (
                    db.execute("SELECT status FROM email_drafts WHERE draft_id=2").fetchone()[0]
                    == "send_unknown"
                )
                assert (
                    db.execute("SELECT body_html FROM email_drafts WHERE draft_id=3").fetchone()[0]
                    == "history"
                )
            sys.exit()
        assert client.get("/inbox").status_code == 200
        assert client.get("/address-book").status_code == 200
        assert client.post("/api/agent", json={}).status_code == 403
        assert call("approve").status_code == 409
        assert call("status").json()["dry_run"]
        assert client.get("/").status_code == 200
        with Session(engine) as s:
            s.add(Company(id="A", name="Company", domain="company.test"))
            s.add(Contact(company_id="A", email="demo@company.test"))
            s.add(SenderAccount(name="Sender", email="sender@company.test", smtp_host="invalid"))
            s.commit()
        args = dict(
            contact_id=1, sender_id=1, key="test-draft-0001", subject="Demo", body="Hello, <p>review</p>"
        )
        draft = call("draft", **args)
        assert draft.status_code == 200, draft.text
        assert call("draft", **args).json()["replayed"]
        assert call("draft", **dict(args, subject="changed")).status_code == 409
        assert call("queue_approved", draft_id=1, key=key).status_code == 409
        review = client.get("/agent/review")
        assert "&lt;p&gt;review&lt;/p&gt;" in review.text
        values = dict(re.findall('name="(draft_id|expires|signature)" value="([^"]+)"', review.text))
        assert client.post("/agent/review", data=values).status_code == 403
        origin = {"origin": "http://testserver"}
        assert (
            client.post("/agent/review", data=dict(values, signature="wrong"), headers=origin).status_code
            == 409
        )
        assert client.post("/agent/review", data=values, headers=origin).status_code == 200
        with transaction() as db:
            db.execute("UPDATE sender_accounts SET email='changed@company.test'")
        assert call("queue_approved", draft_id=1, key=key).status_code == 409
        with transaction() as db:
            db.execute("UPDATE sender_accounts SET email='sender@company.test'")
        queued = call("queue_approved", draft_id=1, key=key)
        assert queued.status_code == 200, queued.text
        assert call("queue_approved", draft_id=1, key=key).json()["replayed"]
        assert call("queue_approved", draft_id=1, key="different-key-01").status_code == 409
        with Session(engine) as s:
            for status in ("sending", "sent"):
                s.add(
                    EmailDraft(
                        company_id="A", contact_id=1, status=status, subject="Previous", body_html="history"
                    )
                )
            s.commit()
        assert needs_dispatch()
