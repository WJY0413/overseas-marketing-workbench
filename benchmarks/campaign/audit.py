"""Independent read-only comparison against the intended recipients. No application imports."""

import collections
import csv
import hashlib
import json
import math
import re
import sqlite3
from datetime import datetime, timezone
from email import policy
from email.parser import BytesParser
from email.utils import parseaddr
from pathlib import Path
from zoneinfo import ZoneInfo

import fixture as f

home = Path.cwd()
assert home.parent == f.DIR
db = sqlite3.connect((home / "data/workbench.db").as_uri() + "?mode=ro", uri=True)
db.execute("pragma query_only=on")
db.row_factory = sqlite3.Row


def raw(name):
    return [json.loads(x) for x in (home / name).read_text().splitlines() if x.strip()]


def metric(values):
    v = sorted(values)
    return dict(min=v[0], p50=v[math.ceil(0.5 * len(v)) - 1], p95=v[math.ceil(0.95 * len(v)) - 1], max=v[-1])


def sha(data):
    return hashlib.sha256(data).hexdigest()


def local(stamp):
    dt = datetime.fromisoformat(stamp)
    if not dt.tzinfo:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(ZoneInfo("Europe/London"))


def in_window(dt):
    hm = dt.strftime("%H:%M:%S.%f")
    return "09:30" <= hm <= "11:30:00.000000" or "14:00" <= hm <= "16:30:00.000000"


