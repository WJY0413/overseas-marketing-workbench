import sys, time, os, tempfile, pathlib, json
from time import perf_counter
def offline(event,args):
    if event in ('socket.connect','socket.getaddrinfo','socket.sendto','smtplib.connect','subprocess.Popen'):
        raise PermissionError(event)
sys.addaudithook(offline)
base = pathlib.Path(sys.argv[1]).resolve()/'Contents/Resources'
sys.path[:0]=[str(base/'program'),str(base/'packages')]
with tempfile.TemporaryDirectory() as temp:
    os.chdir(temp)
    os.environ.clear()
    os.environ.update(HOME=temp,WORKBENCH_DATA_DIR=temp,DRY_RUN_EMAIL='true',BOUNCE_SCAN_ENABLED='false')
    import uvicorn,app.entry
    from app import catalog
    print('begin core',file=sys.stderr)
    start=perf_counter()
    from app import main
    imported=perf_counter()
    main.startup()
    ready=perf_counter()
    main.shutdown()
    print(json.dumps(dict(import_ms=(imported-start)*1000,start_ms=(ready-imported)*1000,modules=len(sys.modules))))
