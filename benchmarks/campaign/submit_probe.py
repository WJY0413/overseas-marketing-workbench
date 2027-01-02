"""Isolate synchronous handoff time, no background worker. Only from guarded serve.py."""
import hashlib
from pathlib import Path
from time import perf_counter, process_time


def probe(prepare):
    from sqlmodel import Session, select
    from app import main
    from app.db import create_db_and_tables, engine
    from app.models import EmailDraft, EmailTemplate, QueueHandoffRun
    from app.version import APP_VERSION

    create_db_and_tables()
    assert not Path("sink.jsonl").exists()
    with Session(engine) as s:
        if prepare:
            assert not s.exec(select(EmailDraft.id).where(EmailDraft.id > 14363)).first()
            for n in range(1, 1001, 50):
                stats = main._generate_drafts_for_contacts(s, s.get(EmailTemplate, 1), list(range(n, n+50)))
                assert stats["auto_approved"] == 50
            return {"prepared": 1000}
        ids = s.exec(select(EmailDraft.id).where(EmailDraft.id > 14363,
                     EmailDraft.status == "approved").order_by(EmailDraft.id)).all()
        assert len(ids) == 1000
        cpu, wall = process_time(), perf_counter()
        reply = main.start_send_batch(None, [1, 2, 3, 4], "", "rotate", ids, False, s)
        ms, cpu_ms = 1000 * (perf_counter()-wall), 1000 * (process_time()-cpu)
        run = s.exec(select(QueueHandoffRun)).one()
        assert reply.status_code == 303 and run.total_count == 1000 and not run.cursor
        assert not Path("sink.jsonl").exists()
        return dict(version=APP_VERSION, ms=round(ms, 3), cpu_ms=round(cpu_ms, 3),
                    approvals=hashlib.sha256(run.approval_snapshot.encode()).hexdigest())