def process():
    assert any(event["event"] == "verified" for event in raw("events.jsonl"))
    sink = raw("sink.jsonl")
    roster = json.loads((home / "roster.json").read_text())
    roster_ids = {x[2]: x for x in roster}
    position = {x[2]: i for i, x in enumerate(roster, 1)}
    original = {f.email(i): i for i in range(1, 1001)}
    assert set(original) == set(roster_ids) and len(roster) == 1000
    actual = list(
        db.execute(
            """select a.draft_id,a.activity_id,a.company_id,a.contact_id,a.sender_email,a.recipient_email,a.subject,a.smtp_status,a.sent_at,a.sender_account_id,d.status,d.contact_id draft_contact,d.sender_account_id draft_sender from activity_records a join email_drafts d on d.draft_id=a.draft_id where a.activity_id>13689 order by a.activity_id"""
        )
    )
    assert len(sink) == len(actual) == len(list((home / "wire").glob("*.eml"))) == 1000
    retries = collections.Counter(
        dict(
            db.execute(
                "select draft_id,count(*) from email_events where event_id>128682 and event_type='sender_interval_tail_deferred' group by draft_id"
            )
        )
    )
    assert db.execute(
        "select count(*),count(distinct draft_id) from email_events where event_id>128682 and event_type='send_attempt_started'"
    ).fetchone()[:] == (1000, 1000)
    seen = set()
    audit = []
    phrases = set()
    day = collections.Counter()
    per = collections.Counter()
    perday = collections.Counter()
    stamps = []
    scheduled = []
    prev = None
    for k, (envelope, row) in enumerate(zip(sink, actual), 1):
        data = (home / "wire" / f"{k:04d}.eml").read_bytes()
        msg = BytesParser(policy=policy.default).parsebytes(data)
        assert not any(p.defects for p in msg.walk())
        to = str(msg["To"])
        assert len(msg.get_all("To")) == 1 and msg.get("Cc") is None and msg.get("Bcc") is None
        assert to in original and to not in seen and to == envelope["to"] == row["recipient_email"]
        seen.add(to)
        i = original[to]
        did, cid, addr, sid, stamp, status, cc = roster_ids[to]
        assert status == "queued" and not cc and sid == 1 + (position[to] - 1) % 4
        assert i == cid == row["contact_id"] == row["draft_contact"] == int(row["company_id"])
        assert did == row["draft_id"] and row["status"] == row["smtp_status"] == "sent"
        assert sid == row["sender_account_id"] == row["draft_sender"]
        assert f.sender(sid) == envelope["sender"] == parseaddr(str(msg["From"]))[1] == row["sender_email"]
        assert str(msg["Subject"]) == row["subject"] == "A site trial for " + f.company(i)
        alt = msg.get_body(preferencelist=("plain",)).get_content().strip()
        rich = msg.get_body(preferencelist=("html",)).get_content()
        assert "{{" not in rich + alt and "}}" not in rich + alt
        assert alt.startswith(f"Hello {f.person(i)},") and f"Hello {f.person(i)}," in rich
        opening = f.expect(i)
        assert rich.count(opening) == alt.count(opening) == 1
        assert re.findall(r"Fieldcraft \d+", rich) == [f.company(i)] and re.findall(
            r"Fieldcraft \d+", alt
        ) == [f.company(i)]
        phrases.add(opening)
        words = len(alt.split())
        assert 90 <= words <= 110
        assert " ".join(re.sub("<[^>]*>", " ", rich).split()) == " ".join(alt.split())
        imgs = [part for part in msg.walk() if part.get_content_maintype() == "image"]
        assert len(imgs) == 1 and imgs[0].get_content_type() == "image/png"
        im = imgs[0]
        assert im.get_content_disposition() == "inline" and im["Content-ID"]
        cidval = str(im["Content-ID"]).strip("<>")
        assert re.findall('<img[^>]*?src="([^"]+)"', rich) == ["cid:" + cidval]
        assert sha(im.get_payload(decode=True)) == f.DIGEST
        s = local(stamp)
        a = local(envelope["time"])
        assert a == local(row["sent_at"]) and in_window(a) and in_window(s) and a >= s
        assert prev is None or (a - prev).total_seconds() >= 180
        per[sid] += 1
        day[str(a.date())] += 1
        perday[str(a.date()), sid] += 1
        stamps.append(a)
        scheduled.append(s)
        audit.append(
            dict(
                sequence=k,
                planned_sequence=position[to],
                draft_id=did,
                contact_id=cid,
                mailbox=sid,
                recipient=to,
                opening=opening,
                words=words,
                images=1,
                png_bytes=len(im.get_payload(decode=True)),
                png_sha256=f.DIGEST,
                eml_bytes=len(data),
                eml_sha256=sha(data),
                scheduled_london=s.isoformat(),
                mock_accepted_london=a.isoformat(),
                delay_s=int((a - s).total_seconds()),
                deferrals=retries[did],
                same_sender_as_previous=int(prev is not None and sid == audit[-1]["mailbox"]),
                status="verified",
            )
        )
        prev = a
    assert set(original) == seen and len(phrases) == 1000 and max(perday.values()) <= 30
    assert not list(db.execute("pragma foreign_key_check"))
    assert db.execute("pragma integrity_check").fetchone()[0] == "ok"
    assert not db.execute("select 1 from email_drafts where draft_id>14363 and status!='sent'").fetchone()
    assert not db.execute(
        "select 1 from activity_records a join suppressions s on a.recipient_email=s.email where a.activity_id>13689"
    ).fetchone()
    assert not db.execute(
        "select 1 from activity_records a join companies c using(company_id) where a.activity_id>13689 and c.is_blacklisted"
    ).fetchone()
    assert (home / "service.log").read_text().count("DENIED") == 0

    def info(ts):
        return dict(
            first=min(ts).isoformat(),
            last=max(ts).isoformat(),
            days=len({d.date() for d in ts}),
            calendar_days=(max(ts).date() - min(ts).date()).days + 1,
            span_s=(max(ts) - min(ts)).total_seconds(),
        )

    roll = collections.Counter(str(s.date()) for s in scheduled)
    report = dict(
        total=len(audit),
        senders=per,
        unique_to=len(seen),
        unique_openings=len(phrases),
        words=metric([x["words"] for x in audit]),
        png_bytes=len(f.IMAGE),
        png_sha256=f.DIGEST,
        eml_bytes=metric([x["eml_bytes"] for x in audit]),
        total_eml_bytes=sum(x["eml_bytes"] for x in audit),
        scheduled=info(scheduled),
        delivered_to_mock=info(stamps),
        daily=day,
        daily_plan=roll,
        peak_per_sender_day=max(perday.values()),
        reordered=sum(x["sequence"] != x["planned_sequence"] for x in audit),
        consecutive_same_sender=sum(x["same_sender_as_previous"] for x in audit),
        diff_strict_abcd=sum(x["mailbox"] != 1 + (x["sequence"] - 1) % 4 for x in audit),
        delayed=sum(x["delay_s"] > 0 for x in audit),
        delay_s=metric([x["delay_s"] for x in audit]),
        events=dict(
            db.execute(
                "select event_type,count(*) from email_events where event_id>128682 group by event_type"
            )
        ),
        duplicate=0,
        missing=0,
        failed_audits=0,
        external=0,
    )
    report.update(
        deferred_msgs=len(retries),
        deferrals=sum(retries.values()),
        max_deferrals=max(retries.values(), default=0),
        repeat_deferred=sum(n > 1 for n in retries.values()),
        delayed_over_24h=sum(x["delay_s"] >= 86400 for x in audit),
        longest_delay=max(audit, key=lambda r: r["delay_s"])["contact_id"],
        delay_for_late_s=metric([x["delay_s"] for x in audit if x["delay_s"]]) if retries else None,
        b2=next(
            {k: r[k] for k in ("sequence", "scheduled_london", "mock_accepted_london", "deferrals")}
            for r in audit
            if r["contact_id"] == 2
        ),
        initial_sequence=[r["mailbox"] for r in audit[:12]],
    )
    with open("mail-check.csv", "w", newline="", encoding="utf-8-sig") as file:
        w = csv.DictWriter(file, fieldnames=audit[0].keys())
        w.writeheader()
        w.writerows(audit)
    with open("days.csv", "w", newline="", encoding="utf-8-sig") as file:
        w = csv.writer(file)
        w.writerow(["London date", "planned", "mock accepted", "A", "B", "C", "D"])
        for d in sorted(set(roll) | set(day)):
            w.writerow([d, roll[d], day[d]] + [perday[d, s] for s in (1, 2, 3, 4)])
    Path("audit.json").write_text(json.dumps(report, indent=2))
    print({k: v for k, v in report.items() if k not in ("daily", "daily_plan")})


if __name__ == "__main__":
    process()
