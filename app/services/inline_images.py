"""SQLite-local, immutable image bytes. Only the active message is expanded."""
import base64
import hashlib
import re
import sqlite3

PREFIX = "wb-inline:"
# One grammar for storage, previews and MIME. Match src, not data-src.
IMAGE = re.compile(
    r"""(?P<before><img\b[^>]*?\ssrc\s*=\s*(?P<quote>["']))"""
    r"""(?P<url>(?:data:image/|wb-inline:)[^"']*)(?P=quote)""", re.I
)
DATA = re.compile(r"data:image/(png|jpe?g|gif|webp);base64,(.*)", re.I | re.S)
REF = re.compile(r"wb-inline:(png|jpeg|gif|webp):([0-9a-f]{64})")


def _decode(url, lookup):
    ref = REF.fullmatch(url)
    if ref:
        if lookup is None:
            raise ValueError("Reserved draft image reference.")
        kind, key = ref.groups()
        blob = lookup(key)
        if not isinstance(blob, bytes) or hashlib.sha256(blob).hexdigest() != key:
            raise ValueError("Missing or changed inline image. Regenerate the draft.")
        return kind, blob
    raw = DATA.fullmatch(url)
    if not raw:
        raise ValueError("Unsupported inline image. Use base64 PNG, JPEG, GIF or WebP.")
    kind = raw[1].lower().replace("jpg", "jpeg")
    try:
        blob = base64.b64decode("".join(raw[2].split()), validate=True)
    except ValueError as exc:
        raise ValueError("Invalid inline image encoding.") from exc
    magic = {"png": b"\x89PNG\r\n\x1a\n", "jpeg": b"\xff\xd8\xff", "gif": b"GIF", "webp": b"RIFF"}
    if not blob.startswith(magic[kind]) or (kind == "webp" and blob[8:12] != b"WEBP"):
        raise ValueError("Inline image does not match its media type.")
    return kind, blob


def transform(html, replace, lookup=None):
    def visit(m):
        kind, blob = _decode(m["url"], lookup)
        return m["before"] + replace(kind, blob) + m["quote"]
    return IMAGE.sub(visit, html)


def _writer(db):
    # Serialize a lookup + reference write with mark/sweep, even in SQLite
    # legacy transaction mode where a SELECT does not start a transaction.
    if not db.connection.driver_connection.in_transaction:
        db.exec_driver_sql("BEGIN IMMEDIATE")


def compact(session, html):
    if PREFIX in html.lower():
        raise ValueError("Reserved draft image reference.")
    if 'data:image/' not in html.lower():
        return html
    db = session.connection()
    _writer(db)

    def store(kind, blob):
        key = hashlib.sha256(blob).hexdigest()
        if not db.exec_driver_sql("SELECT 1 FROM draft_images WHERE digest=?", (key,)).first():
            db.exec_driver_sql("INSERT INTO draft_images(digest,payload) VALUES (?,?) ON CONFLICT(digest) DO NOTHING",
                               (key, blob))
        return f"{PREFIX}{kind}:{key}"
    return transform(html, store)


def reader(db):
    def lookup(key):
        sql = "SELECT payload FROM draft_images WHERE digest=?"
        try:
            row = db.execute(sql, (key,)).fetchone() if isinstance(db, sqlite3.Connection) else (
                db.exec_driver_sql(sql, (key,)).first())
        except sqlite3.OperationalError as exc:
            raise ValueError("Inline image store unavailable.") from exc
        return row[0] if row else None
    return lookup


def expand(html, db):
    if not html or PREFIX not in html:
        return html
    return transform(html, lambda kind, blob: f"data:image/{kind};base64," +
                     base64.b64encode(blob).decode("ascii"), reader(db))


def prune(session):
    """Run at a queue drain or bulk deletion, inside the writer transaction."""
    session.flush()
    db = session.connection()
    _writer(db)
    keys = {row[0] for row in db.exec_driver_sql("SELECT digest FROM draft_images")}
    if not keys:
        return
    for html, in db.exec_driver_sql("SELECT body_html FROM email_drafts WHERE instr(body_html,'wb-inline:')>0"):
        keys.difference_update(m[2] for m in REF.finditer(html))
        if not keys:
            return
    db.exec_driver_sql("DELETE FROM draft_images WHERE digest=?", [(k,) for k in keys])
