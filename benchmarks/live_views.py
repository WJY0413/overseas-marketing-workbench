"""Check real actions, focus, scroll and cancellation with synthetic IMAP."""

import argparse
import json
from time import monotonic
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

from live_fixture import commands, engine, open_empty, publish, trial, visit
from receive50 import visible


def exercise(page, url, port, start, server, proc):
    requests = []
    page.on("request", lambda req: requests.append(urlsplit(req.url).path))
    open_empty(page, url, port, start, server, proc)
    signal = url + "/changes"
    hdr = {"X-Workbench-View": "inbox"}
    assert page.request.get(signal+"?account=sample").status == 404
    assert page.request.get(signal+"?account=secondary",headers=hdr).status == 404
    assert page.request.get(signal+"?account=sample",headers={**hdr,"Origin":"http://bad.invalid"}).status == 403
    assert page.request.get(signal+"?account=sample",headers={**hdr,"Sec-Fetch-Site":"cross-site"}).status == 403
    assert page.request.get(signal+"?account=sample&seen=old",headers=hdr).status == 200
    rows = page.locator(".mail-list .mail-row")
    publish(server,50)
    visible(page)
    assert server.sessions == 1 and commands == ["headers","flags"]
    rows.first.click()
    assert page.locator("pre").inner_text() == "Hello world"
    assert server.sessions == 2
    page.evaluate("""() => {
       window.detailNode = document.querySelector('.detail');
       const q = document.querySelector('[name=q]');
       q.focus(); q.value = 'unsaved'; q.setSelectionRange(1,4);
       document.querySelector('[name=unread]').checked = true;
       const list = document.querySelector('.mail-list');
       list.scrollTop = 410;
       window.anchor = [...list.querySelectorAll('.mail-row')].find(e =>
         e.getBoundingClientRect().top >= list.getBoundingClientRect().top);
       window.anchorTop = window.anchor.getBoundingClientRect().top;
    }""")
    before = list(commands)
    publish(server,51)
    page.locator('#m51').wait_for(state='attached')
    checks = page.evaluate("""() => {
      const q = document.querySelector('[name=q]');
      return [detailNode === document.querySelector('.detail'), q === document.activeElement,
        q.value === 'unsaved' && q.selectionStart === 1 && q.selectionEnd === 4,
        document.querySelector('[name=unread]').checked,
        document.querySelector('#m50').getAttribute('aria-current') === 'true',
        anchor.isConnected && Math.abs(anchor.getBoundingClientRect().top-anchorTop)<2];
    }""")
    assert all(checks), checks
    assert commands[len(before):] == ["headers","flags"] and server.sessions == 2
    page.locator("#m49").focus()
    publish(server,52)
    page.locator("#m52").wait_for(state="attached")
    assert page.evaluate("document.activeElement.id") == "m49"
    page.locator("#m3").focus()
    publish(server,53)
    page.locator("#m53").wait_for(state="attached")
    assert rows.count()==50 and page.evaluate("document.activeElement.matches('[data-retained]')")
    page.locator('[name=q]').focus()
    assert page.locator('[data-retained]').count()==0
    assert page.locator('pre').inner_text() == "Hello world"
    visit(page,url+"?account=sample&q=Fixture+54&unread=1")
    assert rows.count()==0
    publish(server,55)
    page.locator("#m54").wait_for(state="attached")
    assert rows.count()==1
    visit(page,url+"?account=sample&before=12")
    assert rows.count()==11
    rev=page.locator('.mail-list').get_attribute('data-revision')
    publish(server,56)
    page.wait_for_function("r=>document.querySelector('.mail-list').dataset.revision!==r",arg=rev)
    assert rows.count()==11 and rows.first.get_attribute("id")=="m11"
    visit(page,url+"?account=secondary")
    assert rows.count()==0 and not page.locator("[data-revision]").count()
    mark=len(requests)
    publish(server,57)
    page.wait_for_timeout(300)
    assert rows.count()==0 and signal not in requests[mark:] and "/inbox/changes" not in requests[mark:]
    visit(page,url)
    assert rows.first.get_attribute('id')=='m57'
    page.locator('select[name=account]').select_option("secondary")
    publish(server,58)
    page.wait_for_timeout(300)
    assert rows.first.get_attribute('id')=='m57'
    page.locator('select[name=account]').select_option("sample")
    page.locator('#m58').wait_for(state="attached")
    page.locator('#main-nav a[href="/address-book"]').click()
    page.wait_for_function('location.pathname==="/address-book"')
    publish(server,59)
    page.locator('#main-nav a[href="/inbox"]').click()
    page.locator('#m59').wait_for(state='attached')
    publish(server,60)
    page.locator('#m60').wait_for(state='attached')
    assert server.sessions == 2
    assert commands.count("body")==1 and commands.count("structure")==1 and "file" not in commands
    t=monotonic()
    page.get_by_role("button",name="刷新 · sample").click()
    page.get_by_role("status").filter(has_text="已索引").wait_for()
    assert server.sessions == 3
    return dict(page_state=checks, http_boundaries=True, rows=rows.count(), pagination=True,
                query_unread=True, account_switch=True, navigation=True, retained_focus=True,
                idle_sessions=1, explicit_body_sessions=1, explicit_refresh_sessions=1,
                manual_action_ms=round((monotonic()-t)*1000,3), body_fetches=commands.count("body"))


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("python")
    parser.add_argument("program")
    args=parser.parse_args()
    with sync_playwright() as pw:
        for name in ("chromium","webkit"):
            browser=engine(pw,name)
            try:
                with trial(browser,args.python,args.program,"idle_passive",second=True) as context:
                    result=exercise(*context)
                print(json.dumps(dict(engine=name,**result)),flush=True)
            finally:
                browser.close()
