"""Control-flow probe. Simulate a weak ORM map, without database or sender."""
import gc
import json
from types import SimpleNamespace
import weakref

import ast
from pathlib import Path


def definition(module, name):
    # Use only the definitions from this checkout. No app initialization or I/O.
    path = Path(__file__).resolve().parents[2] / "app" / module
    source = path.read_text(encoding="utf-8")
    for node in ast.parse(source).body:
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return ast.get_source_segment(source, node) + "\n"
    return ""


class Draft:
    pass

class Query:
    def __init__(self, *args):
        self.collection = args[0] is EmailDraft
    def where(self, *_): return self
    def options(self, *_): return self
    def execution_options(self, **_): return self

class FakeSession:
    def __init__(self):
        self.cache = weakref.WeakValueDictionary()
    def get(self, model, key):
        assert model is SenderAccount
        return SimpleNamespace(id=key, email=f"box{key}@mock.invalid", is_active=True)
    def draft(self, i):
        row = self.cache.get(i)
        if row is None:
            row = Draft()
            row.id = row.contact_id = i
            row.company_id = str(i)
            row.status = "approved"
            self.cache[i] = row
        return row
    def exec(self, q):
        def all_rows():
            return [self.draft(i) for i in range(1, 1001)]
        if q.collection:
            return SimpleNamespace(all=all_rows)
        return SimpleNamespace(all=lambda: [(i,f"alex{i}@dealer{i}.example.com") for i in range(1,1001)])

def observe(s, ids, senders, template, mode, **kwargs):
    assert ids == list(range(1000,0,-1))
    assert senders == [1,2,3,4] and mode == "rotate"
    gc.collect()
    pinned = len(s.cache)
    for i in ids:
        d = s.draft(i)
        d.body = ("<p>" + str(i) + "</p>").ljust(722, "x")
    del d
    gc.collect()
    records.append(dict(pinned=pinned, retained=len(s.cache), body_characters=sum(len(x.body) for x in s.cache.values())))
    return SimpleNamespace(total_count=len(ids), batch_size=50)

records=[]
column=SimpleNamespace(in_=lambda keys:keys)
EmailDraft=SimpleNamespace(id=column,contact_id=column,company_id=column,status=column)
Contact=SimpleNamespace(id=column,email=column)
Session=FakeSession
SenderAccount=object()
PLACEHOLDER_SENDER_EMAIL="unused@mock.invalid"
SHARED_RECIPIENT_DOMAINS=set()
create_queue_handoff_locked=observe
select=Query
load_only=lambda *a:None
sync_power_awake=lambda s:None
_redirect=lambda msg:msg

if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions")
    code = (definition("services/queue.py", "recipient_company_domain")
            + definition("main.py", "_dedupe_batch_drafts")
            + definition("main.py", "_batch_roster_ids")
            + definition("main.py", "_start_send_batch_locked"))
    exec(compile(code, "<local roster functions>", "exec"))
    result=_start_send_batch_locked(FakeSession(),None,[1,2,3,4],"","rotate", [*range(1000,0,-1),1,1001],False)
    assert '1000 draft(s)' in result and 'exclusions: 1' in result
    print(json.dumps(records[0]))
