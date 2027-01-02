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
        self.root = Path(td.name) / "synthetic"
        self.data = self.root / "data"
        if "WB_TEST_RELEASE_PAYLOAD" in os.environ:
            dest = Path(os.environ["WB_TEST_RELEASE_PAYLOAD"])
        else:
            from scripts.build_native import stage
            dest = Path(td.name) / "staged"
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
