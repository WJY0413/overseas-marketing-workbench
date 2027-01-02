"""Read-only IMAP with a local header index. No sockets or credentials on import."""

import json
import os
import re
from contextlib import contextmanager
from threading import BoundedSemaphore
from time import monotonic

from app.config import get_settings
from app.mail_store import agent_read, has_table, transaction

PAGE = 50
MAX_FILE = 12 * 1024 * 1024
MAX_TEXT = 512 * 1024
gate = BoundedSemaphore(1)
failures = {}


class MailError(ValueError):
    pass


def accounts():
    return get_settings().workbench_inboxes


def identity(account):
    cfg = accounts().get(account)
    if (
        not cfg
        or not isinstance(cfg, dict)
        or not cfg.get("host")
        or not cfg.get("username")
    ):
        raise MailError("请先在本机配置 IMAP 收件账户。")
    return json.dumps(
        [account, cfg["host"].lower(), cfg.get("port", 993), cfg["username"]]
    )


@contextmanager
def connect(account):
    import ssl
    from imapclient import IMAPClient

    cfg = accounts()[account]
    if cfg.get("native_secret") and os.environ.get("WORKBENCH_NATIVE_SETUP") == "1":
        from app.services.secrets import decrypt_secret

        try:
            password = decrypt_secret(cfg["native_secret"])
        except (OSError, ValueError, RuntimeError):
            raise MailError("收件授权码无法解密。请在使用引导中移除该收件配置后重新添加。") from None
    else:
        from dotenv import dotenv_values

        variable = cfg.get("password_env", "")
        if not variable.startswith("IMAP_PASSWORD_"):
            raise MailError("请指定独立的 IMAP_PASSWORD_ 变量。")
        password = os.environ.get(variable) or dotenv_values(".env").get(variable)
    if not password:
        raise MailError("未配置该账户的 IMAP 专用密码。")
    with IMAPClient(
        cfg["host"],
        port=int(cfg.get("port", 993)),
        ssl=True,
        ssl_context=ssl.create_default_context(),
        timeout=12,
    ) as client:
        client.login(cfg["username"], password)
        yield client, client.select_folder("INBOX", readonly=True)


@contextmanager
def mailbox(account):
    key = identity(account)
    if not gate.acquire(blocking=False):
        raise MailError("收件连接正在使用，请稍后重试。")
    try:
        count, until = failures.get(key, (0, 0))
        if monotonic() < until:
            raise MailError(f"连接失败，请在 {int(until - monotonic()) + 1} 秒后重试。")
        try:
            with connect(account) as (client, info):
                if not info.get(b"UIDVALIDITY"):
                    raise MailError("服务器未返回有效的 UIDVALIDITY。")
                yield client, info
            failures.pop(key, None)
        except MailError:
            raise
        except Exception as exc:
            failures[key] = (count + 1, monotonic() + min(300, 2 ** min(count + 1, 9)))
            raise MailError(
                "收件失败，已保留本地记录。请检查网络、IMAP 授权后重试。"
            ) from exc
    finally:
        gate.release()


