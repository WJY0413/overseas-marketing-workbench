"""Package the empty native catalog from the real schema. Never migrate existing BD data."""

from contextlib import closing, chdir
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

from app.config import get_settings
from app.mail_store import MAIL_TABLES, database, dispatch_lock

ASSET = Path(__file__).with_name("first-catalog.json")
DEFAULTS = {"email_templates": 2, "follow_up_rules": 1, "template_rotation_policies": 1, "app_settings": 1}


def compile_defaults():
    """Build process only, in a fresh temporary HOME with no inherited settings."""
    import os
    from tempfile import TemporaryDirectory

    with TemporaryDirectory() as tmp, chdir(tmp):
        os.environ.clear()
        os.environ.update(HOME=tmp, WORKBENCH_DATA_DIR=tmp, DRY_RUN_EMAIL="true")
        from app import models  # register the complete SQLModel schema
        from app.db import create_db_and_tables, engine
        from app.seed import seed_defaults
        from app.services.rotation import ensure_rotation_policies
        from sqlmodel import Session

        if database() != Path(tmp).resolve() / "workbench.db" or database().exists():
            raise ValueError("Empty scratch catalog required")
        create_db_and_tables(run_storage_migrations=False)
        seed_defaults()
        with Session(engine) as session:
            ensure_rotation_policies(session)
            session.commit()
        engine.dispose()
        groups = {}
        with closing(sqlite3.connect(database())) as db:
            ddl = [sql for sql, in db.execute(
                "SELECT sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY type DESC, name"
            )]
            for table, in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"):
                rows = db.execute(f'SELECT * FROM "{table}" ORDER BY rowid')
                cols = [c[0] for c in rows.description]
                values = list(rows)
                if len(values) != DEFAULTS.get(table, 0):
                    raise ValueError("Review changed native defaults before packaging")
                if values:
                    # Resolve timestamps on first use. No builder-specific data in the bundle.
                    groups[table] = [cols, [[None if k in ("created_at", "updated_at") else v
                                             for k, v in zip(cols, row)] for row in values]]
        if groups.keys() != DEFAULTS.keys() or ASSET.exists():
            raise ValueError("Unexpected native seed")
        if any(not statement.startswith(("CREATE TABLE ", "CREATE INDEX ", "CREATE UNIQUE INDEX "))
               for statement in ddl):
            raise ValueError("Unexpected native DDL")
        data = json.dumps([ddl, groups], separators=(",", ":")).encode()
        ASSET.write_bytes(data)
        ASSET.with_suffix(".sha256").write_text(sha256(data).hexdigest(), encoding="ascii")


def _mail_only(db):
    # Never apply a fresh stamp to an old, foreign or partially migrated schema.
    return (not db.execute("PRAGMA user_version").fetchone()[0]
            and not db.execute("PRAGMA application_id").fetchone()[0]
            and all(kind in ("table", "index") and table in MAIL_TABLES and
                    not (sql or "").upper().startswith("CREATE VIRTUAL")
                    for kind, table, sql in db.execute("SELECT type,tbl_name,sql FROM sqlite_master")))


def _create(db, ddl, groups):
    for statement in ddl:
        db.execute(statement)
    tick = datetime.now(timezone.utc).replace(tzinfo=None)
    for table, (columns, rows) in groups.items():
        columns_sql = ",".join(f'"{name}"' for name in columns)
        placeholders = ",".join("?" for _ in columns)
        for row in rows:
            # Stable ordering even if SQLite's wall clock has only second resolution.
            for index, key in enumerate(columns):
                if key in ("created_at", "updated_at"):
                    row[index] = tick.isoformat(" ", timespec="microseconds")
                    tick += timedelta(microseconds=1)
            db.execute(f'INSERT INTO "{table}" ({columns_sql}) VALUES ({placeholders})', row)


def _eligible():
    cfg = get_settings()
    path = database()
    return (ASSET.is_file() and cfg.dry_run_email and not cfg.database_url and not cfg.bd_database_path
            and not cfg.bounce_scan_enabled and not cfg.bundled_nogo_seed_library_path.exists()
            and path == cfg.data_dir.resolve() / "workbench.db")


def _asset():
    # The bundle signature covers code and resources. This additional check
    # detects an incomplete or damaged copy before the first write.
    checksum = ASSET.with_suffix(".sha256")
    data = ASSET.read_bytes()
    if not checksum.is_file() or sha256(data).hexdigest() != checksum.read_text(encoding="ascii"):
        raise ValueError("Native catalog checksum mismatch")
    ddl, groups = json.loads(data)
    if {table: len(rows) for table, (_, rows) in groups.items()} != DEFAULTS:
        raise ValueError("Unexpected native defaults")
    return ddl, groups


def prepare():
    """One transaction, only on first native catalog access under the Core lock."""
    if not _eligible():
        return False
    path = database()
    if path.exists():
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            if not _mail_only(db):
                return False
    ddl, groups = _asset()
    with dispatch_lock(path), closing(sqlite3.connect(path, timeout=4)) as db, db:
        if db.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
            return False
        db.execute("BEGIN IMMEDIATE")
        if not _mail_only(db):
            return False
        _create(db, ddl, groups)
    return True


def add_sender(values, check_new, requires_recovery):
    """Called inside both setup and activation locks. False only before the insert."""
    from app.catalog import initialized
    from app.services.sender_entry import sender_fields
    from app.time_utils import utc_now

    if not _eligible():
        return False
    prepare()
    path = database()
    ddl, _ = _asset()
    with dispatch_lock(path), closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=4)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        table = db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='sender_accounts'").fetchone()
        if (not table or table[0] not in ddl or requires_recovery(db)
                or db.execute("PRAGMA user_version").fetchone()[0]
                or db.execute("PRAGMA application_id").fetchone()[0]
                or db.execute("SELECT 1 FROM sqlite_master WHERE type='trigger'").fetchone()
                or not initialized(db)):
            return False
        address = values["email"]
        check_new(address, db.execute(
            "SELECT 1 FROM sender_accounts WHERE lower(email)=? LIMIT 1", (address,)
        ).fetchone() is not None)
        row = sender_fields(**values)
        for key in ("window_start", "window_end"):
            row[key] = row[key].isoformat(timespec="microseconds")
        now = utc_now().replace(tzinfo=None).isoformat(" ", timespec="microseconds")
        row.update(is_active=True, created_at=now, updated_at=now)
        # Keys come only from sender_fields. Never take column names from the form.
        names = ",".join(row)
        parameters = ",".join("?" for _ in row)
        db.execute(f"INSERT INTO sender_accounts ({names}) VALUES ({parameters})", tuple(row.values()))
    return True
