"""One explicitly selected IMAP IDLE connection, owned by the mail process."""

import asyncio
import secrets
import select
import socket
from threading import Event, Lock, Thread
from time import monotonic

from app.services import inbox

_status = "未启用后台收件"
_terminal = False


# One configured IDLE account per process. Keep only an opaque revision, never
# headers, credentials or a history. Registration and revision checks are atomic.
_lock = Lock()
_revision = secrets.token_hex(12)
_waiters = set()


def revision():
    with _lock:
        return _revision


def _publish(status=None, *, terminal=False):
    # A status transition wakes the same visible readers as a header commit.
    # Publish the text, terminal flag and revision in one critical section.
    global _revision, _status, _terminal
    with _lock:
        if status is not None:
            if (_status, _terminal) == (status, terminal):
                return
            _status, _terminal = status, terminal
        _revision = secrets.token_hex(12)
        listeners = tuple(_waiters)
    for loop, event in listeners:
        try:
            loop.call_soon_threadsafe(event.set)
        except RuntimeError:
            # A disconnected UI must never take down the IMAP connection.
            pass


async def notification(seen):
    # An asynchronous body lets Starlette cancel the wait on HTTP disconnect.
    # Bound the wait for graceful shutdown, without querying SQLite on timeout.
    listener = asyncio.get_running_loop(), asyncio.Event()
    with _lock:
        pending = seen == _revision
        # Reserve browser connections for interactive requests, even with many tabs.
        busy = pending and len(_waiters) >= 4
        if pending and not busy:
            _waiters.add(listener)
    if busy:
        yield "busy"
        return
    if pending:
        try:
            await asyncio.wait_for(listener[1].wait(), timeout=8)
        except TimeoutError:
            pass
        finally:
            with _lock:
                _waiters.discard(listener)
    yield revision()


def view():
    with _lock:
        return _revision, _status, _terminal


def state():
    return view()[1]


class Watcher:
    def __init__(self, account):
        self.account = account
        self.done = Event()
        self.signal, self.wake = socket.socketpair()
        self.thread = Thread(target=self.run, name="workbench-idle", daemon=True)

    def start(self):
        self.thread.start()

    def close(self):
        self.done.set()
        self.wake.close()
        self.thread.join(timeout=15)
        self.signal.close()

    def run(self):
        try:
            self._listen()
        finally:
            if self.done.is_set():
                _publish("后台收件已停止", terminal=True)

    def _listen(self):
        # Loading the IMAP driver belongs to this account's existing worker.
        # The mail view can already show the local index during this import.
        try:
            from imapclient.exceptions import LoginError
        except ImportError:
            _publish("收件组件不可用，请检查安装", terminal=True)
            return
        retry = 2
        while not self.done.is_set():
            try:
                _publish("正在连接收件箱")
                key = inbox.identity(self.account)
                inbox.setup()
                with inbox.connect(self.account) as (client, info):
                    if not client.has_capability("IDLE"):
                        _publish("服务器不支持 IDLE，请手动刷新", terminal=True)
                        return
                    draining = False
                    while not self.done.is_set():
                        with inbox.sync_gate:
                            result = inbox.sync_selected(key, client, info)
                        # The header transaction has committed. An exact 50-row
                        # batch also causes an empty follow-up check, not a new page.
                        if result["received"] or not draining:
                            _publish()
                        draining = result["more_possible"]
                        if draining:
                            # Drain forward gaps in bounded transactions. Older pages remain manual.
                            continue
                        client.idle()
                        _publish("后台收件已连接")
                        start = monotonic()
                        readable, _, _ = select.select(
                            [self.signal, client.socket()], [], [], 25 * 60
                        )
                        if self.done.is_set():
                            client.idle_done()
                            return
                        # DONE consumes and acknowledges pending untagged events. Re-select
                        # before indexing, including after a renewal or a generation change.
                        client.idle_done()
                        if monotonic() - start > 30:
                            retry = 2
                        if readable and self.done.wait(0.1):
                            return
                        info = client.select_folder("INBOX", readonly=True)
            except (LoginError, inbox.MailError):
                _publish("授权或配置不可用，请检查收件配置后重启", terminal=True)
                return
            except Exception:
                _publish("后台收件中断，保留本地索引并等待重连")
                self.done.wait(retry)
                retry = min(300, retry * 2)
