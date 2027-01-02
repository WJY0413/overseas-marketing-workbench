"""Synthetic preview only, no user paths, with a hard child-process exit at publication."""
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from scripts.test_native610 import Payload, login, request
from scripts.test_release630 import BOOT

# Reuse the established mock SMTP and strict socket prevention in both hosts.
SEED = BOOT.replace("    serve(*args)", """
    from app.services.inline_images import compact
    from app.models import SendRecord
    import json
    with Session(engine) as db:
        for i, status in enumerate(["pending_review","approved","sent","failed"], 2):
            html = compact(db, '<p>Saved</p><img src="data:image/png;base64,iVBORw0KGgo=">')
            db.add(EmailDraft(id=i,contact_id=1,company_id="A",subject="History "+str(i),
                 body_text="Saved",body_html=html,status=status,sender_account_id=1,
                 attachment_paths=json.dumps([str(root.parent/"quote.pdf")])))
        db.flush()
        db.add(SendRecord(draft_id=4,contact_id=1,company_id="A",sender_account_id=1,
            sender_email="sender@example.test",recipient_email="recipient@example.test",
            subject="History 4",smtp_status="sent"))
        db.commit()
    serve(*args)""")
INTERRUPT = """
import os,sys
sys.path[:0] = sys.argv[1:3]
import native_host
def fault(event,args):
    if event=='open' and str(args[0]).endswith('/native-setup.json'):
        os._exit(77)
    if event in ('socket.connect','socket.getaddrinfo','socket.sendto','subprocess.Popen'):
        raise PermissionError(event)
sys.addaudithook(fault)
native_host.import_preview(native_host.Path(sys.argv[3]))
"""


class Upgrade(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory(dir="/tmp")))
        self.source=self.root/"Workbench-6.1.0-Native-RC"
        self.target=self.root/"Workbench-6.3"
        self.attachment=self.root/"quote.pdf"
        self.attachment.write_bytes(b"%PDF-1.4 synthetic fixture")
        self.old=Payload(Path(os.environ["WB_PREVIEW_PAYLOAD"]))
        self.new=Payload(Path(os.environ["WB_TEST_RELEASE_PAYLOAD"]))
        with self.session(self.old,self.source,SEED) as h:
            login(h)
        self.db=self.source/"data/workbench.db"
        self.out=self.target/"data/workbench.db"
        print("closed source",[(f.name,f.stat().st_size) for f in sorted(self.db.parent.glob("workbench.db*"))],flush=True)

    def session(self,p,root,script):
        return p.session(root,["-c",script,p.program,p.resources/"packages",root])

    def run_import(self, fault=False):
        p=self.new
        args=(["-c",INTERRUPT,p.program,p.resources/"packages"] if fault
              else [p.host,"--import-preview"])
        def digest():
            return {p.name:sha256(p.read_bytes()).digest() for p in (self.db,Path(str(self.db)+"-wal")) if p.is_file()}
        before=digest()
        result=subprocess.run(p.flags+args+[self.target],env={"PATH":"/usr/bin:/bin","HOME":str(self.root)},
                              capture_output=True,cwd=p.program,timeout=20)
        self.assertEqual(digest(),before)
        self.assertFalse((self.source/"sink").exists())
        self.error=result.stderr.decode().splitlines()[-1] if result.stderr else ""
        if self.error: print(self.error,flush=True)
        return result.returncode

    def verify(self):
        with closing(sqlite3.connect(self.out.as_uri()+"?mode=ro",uri=True)) as c:
            self.assertEqual(c.execute("pragma integrity_check").fetchall(),[("ok",)])
            self.assertEqual(c.execute("select status from email_drafts order by draft_id").fetchall(),
                    [(v,) for v in ("pending_review","pending_review","pending_review","sent","failed")])
            self.assertEqual(c.execute("select draft_id,smtp_status from activity_records").fetchall(),[(4,"sent")])
            self.assertEqual(c.execute("select value from app_settings where key='queue_paused'").fetchone(),("true",))
            self.assertEqual(c.execute("select count(*) from sender_accounts where is_active=1 or password_env is not null or smtp_password_encrypted is not null").fetchone(),(0,))
            blob=b"\x89PNG\r\n\x1a\n"
            self.assertEqual(c.execute("select payload from draft_images").fetchall(),[(blob,)])
            for i,title,html,paths in c.execute("select draft_id,subject,body_html,attachment_paths from email_drafts where draft_id>1"):
                self.assertEqual(title,"History "+str(i))
                self.assertIn("wb-inline:png:"+sha256(blob).hexdigest(),html)
                self.assertEqual(json.loads(paths),[str(self.attachment)])
        self.assertEqual(self.attachment.read_bytes(),b"%PDF-1.4 synthetic fixture")
        self.assertFalse((self.target/"sink").exists())
        self.assertFalse((self.target/".env").exists())

    def test_preserve_reopen_repeat(self):
        self.assertEqual(self.run_import(),0)
        self.verify()
        before=sha256(self.out.read_bytes()).digest()
        self.assertNotEqual(self.run_import(),0)
        self.assertEqual(sha256(self.out.read_bytes()).digest(),before)
        with self.session(self.new,self.target,BOOT) as h:
            self.assertIn("演练模式",request(h,"/settings",login(h))[2].decode())
        self.verify()

    def test_unresolved(self):
        for status in ("queued","sending","send_unknown"):
            with self.subTest(status=status):
                with closing(sqlite3.connect(self.db)) as db:
                    db.execute("update email_drafts set status=? where draft_id=3",(status,))
                    db.commit()
                self.assertNotEqual(self.run_import(),0)
                self.assertIn("Resolve pending or uncertain", self.error)
                self.assertFalse(self.target.exists())

    def test_foreign_scratch_is_untouched(self):
        scratch=self.root/".Workbench-6.3.importing"
        scratch.mkdir(mode=0o700)
        content=scratch/"personal.txt"
        content.write_text("leave me")
        self.assertNotEqual(self.run_import(),0)
        self.assertEqual(content.read_text(),"leave me")
        self.assertFalse(self.target.exists())

    def test_publishing_cannot_replace_even_an_empty_directory(self):
        p=self.new
        test="""
import sys
sys.path[:0]=sys.argv[1:3]
import native_host as host
dest=host.Path(sys.argv[3])
publish=host._publish_profile
def contender(staged,target):
    target.mkdir(mode=0o700)
    publish(staged,target)
host._publish_profile=contender
try:
    host.import_preview(dest)
except FileExistsError:
    assert not list(dest.iterdir())
else:
    raise AssertionError('existing target replaced')
"""
        subprocess.run(p.flags+["-c",test,p.program,p.resources/"packages",self.target],
                       env={"PATH":"/usr/bin:/bin","HOME":str(self.root)},check=True,cwd=p.program,timeout=20)
        self.assertTrue(self.target.is_dir())
        self.assertEqual(list(self.target.iterdir()),[])

    def test_interrupted_retry(self):
        # Model a clean preview exit separately from the closed WAL case.
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("pragma wal_checkpoint(truncate)").fetchall()
        self.assertEqual(self.run_import(fault=True),77)
        print("hard stop: profile visible",self.target.exists(),"marker",(self.target/".native-profile").exists(),flush=True)
        retry=self.run_import()
        self.assertEqual(retry,0,"interrupted migration cannot be retried")
        self.verify()

if __name__=="__main__":
    unittest.main(verbosity=2)
