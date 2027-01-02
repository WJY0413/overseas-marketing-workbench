"""Recount published, address-free timings without starting the app or a network client."""
from collections import Counter
import csv
from datetime import datetime
import json
from pathlib import Path

folder = Path(__file__).resolve().parents[1] / "results/campaign"


def check(build, folder=folder):
    with (folder / f"{build}-timing.csv").open() as stream:
        rows = list(csv.DictReader(stream))
    assert sorted(int(r["planned_sequence"]) for r in rows) == list(range(1, 1001))
    assert Counter(r["mailbox"] for r in rows) == {str(i): 250 for i in range(1, 5)}
    actual = []
    planned = []
    for i, r in enumerate(rows, 1):
        assert i == int(r["sequence"]) and int(r["mailbox"]) == (int(r["planned_sequence"]) - 1) % 4 + 1
        assert r["words"] == "97" and r["images"] == "1" and r["png_bytes"] == "77759"
        a, p = (datetime.fromisoformat(r[k]) for k in ("mock_accepted_london", "scheduled_london"))
        assert (a - p).total_seconds() == int(r["delay_s"]) >= 0
        assert not actual or (a - actual[-1]).total_seconds() >= 180
        for t in (a, p):
            hm = t.strftime("%H:%M:%S")
            assert "09:30:00" <= hm <= "11:30:00" or "14:00:00" <= hm <= "16:30:00"
        actual.append(a)
        planned.append(p)
    report = json.loads((folder / f"{build}-audit.json").read_text())
    daily = Counter((t.date(), row["mailbox"]) for t, row in zip(actual, rows))
    assert max(daily.values()) == report["peak_per_sender_day"] <= 30
    for times, name in ((actual, "delivered_to_mock"), (planned, "scheduled")):
        assert (max(times).date() - min(times).date()).days + 1 == report[name]["calendar_days"]
    checks = dict(
        delayed=sum(a > p for a, p in zip(actual, planned)),
        reordered=sum(r["sequence"] != r["planned_sequence"] for r in rows),
        consecutive_same_sender=sum(r["mailbox"] == s["mailbox"] for r, s in zip(rows, rows[1:])),
        deferrals=sum(int(r["deferrals"]) for r in rows),
    )
    assert all(report[k] == v for k, v in checks.items())
    if build in ("610.7", "610.8"):
        assert not any(checks.values())
    print(build, checks)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Enable assertions")
    for build in ("610.5", "610.7"):
        check(build)
