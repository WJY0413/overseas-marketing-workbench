"""Native packaged HTTP flow. Isolated test users and in-process providers only."""
import json
import os
import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from urllib.parse import urlencode

from scripts.test_native610 import Payload, login, request
from scripts.test_setup610 import IN, OUT

BOOT = r"""
import sys, socket, os, smtplib, json
from pathlib import Path
sys.path[:0] = sys.argv[1:3]
import native_host
root = Path(sys.argv[3])
def deny(event,args):
    if event in ('socket.connect','socket.getaddrinfo','socket.gethostbyname','socket.sendto',
                 'smtplib.connect','subprocess.Popen'):
        raise PermissionError(event)
sys.addaudithook(deny)
import imapclient
class Mailbox:
    def __init__(self, host, *, port, ssl, ssl_context, timeout):
        assert host=='imap.example.test' and port==993 and ssl and ssl_context.check_hostname
        self.a,self.b = socket.socketpair()
    def __enter__(self): return self
    def __exit__(self,*args):
        self.a.close()
        self.b.close()
    def login(self, user, secret):
        assert secret=='synthetic-IMAP'
        self.user = user
    def has_capability(self, name): return name=='IDLE'
    def select_folder(self, folder, readonly):
        assert readonly and folder=='INBOX'
        return {b'UIDVALIDITY':42,b'EXISTS':int((root/self.user).exists())}
    def search(self, args): return []
    def fetch(self, ids, attrs):
        if isinstance(ids,str): return {1:{b'UID':1}}
        if attrs==['FLAGS']: return {1:{b'FLAGS':()}}
        if attrs==['BODYSTRUCTURE']:
            return {1:{b'BODYSTRUCTURE':(b'TEXT',b'PLAIN',None,None,None,b'7BIT',10,1)}}
        if attrs[0].startswith('BODY.PEEK'):
            return {1:{b'BODY[1]':b'Interested in a call'}}
        sender=(root/self.user).read_text()
        raw=f'From: {sender}\r\nSubject: Response to {self.user}\r\n\r\n'.encode()
        return {1:{b'FLAGS':(), b'BODY[HEADER.FIELDS]':raw}}
    def socket(self): return self.a
    def idle(self): pass
    def idle_done(self): return []
imapclient.IMAPClient = Mailbox
"""
RUN = "\nnative_host.run(root)\n"


