"""One-off read-only probe. Labels are selected by the caller."""
from pathlib import Path
import os,subprocess,plistlib,sys
for tag in sys.argv[1:]:
 base=Path(os.environ["lab"])/tag/"Contents"
 r=base/"Resources"; meta=plistlib.loads((base/'Info.plist').read_bytes())
 py=meta['WorkbenchInterpreter']
 if py=='embedded':py=r/'runtime/bin/python3.12'
 subprocess.run([py,'-B','-I','-S','-c',"""import sys
sys.path[:0]=['program','packages']
from app.views import ui
env=ui().env
for key in ('inbox.html','_mail.html','_nav.html'):
 s,p,_=env.loader.get_source(env,key)
 print(sys.argv[1],key,'cache hit',env.bytecode_cache.get_bucket(env,key,p,s).code is not None)
""",tag],cwd=r,check=True)
