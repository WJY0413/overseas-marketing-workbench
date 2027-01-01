"""Short SQLite transactions. The dispatch engine and the mail view share one file."""

import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from threading import BoundedSemaphore

from app.config import get_settings

_slots = BoundedSemaphore(3)


def database():
    settings = get_settings()
    if settings.database_url:
        from sqlalchemy.engine import make_url

        url = make_url(settings.database_url)
        if url.get_backend_name() != "sqlite" or not url.database or url.database == ":memory:":
            raise ValueError("收件和通讯录需要本机 SQLite 文件。")
        return Path(url.database).resolve()
    return (settings.data_dir / "workbench.db").resolve()


@contextmanager
def transaction():
    with _slots, closing(sqlite3.connect(database(), timeout=4)) as db, db:
        db.row_factory = sqlite3.Row
        yield db


def has_table(db, table):
    return bool(
        db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
    )
