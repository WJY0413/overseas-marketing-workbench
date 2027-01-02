"""A memory-only component check. No SQL engine, mailer or customer database."""
from collections import namedtuple
from datetime import datetime, timedelta, timezone
import gc
import json
import math
import platform
import sys
import time
import tracemalloc

Record = namedtuple("Record", "company_id recipient_email template_id smtp_status sent_at activity_date")
NOW = datetime(2027, 1, 4, 9, 29, tzinfo=timezone.utc)
A = NOW - timedelta(hours=48)
B = NOW - timedelta(days=7)


def history():
    for k in range(1, 13690):
        i = 4091 + (k - 1) % 3713
        yield Record(str(i), f"alex{i:04d}@dealer{i:04d}.example.com", 1,
                     "sent" if k <= 13681 else "bounced", datetime(2026, 11, 15, 10), None)


def check(maps):
    # Old successes must still exclude templates. The two cutoffs are inclusive.
    boundary = [Record(str(i), f" P{i}@Example.org ", i, "ACCEPTED", None,
                       NOW - timedelta(hours=h)) for i, h in enumerate((1, 48, 49, 168, 169))]
    company, recipient, used = maps(boundary, A, B)
    assert set(company) == {"0", "1"}
    assert set(recipient) == {f"p{i}@example.org" for i in range(4)}
    assert used == {str(i): {i} for i in range(5)}
    reference = maps(history(), None, None)
    windowed = maps(history(), A, B)
    assert len(reference[0]) == len(reference[1]) == len(reference[2]) == 3713
    assert windowed == ({}, {}, reference[2])
    del reference, windowed

    def sample(mode, memory):
        gc.collect()
        if memory:
            tracemalloc.start()
        start = time.perf_counter_ns()
        cpu = time.process_time_ns()
        result = maps(history(), *((None, None) if mode == "all" else (A, B)))
        spent = time.process_time_ns() - cpu
        wall = time.perf_counter_ns() - start
        assert len(result[2]) == 3713
        if memory:
            peak = tracemalloc.get_traced_memory()[1]
            tracemalloc.stop()
            return peak
        return dict(mode=mode, cpu_ms=round(spent / 1e6, 3), elapsed_ms=round(wall / 1e6, 3))

    order = ["all", "window", "window", "all"] * 10
    samples = [sample(mode, False) for mode in order]
    stats = {}
    for mode in ("all", "window"):
        series = [row for row in samples if row["mode"] == mode]
        stats[mode] = {"peak_python_bytes": sample(mode, True)}
        for field in ("cpu_ms", "elapsed_ms"):
            values = sorted(row[field] for row in series)
            stats[mode][field] = {str(p): values[math.ceil(len(values)*p/100)-1] for p in (50, 95)}
    return dict(platform=platform.system(), machine=platform.machine(), python=platform.python_version(),
                records=13689, samples=samples, summary=stats)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions")
    from app.services.batch_planner import _history_maps
    print(json.dumps(check(_history_maps), indent=2))
