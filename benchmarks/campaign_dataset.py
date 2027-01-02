"""Offline campaign fixture for Workbench. No application imports, disk writes or network.

Iterate campaign() for 1,000 positive examples, or replay sample(478) directly.
sample(1, "broken") is a separate rejection case. Keep only the current message
in memory, particularly when requesting a full campaign in "large" mode.
"""
from __future__ import annotations

import base64
from collections.abc import Iterator
from dataclasses import dataclass, field
from functools import lru_cache
import hashlib
from html import escape
from struct import pack
import zlib


_MIX = ("shared",) * 3 + ("grouped",) * 2 + ("unique",) * 2 + ("multi",) * 2 + ("plain",)
MODES = (*dict.fromkeys(_MIX), "large", "broken", "mixed")
_NAMES = ("Alex", "Jordan", "Robin", "Taylor", "Jamie", "Chris", "Sam", "Avery")
_ROLES = ("operations", "sales", "procurement", "service", "maintenance", "equipment", "training")
_SEGMENTS = (
    ("sports grounds", "working around match schedules"),
    ("municipal parks", "keeping paths clear for visitors"),
    ("golf courses", "finishing before the first tee time"),
    ("school campuses", "planning work around morning arrivals"),
    ("community gardens", "protecting planted borders during mowing"),
)


@dataclass(frozen=True, slots=True)
class Sample:
    index: int
    mode: str
    sender_id: int
    sender: str
    recipient: str
    company: str
    first_name: str
    subject: str
    opening: str
    body_text: str
    body_html: str = field(repr=False)
    images: tuple[bytes, ...] = field(repr=False)

    @property
    def image_sha256(self) -> tuple[str, ...]:
        """In HTML order, with duplicates. For broken HTML this identifies the original PNG."""
        return tuple(hashlib.sha256(image).hexdigest() for image in self.images)


def _chunk(tag: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(data, zlib.crc32(tag))
    return pack(">I", len(data)) + tag + data + pack(">I", crc)


def _png(key: str, width: int, height: int) -> bytes:
    """Deterministic RGB noise, with one filter byte per row and no dummy padding."""
    stride = width * 3
    pixels = hashlib.shake_256(key.encode("ascii")).digest(stride * height)
    rows = b"".join(b"\0" + pixels[n:n + stride] for n in range(0, len(pixels), stride))
    header = pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", header)
            + _chunk(b"IDAT", zlib.compress(rows, 0)) + _chunk(b"IEND", b""))


@lru_cache(maxsize=1 + len(_SEGMENTS))
def _stock(key: str) -> bytes:
    # Only the shared image and the five segment images survive between calls.
    return _png(key, 160, 160)


def _images(index: int, mode: str, segment: str) -> tuple[bytes, ...]:
    if mode == "plain":
        return ()
    if mode == "large":
        return (_png(f"large-{index}", 1024, 1024),)
    if mode in {"shared", "broken"}:
        return (_stock("shared"),)
    if mode == "grouped":
        return (_stock(segment),)
    individual = _png(f"individual-{index}", 160, 160)
    if mode == "unique":
        return (individual,)
    return _stock("shared"), _stock(segment), individual, _stock("shared")


def sample(i: int, mode: str = "mixed") -> Sample:
    """One-based lookup. Mixed rotates groups of four so each mailbox sees each common case."""
    if type(i) is not int or not 1 <= i <= 1000 or mode not in MODES:
        raise ValueError("Expected recipient 1..1000 and a supported campaign mode")
    if mode == "mixed":
        mode = "large" if i in (478, 999) else _MIX[((i - 1) // 4) % len(_MIX)]
    sender = (i - 1) % 4 + 1
    company = f"Fieldcraft {i:04d}"
    first = _NAMES[i % len(_NAMES)]
    segment, challenge = _SEGMENTS[i % len(_SEGMENTS)]
    role = _ROLES[(i // len(_SEGMENTS)) % len(_ROLES)]
    opening = (f"How does the {role} team at {company} approach {challenge} "
               f"when helping customers maintain {segment}?")
    paragraphs = (
        f"Hello {first},",
        opening,
        "We could bring an autonomous mower to a site you select and compare one pass "
        "with your current routine. Together we would measure coverage, time spent on edges "
        "and how often an operator needs to step in.",
        "After the demonstration, we would share a short report that your colleagues could "
        "use to decide whether a longer trial makes sense.",
        "Would you have fifteen minutes next week to discuss a practical location?",
        "Best wishes, Morgan",
    )
    images = _images(i, mode, segment)
    parts = [f"<p>{escape(p)}</p>" for p in paragraphs]
    for n, image in enumerate(images, 1):
        payload = base64.b64encode(image).decode("ascii")
        if mode == "broken":
            payload = payload[:32] + "!" + payload[33:]
        parts.insert(-1, f'<img alt="Sample {n}" src="data:image/png;base64,{payload}">')
    return Sample(
        index=i, mode=mode, sender_id=sender, sender=f"outreach{sender}@lab.example.com",
        recipient=f"alex{i:04d}@dealer{i:04d}.example.com", company=company, first_name=first,
        subject=f"A site trial for {company}", opening=opening, body_text="\n\n".join(paragraphs),
        body_html="".join(parts), images=images,
    )


def campaign(mode: str = "mixed", count: int = 1000) -> Iterator[Sample]:
    """Return a lazy iterator over the first count recipients of the fixed roster."""
    if type(count) is not int or not 1 <= count <= 1000 or mode not in MODES:
        raise ValueError("Expected count 1..1000 and a supported campaign mode")
    return (sample(i, mode) for i in range(1, count + 1))