def setup():
    if agent_read.get():
        return
    with transaction() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS inbox_state(
            account TEXT PRIMARY KEY, generation INTEGER NOT NULL, high INTEGER NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS inbox_headers(
            id INTEGER PRIMARY KEY AUTOINCREMENT, account TEXT NOT NULL, generation INTEGER NOT NULL,
            uid INTEGER NOT NULL, thread TEXT NOT NULL, sender TEXT, subject TEXT, stamp TEXT,
            unread INTEGER NOT NULL, local_unread INTEGER, UNIQUE(account,generation,uid))""")
        db.execute("""CREATE INDEX IF NOT EXISTS inbox_thread
            ON inbox_headers(account,generation,thread,uid)""")


def _header(uid, row):
    from email import policy
    from email.parser import BytesHeaderParser

    raw = next(v for k, v in row.items() if k.startswith(b"BODY[HEADER.FIELDS"))
    msg = BytesHeaderParser(policy=policy.default).parsebytes(raw)

    def field(name):
        return str(msg.get(name, ""))[:1000]

    refs = re.findall(
        r"<[^<>\s]+>",
        field("References") or field("In-Reply-To") or field("Message-ID"),
    )
    return (
        uid,
        refs[0] if refs else f"uid:{uid}",
        field("From"),
        field("Subject"),
        field("Date"),
        int(b"\\Seen" not in row[b"FLAGS"]),
    )


def _sequence(client, start, end):
    if end < start:
        return []
    client.use_uid = False
    try:
        data = client.fetch(f"{start}:{end}", ["UID"])
        return sorted(r[b"UID"] for r in data.values())
    finally:
        client.use_uid = True


def sync(account, older=False):
    key = identity(account)
    setup()
    with mailbox(account) as (client, info):
        guard = sync_lock(account)
        if not guard.acquire(blocking=False):
            raise MailError("后台正在更新索引，请稍后重试。")
        try:
            return sync_selected(key, client, info, older)
        finally:
            guard.release()


sync_gate = BoundedSemaphore(1)
_background_locks = {}


def sync_lock(account):
    # Only explicitly watched accounts get independent locks, bounded at launch.
    return _background_locks.get(account, sync_gate)


def configure_background(accounts):
    _background_locks.update({name: BoundedSemaphore(1) for name in accounts})



def sync_selected(key, client, info, older=False):
    if not info.get(b"UIDVALIDITY"):
        raise MailError("服务器未返回有效的 UIDVALIDITY。")
    generation = int(info[b"UIDVALIDITY"])
    total = int(info[b"EXISTS"])
    with transaction() as db:
        high_row = db.execute(
            "SELECT high FROM inbox_state WHERE account=? AND generation=?",
            (key, generation),
        ).fetchone()
        high = high_row[0] if high_row else 0
        low_row = db.execute(
            "SELECT min(uid) FROM inbox_headers WHERE account=? AND generation=?",
            (key, generation),
        ).fetchone()
        low = low_row[0]
    if older and low:
        # Locate the closest remaining sequence number, even after expunges.
        found = client.fetch([low], ["UID"]).get(low)
        if found:
            end = int(found[b"SEQ"]) - 1
            uids = _sequence(client, max(1, end - PAGE + 1), end)
        else:
            uids = (
                sorted(client.search(["UID", f"1:{low - 1}"]))[-PAGE:]
                if low > 1
                else []
            )
    elif not high:
        uids = _sequence(client, max(1, total - PAGE + 1), total)
    else:
        # '*' may resolve to the last old UID. Never regress the cursor.
        uids = sorted(u for u in client.search(["UID", f"{high + 1}:*"]) if u > high)[
            :PAGE
        ]
    batch = (
        client.fetch(
            uids,
            [
                "FLAGS",
                "BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID REFERENCES IN-REPLY-TO)]<0.16384>",
            ],
        )
        if uids
        else {}
    )
    # Missing literals, partial responses and disconnects never advance state.
    rows = [(key, generation, *_header(uid, batch[uid])) for uid in uids]
    flags = {}
    if high and not older:
        with transaction() as db:
            recent = [
                r[0]
                for r in db.execute(
                    """SELECT uid FROM inbox_headers WHERE account=?
                AND generation=? ORDER BY uid DESC LIMIT ?""",
                    (key, generation, PAGE),
                )
            ]
        if recent:
            flags = client.fetch(recent, ["FLAGS"])
    with transaction() as db:
        if rows:
            db.executemany(
                """INSERT INTO inbox_headers
                (account,generation,uid,thread,sender,subject,stamp,unread) VALUES (?,?,?,?,?,?,?,?)
                ON CONFLICT(account,generation,uid) DO UPDATE SET unread=excluded.unread""",
                rows,
            )
        for uid, row in flags.items():
            if b"FLAGS" in row:
                db.execute(
                    """UPDATE inbox_headers SET unread=? WHERE account=? AND generation=?
                    AND uid=? AND unread<>?""",
                    (
                        int(b"\\Seen" not in row[b"FLAGS"]),
                        key,
                        generation,
                        uid,
                        int(b"\\Seen" not in row[b"FLAGS"]),
                    ),
                )
        new_high = max([high, *uids])
        if high != new_high or not high:
            db.execute(
                """INSERT INTO inbox_state VALUES (?,?,?) ON CONFLICT(account)
                DO UPDATE SET generation=excluded.generation,high=excluded.high""",
                (key, generation, new_high),
            )
    return {"received": len(rows), "high": new_high, "more_possible": len(rows) == PAGE}


CURRENT = """ FROM inbox_headers h JOIN inbox_state s USING(account,generation) WHERE h.account=? """
COLUMNS = (
    "h.id,h.uid,h.subject,h.sender,h.stamp,coalesce(h.local_unread,h.unread) AS unread"
)


def search(account, query="", before=0, unread=False):
    setup()
    key = identity(account)
    sql = "SELECT " + COLUMNS + CURRENT
    values = [key]
    if query:
        sql += " AND instr(lower(h.sender||' '||h.subject),lower(?))"
        values.append(query[:200])
    if before:
        sql += " AND uid<?"
        values.append(before)
    if unread:
        sql += " AND coalesce(h.local_unread,h.unread)=1"
    with transaction() as db:
        if agent_read.get() and not has_table(db, "inbox_headers"):
            return []
        return [
            dict(r)
            for r in db.execute(sql + " ORDER BY uid DESC LIMIT 50", tuple(values))
        ]


def message(account, item):
    setup()
    with transaction() as db:
        if agent_read.get() and not has_table(db, "inbox_headers"):
            raise MailError("此邮件不在当前索引，请刷新收件箱。")
        row = db.execute(
            "SELECT h.*" + CURRENT + " AND h.id=?", (identity(account), item)
        ).fetchone()
        if not row:
            raise MailError("此邮件不在当前索引，请刷新收件箱。")
        return dict(row)


def reply_candidate(account, item):
    """A received From header is untrusted. Only suggest a unique local match."""
    from email.utils import getaddresses
    from sqlite3 import OperationalError

    row = message(account, item)
    addresses = getaddresses([row["sender"]])
    if len(addresses) != 1 or "@" not in addresses[0][1]:
        return None
    address = addresses[0][1]
    try:
        with transaction() as db:
            matches = db.execute(
                """SELECT r.draft_id,r.company_id,c.standard_company_name AS company,
                          r.subject,r.recipient_email,c.status,c.is_blacklisted
                   FROM activity_records r
                   JOIN companies c ON c.company_id=r.company_id
                   JOIN email_drafts d ON d.draft_id=r.draft_id AND d.company_id=r.company_id
                   WHERE r.sender_email=? COLLATE NOCASE AND r.recipient_email=? COLLATE NOCASE
                     AND r.smtp_status='sent' AND d.status='sent'
                   ORDER BY r.sent_at DESC,r.activity_id DESC LIMIT 2""",
                (account, address),
            ).fetchall()
    except OperationalError:
        # Empty mailbox-only profiles and legacy databases do not have dispatch tables.
        return None
    if len(matches) != 1:
        return None
    return dict(matches[0])


def mark(account, item, unread):
    row = message(account, item)
    with transaction() as db:
        db.execute(
            "UPDATE inbox_headers SET local_unread=? WHERE id=?",
            (int(unread), row["id"]),
        )
    return {"id": item, "unread": unread}


def thread(account, item):
    row = message(account, item)
    with transaction() as db:
        return [
            dict(r)
            for r in db.execute(
                "SELECT "
                + COLUMNS
                + CURRENT
                + " AND thread=? ORDER BY uid DESC LIMIT 50",
                (row["account"], row["thread"]),
            )
        ]


def _string(value):
    return (
        value.decode("utf8", "replace")
        if isinstance(value, bytes)
        else str(value or "")
    )


def _params(values):
    values = values or ()
    return {_string(k).lower(): _string(v) for k, v in zip(values[::2], values[1::2])}


def parts(tree, prefix=""):
    if isinstance(tree[0], list):
        for number, child in enumerate(tree[0], 1):
            yield from parts(child, f"{prefix}{number}.")
        return
    mime = "/".join(_string(x).lower() for x in tree[:2])
    params = _params(tree[2])
    disposition = next(
        (
            x
            for x in tree[7:]
            if isinstance(x, tuple)
            and x
            and _string(x[0]).lower() in ("attachment", "inline")
        ),
        None,
    )
    name = (
        _params(disposition[1]).get("filename") if disposition else None
    ) or params.get("name")
    is_file = bool(
        name
        or (disposition and _string(disposition[0]).lower() == "attachment")
        or mime not in ("text/plain", "text/html")
    )
    yield dict(
        section=prefix.rstrip(".") or "1",
        name=(name or "attachment")[:200],
        mime=mime,
        encoding=_string(tree[5]),
        charset=params.get("charset", "utf-8"),
        size=int(tree[6]),
        file=is_file,
    )


def read(account, item, section=None):
    row = message(account, item)
    with mailbox(account) as (client, info):
        if row["generation"] != info[b"UIDVALIDITY"]:
            raise MailError("邮箱标识已变化，请先刷新。")
        uid = row["uid"]
        tree = client.fetch([uid], ["BODYSTRUCTURE"]).get(uid, {}).get(b"BODYSTRUCTURE")
        if not tree:
            raise MailError("服务器未返回邮件结构，邮件可能已移走。")
        items = list(parts(tree))
        files = [p for p in items if p["file"]]
        if section is not None:
            part = next((p for p in files if p["section"] == section), None)
            if not part or part["size"] > MAX_FILE:
                raise MailError("附件不存在或超过 12 MiB 传输上限。")
        else:
            part = next(
                (
                    p
                    for mime in ("text/plain", "text/html")
                    for p in items
                    if not p["file"] and p["mime"] == mime
                ),
                None,
            )
            if not part:
                return {"text": "（无文本正文）", "files": files}
        limit = MAX_FILE if section else MAX_TEXT
        field = f"BODY.PEEK[{part['section']}]<0.{limit}>"
        data = client.fetch([uid], [field])[uid]
        raw = next(v for k, v in data.items() if k.startswith(b"BODY["))
        if len(raw) < min(limit, part["size"]) or len(raw) > limit:
            raise MailError("邮件内容不完整，请重试。")
        from email.message import EmailMessage

        msg = EmailMessage()
        msg["Content-Transfer-Encoding"] = part["encoding"]
        msg.set_payload(raw)
        body = msg.get_payload(decode=True)
        if section:
            return part["name"], body
        try:
            text = body.decode(part["charset"], "replace")
        except (LookupError, ValueError):
            text = body.decode("utf8", "replace")
        if part["mime"] == "text/html":
            from html.parser import HTMLParser

            class _Text(HTMLParser):
                def __init__(self):
                    super().__init__()
                    self.data = []

                def handle_data(self, data):
                    self.data.append(data)

            parsed = _Text()
            parsed.feed(text)
            text = "\n".join(parsed.data)
        return {"text": text, "files": files, "truncated": part["size"] > limit}
