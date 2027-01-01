"""Offline feasibility test only. No router, credentials, listener or network client."""

from dataclasses import dataclass
from typing import Callable


@dataclass
class Outbound:
    claim: Callable
    complete: Callable
    enabled: bool = False

    def once(self, summary):
        if not self.enabled:
            return
        job = self.claim()
        if not job:
            return
        if set(job) != {"id", "op"} or job["op"] != "queue_totals":
            raise ValueError("Unsupported job")
        identifier = job["id"]
        if (
            not isinstance(identifier, str)
            or not identifier.isascii()
            or not identifier.isalnum()
            or len(identifier) > 64
        ):
            raise ValueError("Invalid correlation id")
        counts = summary("queue", {})
        output = {k: counts.get(k, 0) for k in ("queued", "send_unknown")}
        if any(type(v) is not int or v < 0 for v in output.values()):
            raise ValueError("Invalid totals")
        self.complete(identifier, output)


def test():
    from unittest.mock import Mock

    jobs = [dict(id="job1", op="queue_totals"), {}, None]
    ack = Mock()
    claim = Mock(side_effect=jobs)
    source = Mock(
        return_value={"queued": 1, "send_unknown": 2, "address": "fixture@example.test"}
    )
    bridge = Outbound(claim, ack)
    bridge.once(source)
    claim.assert_not_called()
    bridge.enabled = True
    bridge.once(source)
    ack.assert_called_once_with("job1", {"queued": 1, "send_unknown": 2})
    bridge.once(source)
    for bad in (
        dict(id="job2", op="queue_approved"),
        dict(id="x", op="queue_totals", body="private"),
        dict(id="?", op="queue_totals"),
    ):
        bridge.claim = lambda: bad
        try:
            bridge.once(source)
        except ValueError:
            continue
        raise AssertionError("Unexpected access")
    source.assert_called_once_with("queue", {})
    print("Offline aggregate contract passed. No transport configured.")


if __name__ == "__main__":
    test()
