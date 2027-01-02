"""Explicit, account-scoped IMAP IDLE connections, owned by the mail process."""

import asyncio
import secrets
import select
import socket
from threading import Event, Lock, Thread
from time import monotonic

from app.services import inbox

class Channel:
    """No mailbox data in notifications. Each account owns its own waiters."""
    def __init__(self):
        self._lock = Lock()
        self._revision = secrets.token_hex(12)
        self._status = "正在连接收件箱"
        self._terminal = False
        self._waiters = set()

    def revision(self):
        with self._lock:
            return self._revision


    def _publish(self, status=None, *, terminal=False):
        # A status transition wakes the same visible readers as a header commit.
        # Publish the text, terminal flag and revision in one critical section.
        with self._lock:
            if status is not None:
                if (self._status, self._terminal) == (status, terminal):
                    return
                self._status, self._terminal = status, terminal
            self._revision = secrets.token_hex(12)
            listeners = tuple(self._waiters)
        for loop, event in listeners:
            try:
                loop.call_soon_threadsafe(event.set)
            except RuntimeError:
                # A disconnected UI must never take down the IMAP connection.
                pass


    async def notification(self, seen):
        # An asynchronous body lets Starlette cancel the wait on HTTP disconnect.
        # Bound the wait for graceful shutdown, without querying SQLite on timeout.
        listener = asyncio.get_running_loop(), asyncio.Event()
        with self._lock:
            pending = seen == self._revision
            # Reserve browser connections for interactive requests, even with many tabs.
            busy = pending and len(self._waiters) >= 4
            if pending and not busy:
                self._waiters.add(listener)
        if busy:
            yield "busy"
            return
        if pending:
            try:
                await asyncio.wait_for(listener[1].wait(), timeout=8)
            except TimeoutError:
                pass
            finally:
                with self._lock:
                    self._waiters.discard(listener)
        yield self.revision()


    def view(self):
        with self._lock:
            return self._revision, self._status, self._terminal


    def state(self):
        return self.view()[1]


# Compatibility API for the single-account service and diagnostics.
_default = Channel()
_default._status = "未启用后台收件"
_waiters = _default._waiters
revision = _default.revision
_publish = _default._publish
notification = _default.notification
view = _default.view
state = _default.state


class Watcher:
    def __init__(self, account, channel=None):
        self.channel = channel or _default
        self.account = account
        self.done = Event()
        self.signal, self.wake = socket.socketpair()
        self.thread = Thread(target=self.run, name="workbench-idle", daemon=True)

    def start(self):
        self.thread.start()

    def stop(self):
        self.done.set()
        self.wake.close()

    def close(self, timeout=15):
        self.stop()
        self.thread.join(timeout=timeout)
        self.signal.close()

    def run(self):
        try:
            self._listen()
        finally:
            if self.done.is_set():
                self.channel._publish("后台收件已停止", terminal=True)

    def _listen(self):
        # Loading the IMAP driver belongs to this account's existing worker.
        # The mail view can already show the local index during this import.
        try:
            from imapclient.exceptions import LoginError
        except ImportError:
            self.channel._publish("收件组件不可用，请检查安装", terminal=True)
            return
        retry = 2
        while not self.done.is_set():
            try:
                self.channel._publish("正在连接收件箱")
                key = inbox.identity(self.account)
                inbox.setup()
                with inbox.connect(self.account) as (client, info):
                    if not client.has_capability("IDLE"):
                        self.channel._publish("服务器不支持 IDLE，请手动刷新", terminal=True)
                        return
                    draining = False
                    while not self.done.is_set():
                        with inbox.sync_lock(self.account):
                            if self.done.is_set():
                                return
                            result = inbox.sync_selected(key, client, info)
                        # The header transaction has committed. An exact 50-row
                        # batch also causes an empty follow-up check, not a new page.
                        if result["received"] or not draining:
                            self.channel._publish()
                        draining = result["more_possible"]
                        if draining:
                            # Drain forward gaps in bounded transactions. Older pages remain manual.
                            continue
                        client.idle()
                        self.channel._publish("后台收件已连接")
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
                self.channel._publish("授权或配置不可用，请检查收件配置后重启", terminal=True)
                return
            except Exception:
                self.channel._publish("后台收件中断，保留本地索引并等待重连")
                self.done.wait(retry)
                retry = min(300, retry * 2)


class Group:
    def __init__(self, accounts):
        self.workers = {
            name: Watcher(name, _default if len(accounts) == 1 else Channel())
            for name in accounts
        }

    def start(self):
        for worker in self.workers.values():
            worker.start()

    def close(self):
        until = monotonic() + 15
        for worker in self.workers.values():
            worker.stop()
        for worker in self.workers.values():
            if worker.thread.ident is not None:
                worker.close(max(0, until - monotonic()))
            else:
                worker.signal.close()
