import base64
import hashlib
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

if not __debug__:
    raise RuntimeError("Assertions must be enabled")
BENCHMARKS = Path(__file__).resolve().parents[1]
DIR = Path.cwd().resolve().parent
PAY = DIR / "payload/Contents/Resources"
PROGRAM = PAY / "program"
ART = BENCHMARKS / "results/onboarding/webkit-home.png"
IMAGE = ART.read_bytes()
DIGEST = hashlib.sha256(IMAGE).hexdigest()
SEED = 61051000
BEGIN = datetime(2027, 1, 4, 9, 29, tzinfo=timezone.utc)


def company(i):
    return f"Fieldcraft {i:04d}"


def email(i):
    return f"alex{i:04d}@dealer{i:04d}.example.com"


def sender(i):
    return f"outreach{i}@lab.example.com"


def segment(i):
    return ["sports grounds", "municipal parks", "golf courses", "school campuses", "community gardens"][
        i % 5
    ]


def role(i):
    return ["operations", "sales", "procurement", "service", "maintenance", "equipment", "training"][
        (i // 5) % 7
    ]


def person(i):
    return ["Alex", "Jordan", "Robin", "Taylor", "Jamie", "Chris", "Sam", "Avery"][i % 8]


def expect(i):
    return f"At {company(i)}, your {role(i)} team works with {segment(i)}, where finding time to mow between bookings can be tricky."


intro = "At {{ company }}, your {{ position }} team works with {{ company_type }}, where finding time to mow between bookings can be tricky."
paragraphs = [
    "Hello {{ first_name }},",
    intro,
    "Could your customers use an autonomous mower for those shorter gaps? A site trial would show how much ground it covers, how it handles edges and where an operator still needs to step in.",
    "We can bring a demonstration unit and compare results with your usual weekly routine. Your team could then decide whether a longer test would be useful.",
    "Would you have fifteen minutes next week to choose a suitable site?",
    "Best wishes, Morgan",
]
text = "\n\n".join(paragraphs)
html = (
    "".join("<p>" + s + "</p>" for s in paragraphs[:-1])
    + '<img width="480" alt="Simulation" src="data:image/png;base64,'
    + base64.b64encode(IMAGE).decode("ascii")
    + '"><p>'
    + paragraphs[-1]
    + "</p>"
)


def init():
    sys.path[:0] = [str(PROGRAM), str(PAY / "packages")]
    root = Path.cwd()
    assert Path(os.environ["WORKBENCH_DATA_DIR"]).resolve() == root / "data" and not (root / "data").exists()

    def block(event, args):
        if event in ("socket.connect", "socket.sendto", "socket.getaddrinfo"):
            raise RuntimeError("seed offline")

    sys.addaudithook(block)
    from sqlalchemy import insert
    from sqlmodel import Session

    from app.db import create_db_and_tables, engine
    from app.models import (
        Company,
        Contact,
        EmailTemplate,
        SenderAccount,
        Suppression,
        TemplateRotationPolicy,
    )
    from app.seed import seed_defaults
    from app.services.app_settings import set_app_setting
    from app.services.sender_windows import parse_sender_windows_text
    from app.services.signatures import save_signature_config

    create_db_and_tables()
    seed_defaults()
    with Session(engine) as s:
        t = s.get(EmailTemplate, 1)
        t.name = "First Touch - Distributor"
        t.body_html = html
        t.body_text = text
        t.subject = "A site trial for {{ company }}"
        s.add(t)
        s.add(TemplateRotationPolicy(template_id=1, scope="general", priority=1))
        for i in range(3, 68):
            s.add(
                EmailTemplate(
                    id=i,
                    name="Historical " + str(i),
                    subject="Archived",
                    body_html="<p>Archive</p>",
                    is_active=False,
                )
            )
        for i in range(1, 5):
            s.add(
                SenderAccount(
                    id=i,
                    name=f"Lab {i}",
                    email=sender(i),
                    smtp_host="mock.invalid",
                    smtp_port=465,
                    smtp_username=sender(i),
                    password_env="LAB_PLACEHOLDER",
                    send_timezone="Europe/London",
                    send_windows_json=parse_sender_windows_text("09:30-11:30,14:00-16:30"),
                    daily_limit=30,
                    random_delay_min_seconds=180,
                    random_delay_max_seconds=600,
                )
            )
        s.commit()
        save_signature_config(s, dict(enabled=False))
        set_app_setting(s, "queue_paused", "true")
        ctab = Company.__table__
        s.connection().execute(
            insert(ctab),
            [
                dict(
                    company_id=str(i),
                    domain=email(i).split("@")[1],
                    standard_company_name=company(i),
                    rating="B",
                    raw_json="{}",
                    country="United Kingdom",
                    company_type=segment(i),
                    customer_library="dealer",
                    is_blacklisted=1001 <= i <= 1933,
                    contact_count=1,
                )
                for i in range(1, 7804)
            ],
        )
        vals = []
        for k in range(1, 17219):
            i = (k - 1) % 7803 + 1
            vals.append(
                dict(
                    contact_id=k,
                    company_id=str(i),
                    domain=email(i).split("@")[1],
                    raw_json="{}",
                    contact_name=person(i) + " Finch",
                    first_name=person(i),
                    contact_position=role(i),
                    primary_email=email(k) if k <= 10875 else None,
                    is_primary=k <= 7803,
                    contact_status="active" if k <= 17199 else "historical_only",
                )
            )
        s.connection().execute(insert(Contact.__table__), vals)
        s.connection().execute(
            insert(Suppression.__table__),
            [dict(email=email(i), reason="unsubscribed") for i in range(1934, 4091)],
        )
        s.commit()
    db = sqlite3.connect(root / "data/workbench.db")
    db.execute("pragma foreign_keys=on")

    def series(n, query):
        db.execute(
            "with recursive x(k) as (values(1) union all select k+1 from x where k<" + str(n) + ") " + query
        )

    series(
        14363,
        """insert into email_drafts(draft_id,company_id,contact_id,template_id,sender_account_id,subject,body_html,status,follow_up_step,tracking_id,created_at,updated_at,sent_at)
    select k,cast(4091+(k-1)%3713 as text),4091+(k-1)%3713,1,1+(k%4),'Old message','',case when k<=13573 then 'sent' when k<=13717 then 'pending_review' when k<=13950 then 'draft' else 'cancelled' end,0,'prior'||k,'2026-11-15 10:00:00','2026-11-15 10:00:00',case when k<=13573 then '2026-11-15 10:00:00' end from x""",
    )
    series(
        13689,
        """insert into activity_records(activity_id,company_id,domain,row_index,activity_key,activity_type,sent_at,source_system,source_record_id,sender_email,recipient_email,recipient_domain,subject,smtp_status,raw_json,contact_id,draft_id,template_id,sender_account_id)
    select k,c.company_id,c.domain,k,'past'||k,'email_sent','2026-11-15 10:00:00','synthetic',cast(k as text),'outreach'||(1+(k%4))||'@lab.example.com',c.primary_email,c.domain,'Old message',case when k<=13681 then 'sent' else 'bounced' end,'{}',c.contact_id,case when k<=13573 then k end,1,1+k%4 from x join contacts c on c.contact_id=4091+(k-1)%3713""",
    )
    series(
        128682,
        """insert into email_events(event_id,draft_id,event_type,occurred_at) select k,1+(k%14363),'archive','2026-11-15 10:00:00' from x""",
    )
    db.commit()
    assert db.execute("pragma foreign_key_check").fetchone() is None
    print(
        {
            t: db.execute("select count(*) from " + t).fetchone()[0]
            for t in (
                "companies",
                "contacts",
                "activity_records",
                "email_drafts",
                "email_events",
                "suppressions",
                "email_templates",
                "sender_accounts",
            )
        },
        len(IMAGE),
        DIGEST,
    )
    db.close()


if __name__ == "__main__":
    init()
