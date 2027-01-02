"""Functional counter for cold interpreter work, no server or profile."""
import sys,time
start=time.process_time_ns()
files=[]
def audit(name,args):
    if name=='compile' and len(args)>1 and isinstance(args[1],str) and 'lib/python3.12/' in args[1]:
        files.append(args[1].split('lib/python3.12/')[-1])
sys.addaudithook(audit)
sys.path[:0]=['program','packages']
import native_host, desktop, uvicorn, app.entry, app.services.idle
assert 'imapclient' not in sys.modules
print('cold import observed stdlib compiles',len(files),'CPU ms',round((time.process_time_ns()-start)/1e6,2),'examples',files[:6])