class Daily(unittest.TestCase):
    def setUp(self):
        td = self.enterContext(TemporaryDirectory(dir="/tmp"))
        self.root = Path(td) / "synthetic"
        self.data = self.root / "data"
        if "WB_TEST_RELEASE_PAYLOAD" in os.environ:
            dest = Path(os.environ["WB_TEST_RELEASE_PAYLOAD"])
        else:
            from scripts.build_native import stage
            dest = Path(td) / "staged"
            stage(dest, resources_only=True)
        self.payload = Payload(dest)

    def session(self, extra=""):
        p = self.payload
        return p.session(self.root, ["-c", BOOT+extra+RUN, p.program, p.resources/"packages", self.root])

    def connect(self, h):
        self.h = h
        self.cookie = login(h)
        self.headers = self.cookie | {"Origin": f"http://127.0.0.1:{h['port']}",
                                      "Content-Type": "application/x-www-form-urlencoded"}

    def get(self, path):
        status, _, page = request(self.h, path, self.cookie)
        self.assertEqual(status, 200, path)
        return page.decode()

    def post(self, path, form, code=303):
        status, headers, page = request(self.h, path, self.headers, body=urlencode(form,doseq=True))
        self.assertEqual(status, code, (path, headers.get('location'), page[:160]))
        return page if code==200 else headers.get('location')

    def configure(self):
        with self.session() as h:
            self.assertTrue(h["welcome"])
            self.connect(h)
            self.assertIn("下次启动时自动连接",self.get("/welcome?step=receive"))
            for i in range(1,5):
                name = f"outreach{i}@lab.example.com"
                self.post("/welcome",IN | dict(email=name,background="yes"))
                self.post("/welcome",OUT | dict(email=name,daily=30))
            self.post("/welcome",IN | dict(background="yes"),422)
            self.post("/welcome",dict(action="finish",dest="inbox"))
            self.assertIn("手动收件",self.get("/inbox"))

    def test_configure_four_restart_separate_mailboxes_disable_one(self):
        self.configure()
        names = [f"outreach{i}@lab.example.com" for i in range(1,5)]
        for i,name in enumerate(names):
            (self.root/name).write_text(f"client{i}@example.test")
        with self.session() as h:
            self.assertFalse(h["welcome"])
            self.connect(h)
            for i,name in enumerate(names):
                path = "/inbox?"+urlencode(dict(account=name))
                until = monotonic()+8
                while "后台收件已连接" not in self.get(path) and monotonic()<until:
                    sleep(.05)
                html = self.get(path)
                self.assertIn("后台收件已连接",html)
                self.assertIn(f"client{i}@example.test",html)
                self.assertEqual(html.count("Response to "),1)
            self.post("/welcome",dict(action="background",account=names[0],enable="no"))
            self.post("/welcome",dict(action="forget",account=names[0],confirm="yes"),422)
        with self.session() as h:
            self.connect(h)
            self.assertIn("手动收件",self.get("/inbox"))
            self.post("/welcome",dict(action="forget",account=names[0],confirm="yes"))
            self.assertNotIn(names[0],self.get("/inbox"))

    @unittest.skipUnless(os.getenv("WB_PREVIEW_PAYLOAD"), "requires staged 6.20 reference")
    def test_offline_upgrade(self):
        import hashlib
        import subprocess
        old=Payload(Path(os.environ["WB_PREVIEW_PAYLOAD"]))
        self.root=self.root.parent/"Workbench-6.1.0-Native-RC"
        self.data=self.root/"data"
        target=self.root.parent/"Workbench-6.3"
        db=self.data/"workbench.db"
        p=self.payload
        def migrate():
            return subprocess.run(p.flags+[p.host,"--import-preview",target],cwd=p.program,
                                  timeout=30,capture_output=True)
        with old.session(self.root) as h:
            self.connect(h)
            self.post("/welcome",OUT)
            self.get("/settings")
            self.assertNotEqual(migrate().returncode,0)
        with closing(sqlite3.connect(db)) as c:
            c.execute("update sender_accounts set is_active=1 where email=?", (OUT["email"],))
            c.commit()
            previous=c.execute("select count(*) from email_templates").fetchone()
        digest=hashlib.sha256(db.read_bytes()).hexdigest()
        result=migrate()
        self.assertEqual(result.returncode,0,result.stderr[-400:])
        self.assertEqual(hashlib.sha256(db.read_bytes()).hexdigest(),digest)
        self.assertNotEqual(migrate().returncode,0)
        self.root=target
        self.data=target/"data"
        self.assertFalse((self.data/".secret_key").exists())
        self.assertEqual(self.rows("select count(*) from sender_accounts where is_active=1 or smtp_password_encrypted is not null"),[(0,)])
        self.assertEqual(self.rows("select value from app_settings where key='queue_paused'"),[("true",)])
        self.assertEqual(self.rows("select count(*) from email_templates"),[previous])
        with self.session() as h:
            self.connect(h)
            self.assertIn("已导入预览版",self.get("/welcome"))
            self.assertIn(OUT["email"],self.get("/senders"))
            self.assertIn("演练模式",self.get("/settings"))

    def rows(self, sql):
        uri = (self.data/"workbench.db").as_uri()+"?mode=ro"
        with closing(sqlite3.connect(uri,uri=True)) as db:
            return db.execute(sql).fetchall()

    def test_daily_route(self):
        from collections import Counter
        self.configure()
        lab = Path(__file__).resolve().parents[1]/"benchmarks/campaign"
        with self.session("lab="+repr(str(lab))+"\n"+CAMPAIGN) as h:
            self.connect(h)
            self.assertIn("演练模式",self.get("/settings"))
            control = {"Origin":self.headers["Origin"],"X-Workbench-Control":h["control"]}
            self.assertEqual(request(h,"/native/mode/live",control,body="")[2],b"live")
            ids = list(range(1,1001))
            senders = [r[0] for r in self.rows("select sender_account_id from sender_accounts where email like 'outreach%@lab.example.com' order by email")]
            self.assertEqual(len(senders),4)
            self.get("/crm")
            self.get("/templates")
            self.post("/draft-prep/add-from-crm",dict(contact_ids=ids,crm_library="dealer"))
            for k in range(0,1000,50):
                result=json.loads(self.post("/drafts/generate-batch",dict(template_id=1,contact_ids=ids[k:k+50]),200))
                self.assertEqual(result["stats"]["auto_approved"],50,result)
            drafts=[r[0] for r in self.rows("select draft_id from email_drafts where status='approved' order by contact_id")]
            self.assertEqual(len(drafts),1000)
            print("CRM 1000 / 20 template batches / 1000 approved",flush=True)
            self.post("/send/start",dict(send_mode="rotate",sender_ids=senders,draft_ids=drafts))
            until=monotonic()+300
            while monotonic()<until:
                if self.rows("select count(*) from activity_records")[0][0]==1000:
                    break
                sleep(.3)
            self.assertEqual(self.rows("select status,count(*) from email_drafts group by status"),[("sent",1000)],
                             self.rows("select status,substr(error_message,1,120) from email_drafts where status!='sent' limit 3"))
            records = [json.loads(line) for line in (self.root/"sink").read_text().splitlines()]
            names=[f"outreach{i}@lab.example.com" for i in range(1,5)]
            self.assertEqual(Counter(addr for addr,i in records),Counter({a:250 for a in names}))
            self.assertEqual(sorted(i for a,i in records),ids)
            self.assertTrue(all(a==names[(i-1)%4] for a,i in records))
            print("SMTP sink 4 x 250 / 1000 distinct / personalized text + one PNG each",flush=True)
            self.get("/send-records")
        for i,name in enumerate(names,1):
            (self.root/name).write_text(f"alex{i:04d}@dealer{i:04d}.example.com")
        with self.session(LATER) as h:
            self.connect(h)
            self.assertIn("演练模式",self.get("/settings"))
            for i,name in enumerate(names):
                path="/inbox?"+urlencode(dict(account=name))
                until=monotonic()+8
                while "Response to " not in self.get(path) and monotonic()<until:
                    sleep(.04)
                item=self.rows("select id from inbox_headers where sender='alex%04d@dealer%04d.example.com'"%(i+1,i+1))[0][0]
                detail=self.get(path+"&item="+str(item))
                self.assertIn("Interested in a call",detail)
                self.assertIn("确认客户已回复",detail)
                form=dict(account=name,item=item,draft_id=drafts[i],confirm="yes")
                self.post("/inbox/confirm-reply",form | dict(account=names[(i+1)%4]))
                self.assertEqual(self.rows("select count(*) from companies where status='replied'")[0][0],i)
                self.post("/inbox/confirm-reply",form)
                self.post("/inbox/confirm-reply",form)
            self.assertEqual(self.rows("select count(*) from companies where status='replied'"),[(4,)])
            self.post("/followups/generate-batch",dict(template_id=8801,limit=1000,priorities="B"))
            self.assertEqual(self.rows("select status,count(*),min(contact_id) from email_drafts where follow_up_step>0 group by status"),
                             [("pending_review",996,5)])
            self.assertEqual(self.rows("select count(*) from activity_records"),[(1000,)])
            self.assertEqual(self.rows("pragma integrity_check"),[("ok",)])
            print("IMAP 4 replies / wrong account rejected / 4 stopped / 996 pending / no new delivery",flush=True)


