"""Shared sender-local calendar rules, independent of the dispatch engine."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import re
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from app.config import get_settings

if TYPE_CHECKING:
    from app.models import SenderAccount


def sender_timezone(sender: SenderAccount) -> ZoneInfo:
    """Return the sender-local timezone, retaining the app timezone for legacy rows."""
    timezone_name = (sender.send_timezone or get_settings().app_timezone).strip()
    try:
        return ZoneInfo(timezone_name)
    except Exception:
        return ZoneInfo(get_settings().app_timezone)


def validate_sender_timezone(value: str) -> str:
    timezone_name = (value or "").strip()
    if not timezone_name:
        raise ValueError("Sender timezone is required.")
    try:
        ZoneInfo(timezone_name)
    except Exception as exc:
        raise ValueError(
            "Sender timezone must be a valid IANA name, such as Europe/London."
        ) from exc
    return timezone_name


def _parse_window_time(value: str):
    value = value.strip()
    for fmt in ("%H:%M", "%H:%M:%S"):
        try:
            return datetime.strptime(value, fmt).time()
        except ValueError:
            continue
    raise ValueError("Each send window must use HH:MM-HH:MM format.")


def parse_sender_windows_text(
    value: str, *, fallback_start=None, fallback_end=None
) -> str:
    raw = (value or "").replace("\n", ",").strip(" ,")
    if not raw:
        if fallback_start is None or fallback_end is None:
            raise ValueError("At least one send window is required.")
        raw = f"{fallback_start.strftime('%H:%M')}-{fallback_end.strftime('%H:%M')}"
    windows: list[tuple[object, object]] = []
    for entry in [part.strip() for part in raw.split(",") if part.strip()]:
        match = re.fullmatch(
            r"(\d{1,2}:\d{2}(?::\d{2})?)\s*-\s*(\d{1,2}:\d{2}(?::\d{2})?)", entry
        )
        if not match:
            raise ValueError(
                "Use comma-separated daytime windows, for example 09:30-11:30, 14:00-16:30."
            )
        start, end = (
            _parse_window_time(match.group(1)),
            _parse_window_time(match.group(2)),
        )
        if start >= end:
            raise ValueError(
                "Multiple send windows must be daytime ranges with start before end."
            )
        windows.append((start, end))
    if not windows or len(windows) > 8:
        raise ValueError("Configure between 1 and 8 send windows.")
    windows.sort(key=lambda item: item[0])
    for previous, current in zip(windows, windows[1:]):
        if current[0] <= previous[1]:
            raise ValueError("Send windows cannot overlap or touch.")
    return json.dumps(
        [
            {"start": start.strftime("%H:%M"), "end": end.strftime("%H:%M")}
            for start, end in windows
        ],
        separators=(",", ":"),
    )


def sender_windows(sender: SenderAccount) -> list[tuple[object, object]]:
    try:
        payload = json.loads(sender.send_windows_json or "")
        if isinstance(payload, list) and payload:
            parsed = [
                (_parse_window_time(item["start"]), _parse_window_time(item["end"]))
                for item in payload
            ]
            if all(start < end for start, end in parsed):
                return sorted(parsed, key=lambda item: item[0])
    except (TypeError, ValueError, KeyError, json.JSONDecodeError):
        pass
    return [(sender.window_start, sender.window_end)]


def format_sender_windows(sender: SenderAccount) -> str:
    return ", ".join(
        f"{start.strftime('%H:%M')}-{end.strftime('%H:%M')}"
        for start, end in sender_windows(sender)
    )


def _sender_day_bounds(
    sender: SenderAccount, instant: datetime
) -> tuple[datetime, datetime]:
    local = instant.astimezone(sender_timezone(sender))
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0, fold=0)
    return midnight.astimezone(timezone.utc), (midnight + timedelta(days=1)).astimezone(
        timezone.utc
    )
