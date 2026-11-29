"""Pure date math for the weekly check-in schedule (kept separate so it's easy to test)."""
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo


def upcoming_due(now: datetime, due_day: int, due_time: time, tz: ZoneInfo) -> datetime:
    """The next deadline strictly after `now`."""
    now = now.astimezone(tz)
    days = (due_day - now.weekday()) % 7
    due = datetime.combine(now.date() + timedelta(days=days), due_time, tzinfo=tz)
    if due <= now:
        due = datetime.combine(due.date() + timedelta(days=7), due_time, tzinfo=tz)
    return due


def slot_before(due: datetime, day: int, at: time, tz: ZoneInfo) -> datetime:
    """The most recent `day`/`at` moment strictly before `due` (e.g. the Friday-noon ping)."""
    d = due.date() - timedelta(days=(due.weekday() - day) % 7)
    slot = datetime.combine(d, at, tzinfo=tz)
    if slot >= due:
        slot = datetime.combine(d - timedelta(days=7), at, tzinfo=tz)
    return slot


def iso(dt: datetime) -> str:
    """UTC ISO string with a Z suffix.

    Always includes microseconds: SQLite compares timestamps as strings, so every
    value must have the same width.
    """
    return dt.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def parse(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _clock(dt: datetime) -> str:
    return f"{dt.hour % 12 or 12}:{dt:%M} {'AM' if dt.hour < 12 else 'PM'}"


def fmt_due(dt: datetime, tz: ZoneInfo) -> str:
    """e.g. 'Saturday, Oct 24 at 11:00 AM'"""
    local = dt.astimezone(tz)
    return f"{local:%A, %b} {local.day} at {_clock(local)}"


def fmt_short(dt: datetime, tz: ZoneInfo) -> str:
    """e.g. 'Sat 10/24 11:00 AM'"""
    local = dt.astimezone(tz)
    return f"{local:%a} {local.month}/{local.day} {_clock(local)}"
