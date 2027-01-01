"""One explicitly selected IMAP IDLE connection, owned by the mail process."""

import select
import socket
from threading import Event, Thread
from time import monotonic

from imapclient.exceptions import LoginError
from app.services import inbox

_status = "未启用后台收件"


def state():
    return _status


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
        global _status
        retry = 2
        while not self.done.is_set():
            try:
                _status = "正在连接收件箱"
                key = inbox.identity(self.account)
                inbox.setup()
                with inbox.connect(self.account) as (client, info):
                    if not client.has_capability("IDLE"):
                        _status = "服务器不支持 IDLE，请手动刷新"
                        return
                    while not self.done.is_set():
                        with inbox.sync_gate:
                            result = inbox.sync_selected(key, client, info)
                        if result["more_possible"]:
                            # Drain forward gaps in bounded transactions. Older pages remain manual.
                            continue
                        client.idle()
                        _status = "后台收件已连接"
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
                _status = "授权或配置不可用，请检查收件配置后重启"
                return
            except Exception:
                _status = "后台收件中断，保留本地索引并等待重连"
                self.done.wait(retry)
                retry = min(300, retry * 2)
        _status = "后台收件已停止"