LATER = """
original=native_host.serve
def later(*args):
    from app import time_utils
    from datetime import datetime,timezone
    time_utils.utc_now=lambda:datetime(2027,5,1,tzinfo=timezone.utc)
    original(*args)
native_host.serve=later
"""


CAMPAIGN = r"""
import random
from datetime import timedelta
from email.utils import parseaddr
sys.path.append(lab)
import fixture as f
clock=f.BEGIN
class Sink:
    def __init__(self,host,port,**kwargs):
        assert host=="smtp.example.test" and port==465 and kwargs["context"].check_hostname
    def __enter__(self): return self
    def __exit__(self,*args): return False
    def login(self,user,password):
        assert user in [f.sender(i) for i in range(1,5)] and password=="synthetic-SMTP"
        self.user=user
    def send_message(self,msg):
        assert not msg["Cc"] and not msg["Bcc"]
        assert parseaddr(str(msg["From"]))[1]==self.user
        addr=parseaddr(str(msg["To"]))[1]
        i=int(addr[4:8])
        assert addr==f.email(i)
        parts=list(msg.walk())
        assert [part.get_payload(decode=True) for part in parts if part.get_content_maintype()=="image"]==[f.IMAGE]
        plain=next(part.get_payload(decode=True).decode() for part in parts if part.get_content_type()=="text/plain")
        assert f.expect(i) in plain and 85<=len(plain.split())<=115
        with (root/"sink").open("a") as out: print(json.dumps([self.user,i]),file=out)
        return {}
smtplib.SMTP_SSL=Sink
original=native_host.serve
def seed(*args):
    from app import time_utils
    time_utils.utc_now=lambda:clock
    from app.services import power_awake,email_quality
    power_awake._is_supported=lambda:False
    email_quality._domain_accepts_mail=lambda domain:("valid","local MX mock")
    from app import scheduler
    from app.db import create_db_and_tables,engine
    from app.seed import seed_defaults
    from app.models import Company,Contact,EmailTemplate
    from app.services import queue
    from app.services.signatures import save_signature_config
    from sqlmodel import Session
    from sqlalchemy import insert
    create_db_and_tables()
    seed_defaults()
    with Session(engine) as db:
        t=db.get(EmailTemplate,1)
        t.name="First Touch - Distributor"
        t.subject="A site trial for {{ company }}"
        t.body_text=f.text
        t.body_html=f.html
        db.add(t)
        db.add(EmailTemplate(id=8801,name="Check in",subject="Checking in",template_type="follow_up",
                             body_text="Another time?",body_html="<p>Another time?</p>"))
        db.connection().execute(insert(Company.__table__),[
           dict(company_id=str(i),domain=f.email(i).split("@")[1],standard_company_name=f.company(i),
                rating="B",raw_json="{}",country="United Kingdom",company_type=f.segment(i),
                customer_library="dealer",contact_count=1) for i in range(1,1001)])
        db.connection().execute(insert(Contact.__table__),[
           dict(contact_id=i,company_id=str(i),domain=f.email(i).split("@")[1],raw_json="{}",
                contact_name=f.person(i)+" Finch",first_name=f.person(i),contact_position=f.role(i),
                primary_email=f.email(i),is_primary=True,contact_status="active") for i in range(1,1001)])
        db.commit()
        save_signature_config(db,dict(enabled=False))
    queue.random=random.Random(f.SEED)
    delay=scheduler._delay
    def advance(session):
        global clock
        seconds=delay(session)
        if seconds and seconds>0:
            clock+=timedelta(seconds=seconds)
            return 0
        return seconds
    scheduler._delay=advance
    original(*args)
native_host.serve=seed
"""
