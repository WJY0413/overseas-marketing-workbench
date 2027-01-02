"""Browser check on the disposable runner only. No desktop or email credentials."""
import json
import os
import shutil
import socket
import subprocess
from http.client import HTTPConnection
from time import monotonic, sleep
from unittest import TestCase, skipUnless

from scripts import test_daily631 as daily

# Only the simulated IMAP server uses a file marker in place of an incoming EXISTS.
EVENT = """
import threading, time
def idle(self):
    if not (root/self.user).exists():
        def emit():
            for _ in range(1200):
                if (root/self.user).exists():
                    try: self.b.send(b"x")
                    except OSError: pass
                    return
                time.sleep(.05)
        threading.Thread(target=emit,daemon=True).start()
Mailbox.idle=idle
Mailbox.idle_done=lambda self: self.a.recv(1) if (root/self.user).exists() else []
"""


@skipUnless(os.getenv("WB_BROWSER_CHECK")=="1","CI browser only")
class Visible(TestCase):
    def test_idle_visible_without_navigation(self):
        flow = daily.Daily()
        self.addCleanup(flow.doCleanups)
        flow.setUp()
        flow.configure()
        with socket.socket() as s:
            s.bind(("127.0.0.1",0))
            port=s.getsockname()[1]
        driver=subprocess.Popen([shutil.which("chromedriver"),f"--port={port}"],
                                stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        self.addCleanup(driver.wait,timeout=6)
        self.addCleanup(driver.terminate)

        def api(method,path,data=None):
            conn=HTTPConnection("127.0.0.1",port,timeout=20)
            try:
                conn.request(method,path,json.dumps(data) if data is not None else None,
                             headers={"Content-Type":"application/json"})
                res=conn.getresponse()
                value=json.loads(res.read())["value"]
                self.assertEqual(res.status,200,(path,str(value.get("message",""))[:300] if isinstance(value,dict) else ""))
                return value
            finally:
                conn.close()

        for _ in range(100):
            try:
                api("GET","/status")
                break
            except ConnectionRefusedError:
                sleep(.05)
        options={"browserName":"chrome","goog:chromeOptions":{"args":[
            "--headless=new","--no-first-run","--disable-background-networking",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"]}}
        result=api("POST","/session",{"capabilities":{"alwaysMatch":options}})
        path="/session/"+result["sessionId"]
        self.addCleanup(api,"DELETE",path)
        def js(script):
            return api("POST",path+"/execute/sync",dict(script=script,args=[]))
        def wait(check):
            end=monotonic()+12
            while monotonic()<end:
                if js("return !!("+check+")"): return
                sleep(.08)
            self.fail(check)

        with flow.session(EVENT) as h:
            flow.connect(h)
            origin="http://127.0.0.1:"+str(h["port"])
            api("POST",path+"/url",dict(url=origin+"/inbox"))
            name,value=flow.cookie["Cookie"].split("=",1)
            api("POST",path+"/cookie",dict(cookie=dict(name=name,value=value,path="/",httpOnly=True,sameSite="Strict")))
            api("POST",path+"/url",dict(url=origin+"/inbox"))
            wait("document.querySelector('#mail-watch')?.textContent.includes('已连接')")
            js("window.samePage=true;let q=document.querySelector('[name=q]');q.focus();q.value='not submitted'")
            for i in range(4,0,-1):
                (flow.root/f"outreach{i}@lab.example.com").write_text(f"client{i}@example.test")
            wait("document.querySelector('.mail-row')?.textContent.includes('client1@example.test')")
            self.assertTrue(js("return window.samePage && document.activeElement.name==='q' && document.activeElement.value==='not submitted'"))
            self.assertEqual(js("return document.querySelectorAll('.mail-row').length"),1)
            js("let s=document.querySelector('select[name=account]');s.selectedIndex=3;s.dispatchEvent(new Event('change',{bubbles:true}));document.querySelector('[name=q]').value='';s.form.requestSubmit()")
            wait("document.querySelector('.mail-row')?.textContent.includes('client4@example.test')")
            self.assertEqual(js("return document.querySelectorAll('.mail-row').length"),1)
            js("document.querySelector('.mail-row').click()")
            wait("document.querySelector('pre')?.textContent.includes('Interested in a call')")
            print('Chrome',result["capabilities"]["browserVersion"],'IDLE in-place, focus, form, account switch and body OK',flush=True)
            api("POST",path+"/url",dict(url="about:blank"))
