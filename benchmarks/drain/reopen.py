"""Reopen one already audited run through the native child. No second queue owner.
This consumes a temporary campaign lab only, never point it at an app installation.
"""
import json
import os
from pathlib import Path
import socketserver
import sqlite3
import sys
from contextlib import closing
from threading import Thread
from time import monotonic, sleep

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from campaign.cold_plan import Measured, login, request
from mail_flow import FakeServer, commands

BOOT = """
import sys
from contextlib import contextmanager
sys.path[:0]=sys.argv[1:3]
port=int(sys.argv[4])
def offline(event,args):
    if event=='socket.connect' and args[1]==('127.0.0.1',port):return
    if event=='socket.getaddrinfo' and args[0]=='127.0.0.1':return
    if event in ('socket.connect','socket.getaddrinfo','smtplib.connect','socket.sendto','subprocess.Popen'):
        raise PermissionError(event)
sys.addaudithook(offline)
import native_host
from app.services import inbox
@contextmanager
def connect(key):
    from imapclient import IMAPClient
    assert key=='sample'
    with IMAPClient('127.0.0.1',port=port,ssl=False,timeout=10) as client:
        client.login('fixture','fixture')
        yield client,client.select_folder('INBOX',readonly=True)
inbox.connect=connect
native_host.run(native_host.Path(sys.argv[3]))
"""


def main(path):
    if not __debug__ or path.name not in ("run01","run02","run03","run04") or path.parent.name not in ("A","B"):
        raise ValueError("Expected a synthetic audit directory")
    assert (path/"roster_verified").is_file() and (path/"wire/1000.eml").is_file()
    assert json.loads((path/"audit.json").read_text())["total"]==1000
    db = path/"data/workbench.db"
    assert not db.is_symlink() and db.resolve().is_relative_to(path)
    def count(query):
        with closing(sqlite3.connect(db.as_uri()+"?mode=ro",uri=True)) as conn:
            return conn.execute("select count(*) from "+query).fetchone()[0]
    assert count("sender_accounts WHERE smtp_host='mock.invalid'")==count("sender_accounts")==4
    assert count("email_drafts WHERE draft_id>14363 AND status='sent'")==1000
    assert count("inbox_headers")==50
    attempts = "email_events WHERE event_type='send_attempt_started' AND event_id>128682"
    assert count(attempts)==1000
    p = Measured(path.parent/"payload")
    with (path/".native-profile").open("x") as f:
        f.write("Workbench Native 6.1.0\n")
    with (path/".env").open("x") as f:
        f.write("""WORKBENCH_IDLE_ACCOUNT=sample
WORKBENCH_INBOXES='{"sample":{"host":"fixture.invalid","username":"fixture"}}'
""")
    with socketserver.ThreadingTCPServer(("127.0.0.1",0),FakeServer) as mock:
        mock.daemon_threads=True
        Thread(target=mock.serve_forever,args=(.05,),daemon=True).start()
        start=monotonic()
        with p.session(path,["-c",BOOT,p.program,p.resources/"packages",path,str(mock.server_address[1])]) as h:
            auth=login(h)
            assert FakeServer.listening.wait(10)
            def core():
                return json.loads(request(h,"/health",auth)[2])["core"]
            def mark(stage):
                print(json.dumps(dict(stage=stage,elapsed=monotonic()-start,**p.snap())),flush=True)
            print(json.dumps(dict(initial_sessions=FakeServer.sessions,initial_fetches=list(commands))),flush=True)
            assert not core()
            mark("reopened")
            for route in ("/rules","/compliance","/api/sync/bd-database/status"):
                status,_,body=request(h,route,auth)
                assert status==200 and core()==(route.startswith("/api/"))
                mark(route)
            end=monotonic()
            for seconds in (10,60,300):
                sleep(max(0,end+seconds-monotonic()))
                mark("idle"+str(seconds))
            # No browser or requests to the host while delivery is observed.
            tick=monotonic()
            FakeServer.total=51
            FakeServer.push.set()
            while count("inbox_headers")!=51:
                assert monotonic()-tick<10
                sleep(.01)
            print(json.dumps(dict(receipt_ms=(monotonic()-tick)*1000,headers=51,
                                  sessions=FakeServer.sessions,fetches=list(commands))),flush=True)
            # The campaign already received 50 messages. Both the initial sync
            # and the incremental sync refresh flags for the previous page.
            assert FakeServer.sessions==1 and commands==["flags","headers","flags"]
            assert count(attempts)==1000 and core()
            mark("received")
        assert not p.proc.is_running()
        mock.shutdown()
        print(json.dumps(dict(exit=0,attempts=count(attempts))),flush=True)


if __name__=="__main__":
    os.umask(0o077)
    main(Path(sys.argv[1]).resolve())
