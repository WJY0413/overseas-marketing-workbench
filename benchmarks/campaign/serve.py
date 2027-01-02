import json
import os
import random
import smtplib
import sys
import time
from contextlib import contextmanager
from datetime import timedelta
from email.policy import SMTP
from email.utils import parseaddr
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fixture as f

sys.path[:0] = [str(f.PROGRAM), str(f.PAY / "packages")]
home = Path.cwd()
submit = sys.argv[1:] in (["--prepare-submit"], ["--submit-only"])
probe = submit or sys.argv[1:] == ["--profile20"]
port, imap = (0, 0) if probe else map(int, sys.argv[1:])
assert (home / "data/workbench.db").is_file() and home.parent == f.DIR and not (home / ".env").exists()
assert os.environ["WORKBENCH_DATA_DIR"] == str(home / "data") and os.environ["HOME"] == str(home)


def offline(event, args):
    if event == "socket.connect" and args[1] == ("127.0.0.1", imap):
        return
    if event == "socket.getaddrinfo" and args[0] == "127.0.0.1":
        return
    if event in (
        "socket.connect",
        "socket.getaddrinfo",
        "socket.sendto",
        "smtplib.connect",
        "subprocess.Popen",
    ):
        print("DENIED", event, flush=True)
        raise PermissionError("offline fixture")


sys.addaudithook(offline)
clock = f.BEGIN


class Sink:
    count = 0

    def __init__(self, host, port, **kwargs):
        assert host == "mock.invalid" and port == 465

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def login(self, user, value):
        assert value == "dummy-only" and user in [f.sender(i) for i in range(1, 5)]
        self.sender = user

    def send_message(self, message):
        assert parseaddr(str(message["From"]))[1] == self.sender
        assert not message["Cc"] and not message["Bcc"]
        assert str(message["To"]).endswith(".example.com")
        raw = message.as_bytes(policy=SMTP)
        Sink.count += 1
        with (home / "wire" / f"{Sink.count:04d}.eml").open("xb") as out:
            out.write(raw)
        with (home / "sink.jsonl").open("a") as out:
            print(
                json.dumps(
                    dict(
                        seq=Sink.count,
                        sender=self.sender,
                        to=str(message["To"]),
                        time=clock.isoformat(),
                        size=len(raw),
                        monotonic=time.monotonic(),
                    )
                ),
                file=out,
            )
        return {}


smtplib.SMTP_SSL = Sink


def no_other(*a, **k):
    raise AssertionError("unexpected transport")


smtplib.SMTP = no_other
# Only the isolated shared core uses its delivery code with an in-memory SMTP double.
# Native launcher settings, production state, and real transports are never used.
os.environ.update(
    LAB_PLACEHOLDER="dummy-only",
    DRY_RUN_EMAIL="false",
    WORKBENCH_INBOXES=json.dumps({"sample": {"host": "fixture.invalid", "username": "fixture"}}),
    WORKBENCH_IDLE_ACCOUNT="sample",
)
from app import time_utils

time_utils.utc_now = lambda: clock
from app.services import email_quality, inbox


def mx(domain):
    assert domain.startswith("dealer") and domain.endswith(".example.com")
    return "valid", "local MX mock"


email_quality._domain_accepts_mail = mx


@contextmanager
def connect(account):
    from imapclient import IMAPClient

    with IMAPClient("127.0.0.1", port=imap, ssl=False, timeout=10) as client:
        client.login("fixture", "fixture")
        yield client, client.select_folder("INBOX", readonly=True)


inbox.connect = connect
import uvicorn

from app import scheduler
if sys.platform == "darwin":
    # Simulated time needs no system power assertion. Leave the subprocess ban on.
    from app.services import power_awake
    power_awake._is_supported = lambda: False

from app.entry import app
from app.services import queue

# Only interval draws use a local seeded PRNG. Production distribution/guards run unchanged.
queue.random = random.Random(f.SEED)
if submit:
    from submit_probe import probe as submit_probe
    print(json.dumps(submit_probe(sys.argv[1] == "--prepare-submit")))
    raise SystemExit(0)

if probe:
    # No HTTP or scheduled background work during the separate call-count probe.
    from profile20 import measure_calls

    def tick(delay):
        global clock
        clock += timedelta(seconds=delay)

    print(json.dumps(measure_calls(tick), indent=2))
    raise SystemExit(0)

original_delay = scheduler._delay


def advance(session):
    global clock
    delay = original_delay(session)
    if delay and delay > 0:
        if not (home / "roster_verified").exists():
            return 0.1
        clock += timedelta(seconds=delay)
        return 0
    return delay


scheduler._delay = advance
uvicorn.run(
    app, host="127.0.0.1", port=port, log_level="warning", access_log=False, timeout_graceful_shutdown=12
)
