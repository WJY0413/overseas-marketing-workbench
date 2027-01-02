"""Optional, finite host sampling during an offline campaign. Driver only."""
import platform
import threading
import time

import psutil


def snapshot(proc=None):
    memory = psutil.virtual_memory()
    cpu = psutil.cpu_times()
    return {
        "t": time.monotonic(),
        "service_rss": proc.memory_info().rss if proc is not None else None,
        "memory": {key: getattr(memory, key) for key in
                   ("total", "available", "used", "active", "inactive", "wired", "free")
                   if hasattr(memory, key)},
        "cpu": {key: getattr(cpu, key) for key in ("user", "system", "idle", "nice")
                if hasattr(cpu, key)},
    }


def report(samples):
    begin, end = samples[0], samples[-1]
    delta = {k: end["cpu"][k] - v for k, v in begin["cpu"].items()}
    total = sum(delta.values())
    return dict(system=platform.system(), arch=platform.machine(), version=platform.mac_ver()[0],
                observed_seconds=round(end["t"] - begin["t"], 3), n=len(samples),
                host_busy_pct=round(100 * (1 - delta["idle"] / total), 2) if total > 0 else None,
                sampled_service_peak_bytes=max(s["service_rss"] for s in samples),
                minimum_host_available_bytes=min(s["memory"]["available"] for s in samples),
                host_start=begin["memory"], host_end=end["memory"])


class HostProbe:
    def __init__(self, proc):
        self.proc = proc
        self.samples = [snapshot(proc)]
        self.stop = threading.Event()
        self.error = None
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def run(self):
        try:
            while not self.stop.wait(0.2):
                self.samples.append(snapshot(self.proc))
        except Exception as exc:
            self.error = exc

    def finish(self):
        self.stop.set()
        self.thread.join()
        if self.error:
            raise self.error
        self.samples.append(snapshot(self.proc))
        return report(self.samples)
