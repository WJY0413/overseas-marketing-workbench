"""Linux diagnosis. Use only the campaign lab's --profile20 local SMTP double."""
import json
import runpy
import sys
from pathlib import Path

sys.argv = [str(Path(__file__).resolve().parents[1]/'campaign/serve.py'), "--profile20"]
try:
    runpy.run_path(sys.argv[0], run_name="__main__")
except SystemExit as error:
    assert error.code == 0

from app.db import engine
from app import scheduler

def point(name):
    fields = {k:int(v.split()[0]) for k,v in (line.split(':') for line in
              Path('/proc/self/smaps_rollup').read_text().splitlines()[1:]) if k in ('Pss','Rss','Anonymous')}
    print(json.dumps(dict(stage=name, pool=engine.pool.status(), blocks=sys.getallocatedblocks(),
                          sql_count=len(engine._compiled_cache), modules=len(sys.modules), **fields)))

point('drained')
scheduler._release_batch_memory()
point('original')
scheduler._release_batch_memory()
point('trim_again')
engine.clear_compiled_cache()
scheduler._release_batch_memory()
point('without_compiled_sql')
