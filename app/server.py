"""Single-user launcher for macOS and containers. No periodic server status tick."""

import asyncio
import os

import uvicorn


class LocalServer(uvicorn.Server):
    _loop = None

    async def main_loop(self):
        # Pinned Uvicorn 0.34.0 normally updates the Date header once per second
        # and polls should_exit ten times per second. No workers, max-request
        # recycling or watchdog in this launcher. Keep its stock shutdown path.
        self._done = asyncio.Event()
        self._loop = asyncio.get_running_loop()
        try:
            if not await self.on_tick(0):
                await self._done.wait()
        finally:
            self._loop = None

    def request_exit(self):
        self.should_exit = True
        loop = self._loop
        if loop is not None:
            loop.call_soon_threadsafe(self._done.set)

    def handle_exit(self, sig, frame):
        super().handle_exit(sig, frame)
        self.request_exit()


def serve(port, host="127.0.0.1"):
    from app.config import get_settings
    from desktop import single_instance

    # Match desktop's profile lock, and acquire before startup recovery.
    with single_instance(get_settings().data_dir.resolve()):
        LocalServer(
            uvicorn.Config(
                "app.entry:app",
                host=host,
                port=port,
                access_log=False,
                date_header=False,
                ws="none",
                loop="asyncio",
                log_level="warning",
                proxy_headers=False,
            )
        ).run()


if __name__ == "__main__":
    os.umask(0o077)
    serve(
        int(os.environ.get("WORKBENCH_PORT", "8765")),
        "0.0.0.0" if os.environ.get("WORKBENCH_CONTAINER") == "1" else "127.0.0.1",
    )
