"""Called only by serve.py --profile20, after installation of the offline sink."""
import cProfile
from pathlib import Path
import pstats


def measure_calls(tick):
    from app import main, scheduler
    from app.db import create_db_and_tables, engine
    from app.models import EmailDraft, EmailTemplate
    from app.services import queue
    from sqlmodel import Session, select

    create_db_and_tables()
    results = {}

    def stage(name, fn):
        pr = cProfile.Profile()
        with Session(engine) as session:
            result = pr.runcall(fn, session)
        counts = {"parse": 0, "compile": 0, "execute": 0}
        for (file, _, func), (_, calls, *_) in pstats.Stats(pr).stats.items():
            if Path(file).as_posix().endswith("/jinja2/environment.py") and func in ("parse", "compile"):
                counts[func] += calls
            elif func == "<method 'execute' of 'sqlite3.Cursor' objects>":
                counts["execute"] += calls
        results[name] = counts
        return result

    def submit(s):
        ids = s.exec(select(EmailDraft.id).where(EmailDraft.id > 14363)).all()
        assert len(ids) == 20
        return queue.create_queue_handoff(s, ids, [1, 2, 3, 4], None, "rotate").total_count

    def send(s):
        total = 0
        for _ in range(20):
            delay = scheduler._delay(s)
            assert delay is not None
            tick(delay)
            total += queue.process_due_queue(s)["sent"]
        return total

    generated = stage("generate", lambda s: main._generate_drafts_for_contacts(
        s, s.get(EmailTemplate, 1), list(range(1, 21))))
    assert generated["auto_approved"] == 20
    assert stage("submit", submit) == 20
    assert stage("intake", queue.process_next_queue_handoff_batch)["queued"] == 20
    assert stage("dispatch", send) == 20
    return results
