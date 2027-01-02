"""Stage memory attribution on Linux. Run -I -S -B .../ownership.py BUNDLE.
Separate sequential probe on a blank synthetic profile, never part of the timed path.
"""
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time

base = Path(sys.argv[1]).resolve()/"Contents/Resources"
sys.path[:0] = [str(base/"program"), str(base/"packages")]


def offline(event, args):
    if event in ("socket.connect", "socket.sendto", "socket.getaddrinfo", "smtplib.connect", "subprocess.Popen"):
        raise PermissionError(event)


def sample(name):
    memory = {}
    for line in Path("/proc/self/smaps_rollup").read_text().splitlines()[1:]:
        key, value = line.split(":")
        if key in ("Rss", "Pss", "Anonymous", "Private_Dirty", "Shared_Clean"):
            memory[key] = int(value.split()[0])
    print(json.dumps(dict(stage=name, modules=len(sys.modules), cpu_s=time.process_time(),
                          blocks=sys.getallocatedblocks(), KiB=memory)), flush=True)


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest()


sys.addaudithook(offline)
with tempfile.TemporaryDirectory() as temp:
    os.chdir(temp)
    os.environ.clear()
    os.environ.update(HOME=temp, WORKBENCH_DATA_DIR=temp, DRY_RUN_EMAIL="true", BOUNCE_SCAN_ENABLED="false")
    sample("interpreter")
    import uvicorn
    from app import entry, catalog
    sample("entry_catalog")
    import fastapi
    sample("fastapi")
    import sqlalchemy
    sample("sqlalchemy")
    import sqlmodel
    sample("sqlmodel")
    from app import models
    sample("models")
    from app import main
    sample("main")
    main.startup()
    try:
        from app.db import engine
        from app.scheduler import scheduler
        assert scheduler.running
        # No route calls, fake accounts, maintenance jobs or IMAP in this probe.
        time.sleep(.5)
        sample("started")
        from app.mail_store import dispatch_lock
        try:
            with dispatch_lock(Path(engine.url.database)):
                raise AssertionError("unprotected dispatcher")
        except RuntimeError as e:
            assert "Another Workbench" in str(e)
    finally:
        main.shutdown()
    assert not scheduler.running
    with dispatch_lock(Path(engine.url.database)):
        sample("shutdown_without_process_exit")

    # Emulate callers that really request serialization and model validation.
    # All schemas must resolve, including forward refs and custom column types.
    from pydantic import ValidationError
    tables = [v for v in vars(models).values() if isinstance(v, type) and v.__module__ == models.__name__ and "__table__" in vars(v)]
    assert len(tables) == 19
    before = sum(cls.__pydantic_complete__ for cls in tables)
    mock = models.Company(name="Example")
    assert mock.status=="new"
    try:
        models.Company.model_validate({})
    except ValidationError as e:
        assert any(item["loc"] == ("name",) for item in e.errors())
    else:
        raise AssertionError("missing name accepted")
    assert models.Company.model_validate({"name":"Example"}).model_dump()["name"] == "Example"
    schemas = {cls.__name__: cls.model_json_schema() for cls in tables}
    with engine.connect() as conn:
        ddl = list(conn.exec_driver_sql("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL ORDER BY type, name").scalars())
    print(json.dumps(dict(schemas=digest(schemas), ddl=digest(ddl), complete_before=before,
                          complete_after=sum(c.__pydantic_complete__ for c in tables))))
    sample("explicit_validation")
