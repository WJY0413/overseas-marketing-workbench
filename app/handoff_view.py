"""A handoff is an intake cursor, never evidence of delivery or approval."""

from contextlib import closing
from datetime import datetime
import sqlite3
from types import SimpleNamespace

from app.mail_store import MAIL_TABLES, database, tables_in


def progress(row):
    if row is None:
        return {"status": "idle", "total": 0, "cursor": 0, "queued": 0, "excluded": 0, "last_error": None}
    return dict(id=row.id, status=row.status, total=row.total_count, cursor=row.cursor,
                queued=row.queued_count, excluded=row.excluded_count, batch_size=row.batch_size,
                last_error=row.last_error, updated_at=row.updated_at.isoformat() if row.updated_at else None)


def snapshot(requires_recovery):
    """None requests the migration/recovery aware handler. Never create an empty file."""
    path = database()
    if not path.exists():
        return progress(None)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=4)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        if tables_in(db) <= MAIL_TABLES:
            return progress(None)
        if requires_recovery(db):
            return None
        # Never materialize approval snapshots or potentially large serialized ID lists.
        return latest(db)


def latest(db):
    """Fresh committed row only. Called with a private reader or a checked-out handle."""
    cursor = db.execute("""SELECT handoff_id id,status,total_count,cursor,queued_count,
                        excluded_count,batch_size,last_error,updated_at
                     FROM queue_handoff_runs ORDER BY created_at DESC,handoff_id DESC LIMIT 1""")
    row = cursor.fetchone()
    if row is None:
        return progress(None)
    item = SimpleNamespace(**dict(zip((col[0] for col in cursor.description), row)))
    try:
        item.updated_at = datetime.fromisoformat(item.updated_at)
    except (ValueError, TypeError):
        return None
    return progress(item)
