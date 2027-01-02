"""Local address cards and explicitly configured read-only SQLite sources."""

import sqlite3
from contextlib import closing
from pathlib import Path
from time import monotonic

from app.config import get_settings
from app.mail_store import agent_read, database, has_table, transaction

SIZE = 25


def setup():
    with transaction() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS address_cards(
            id INTEGER PRIMARY KEY, name TEXT NOT NULL, email TEXT NOT NULL UNIQUE COLLATE NOCASE,
            category TEXT NOT NULL, sender_id INTEGER REFERENCES sender_accounts(sender_account_id))""")
        db.execute("CREATE INDEX IF NOT EXISTS cards_group ON address_cards(category,id)")


def save(name, email, category="", sender_id=None):
    from email_validator import validate_email

    email = validate_email(
        email.strip(), check_deliverability=False, test_environment=True
    ).normalized.casefold()
    if not name.strip() or max(len(name), len(category), len(email)) > 254:
        raise ValueError("请检查姓名、邮箱及分组。")
    setup()
    with transaction() as db:
        if sender_id and (
            not has_table(db, "sender_accounts")
            or not db.execute(
                "SELECT 1 FROM sender_accounts WHERE sender_account_id=?", (sender_id,)
            ).fetchone()
        ):
            raise ValueError("发件账户不存在。")
        result = db.execute(
            """INSERT INTO address_cards(name,email,category,sender_id)
            VALUES (?,?,?,?) ON CONFLICT(email) DO NOTHING""",
            (name.strip(), email, category.strip(), sender_id or None),
        )
        return bool(result.rowcount)


def _quote(identifier):
    if not isinstance(identifier, str) or not identifier or "\0" in identifier:
        raise ValueError("无效字段名。")
    return '"' + identifier.replace('"', '""') + '"'


def _external(cfg, query, page):
    path = Path(cfg["path"]).expanduser()
    if not path.is_absolute() or not path.is_file() or path.resolve() == database():
        raise ValueError("请选择独立的只读客户库。")
    table = cfg["table"]
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        deadline = monotonic() + 2
        db.set_progress_handler(lambda: monotonic() > deadline, 5000)
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            raise ValueError("找不到指定的联系人表。")
        columns = {row[1] for row in db.execute("PRAGMA table_info(" + _quote(table) + ")")}
        fields = [cfg[x] for x in ("name", "email")]
        if not set(fields) <= columns:
            raise ValueError("客户库字段映射不匹配。")
        name, email = map(_quote, fields)
        statement = f"""SELECT substr({name},1,254),substr({email},1,254) FROM {_quote(table)}
            WHERE instr(lower(coalesce({name},'')||' '||coalesce({email},'')),lower(?))
            ORDER BY {email},{name} LIMIT ? OFFSET ?"""
        return [
            dict(name=n, email=e) for n, e in db.execute(statement, (query, SIZE + 1, (page - 1) * SIZE))
        ]


def search(source="local", query="", page=1, category="", sender_id=0):
    page = max(1, min(page, 100000))
    query = query[:200]
    if source not in ("local", "crm"):
        cfg = get_settings().workbench_books.get(source)
        if not cfg:
            raise ValueError("未知客户库。")
        try:
            return _external(cfg, query, page)
        except (sqlite3.Error, KeyError, TypeError, OSError) as exc:
            raise ValueError("客户库不可用或查询超时，请检查只读映射。") from exc
    if source == "local":
        if not agent_read.get():
            setup()
        sql = """SELECT c.id,c.name,c.email,c.category,s.email AS sender FROM address_cards c
            LEFT JOIN sender_accounts s ON s.sender_account_id=c.sender_id
            WHERE instr(lower(c.name||' '||c.email),lower(?))"""
        values = [query]
        if category:
            sql += " AND c.category=?"
            values.append(category)
        if sender_id:
            sql += " AND c.sender_id=?"
            values.append(sender_id)
        sql += " ORDER BY c.id DESC"
    else:
        sql = """SELECT contact_id AS id,contact_name AS name,primary_email AS email FROM contacts
            WHERE instr(lower(contact_name||' '||primary_email),lower(?)) ORDER BY contact_id DESC"""
        values = [query]
    with transaction() as db:
        if source == "local" and agent_read.get() and not has_table(db, "address_cards"):
            return []
        if source == "local" and not has_table(db, "sender_accounts"):
            sql = sql.replace("s.email AS sender", "NULL AS sender").replace(
                "LEFT JOIN sender_accounts s ON s.sender_account_id=c.sender_id", ""
            )
        if source == "crm" and not has_table(db, "contacts"):
            return []
        return [
            dict(r) for r in db.execute(sql + " LIMIT ? OFFSET ?", (*values, SIZE + 1, (page - 1) * SIZE))
        ]
