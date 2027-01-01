"""Run v6.0.5 seed with v6.0.5 interpreter, then activate 6.1.0 on this test DB only."""

from measure import SEED
import json, os, sqlite3, subprocess, sys
from pathlib import Path
from tempfile import TemporaryDirectory
from contextlib import closing

EXTRA = """
from app.models import DraftPrepItem
with Session(engine) as s:
    s.add(DraftPrepItem(contact_id=500))
    s.commit()
"""
ACTIVATE = """
import sys
def offline(event,args):
    if event=='socket.connect':raise PermissionError("No network")
sys.addaudithook(offline)
from app import main
from app.services import address_book,inbox
main.startup()
try:
    inbox.setup()
    address_book.setup()
finally: main.shutdown()
"""


def run():
    old, oldpy, newpy = sys.argv[1:]
    old = Path(old).resolve()
    assert (old / "VERSION").read_text().strip() == "6.0.5"
    with TemporaryDirectory() as work:

        def perform(root, python, code):
            env = dict(
                PATH=os.environ["PATH"],
                HOME=work,
                PYTHONPATH=str(root),
                WORKBENCH_DATA_DIR=work,
                DRY_RUN_EMAIL="true",
            )
            subprocess.run([python, "-c", code], cwd=work, env=env, check=True)

        perform(old, oldpy, SEED + EXTRA)

        def snapshot():
            with closing(sqlite3.connect(Path(work) / "workbench.db")) as db:
                assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
                return {
                    name: db.execute(
                        f'SELECT * FROM "{name}" ORDER BY rowid'
                    ).fetchall()
                    for name in (
                        "companies",
                        "contacts",
                        "email_drafts",
                        "draft_prep_items",
                        "sender_accounts",
                        "activity_records",
                        "suppressions",
                        "email_templates",
                    )
                }

        before = snapshot()
        for _ in range(2):
            perform(Path(__file__).resolve().parents[1], newpy, ACTIVATE)
            after = snapshot()
            for name in before:
                assert before[name] == after[name], name
        print(
            json.dumps(
                dict(
                    restarts=2,
                    unchanged_rows={name: len(val) for name, val in before.items()},
                ),
                indent=2,
            )
        )


if __name__ == "__main__":
    run()
