"""Scheduled presets: which schedules are due right now (no Qt - the UI runs this every 30 s).

A start fires once per day when the clock is past its time (within 15 minutes, so a PC that wakes up a bit
late still runs it, but one that was off all evening does not start a farm at midnight). A stop works the same
way; a stop time earlier than the start time means the next morning (18:00 -> 02:00).
"""

import time
from datetime import date, timedelta
from typing import List, Tuple

from .models import Schedule

GRACE_MIN = 15


def _minutes(hhmm: str) -> int:
    h, _, m = (hhmm or "").partition(":")
    return int(h) * 60 + int(m)


def valid(hhmm: str) -> bool:
    try:
        v = _minutes(hhmm)
        return 0 <= v < 24 * 60 and len(hhmm.split(":")[1]) == 2
    except (ValueError, IndexError):
        return False


def _fires(cur: int, today: date, at: int, days: List[int], last: str, overnight: bool = False) -> str:
    """The day ("2026-12-26") a time of day fires for now, or "". Also looks at yesterday: 23:55 checked at 00:05
    is 10 minutes late, not a day early. overnight: a stop that belongs to the start of the day before."""
    for back in (0, 1):
        day = today - timedelta(days=back)
        run_day = day - timedelta(days=1) if overnight else day
        if 0 <= cur - at + back * 24 * 60 <= GRACE_MIN and run_day.weekday() in days and last != day.isoformat():
            return day.isoformat()
    return ""


def due(schedules: List[Schedule], now: float = None) -> List[Tuple[Schedule, str]]:
    """-> [(schedule, "start" | "stop")] that should fire now. Marks them as fired for today."""
    t = time.localtime(now if now is not None else time.time())
    today = date(t.tm_year, t.tm_mon, t.tm_mday)
    cur = t.tm_hour * 60 + t.tm_min
    out = []
    for s in schedules:
        if not s.enabled or not valid(s.start):
            continue
        st = _minutes(s.start)
        day = _fires(cur, today, st, s.days, s.last_start)
        if day:
            s.last_start = day
            out.append((s, "start"))
        if s.stop and valid(s.stop):
            sp = _minutes(s.stop)
            # sp <= st: 18:00 -> 02:00, the stop belongs to yesterday's start
            # (also when the accounts were started by hand: "stop at 02:00" means stop at 02:00)
            day = _fires(cur, today, sp, s.days, s.last_stop, overnight=sp <= st)
            if day:
                s.last_stop = day
                out.append((s, "stop"))
    return out
