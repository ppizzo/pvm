"""Local-day boundaries and daily energy accumulation."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

RESET_THRESHOLD_WH = 5.0


def local_day(ts: int, tz: ZoneInfo) -> date:
    return datetime.fromtimestamp(ts, tz).date()


def day_bounds_utc(day: date, tz: ZoneInfo) -> tuple[int, int]:
    """Return [start, end) epoch seconds for a Europe/Rome calendar day.

    Constructing midnight from the local date lets zoneinfo pick the correct
    offset on both sides of a DST transition, so days are 23 or 25 hours long
    when they need to be.
    """
    start = datetime.combine(day, time.min, tzinfo=tz).timestamp()
    end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=tz).timestamp()
    return int(start), int(end)


@dataclass
class DailyEnergyTracker:
    """Turn the inverter's resettable daily counter into a monotonic value."""

    day: date
    offset_wh: float = 0.0
    last_effective_wh: float = 0.0

    def update(self, day: date, raw_wh: float) -> float:
        if day != self.day:
            self.day = day
            self.offset_wh = 0.0
            self.last_effective_wh = 0.0

        effective = raw_wh + self.offset_wh
        if effective < self.last_effective_wh - RESET_THRESHOLD_WH:
            # The inverter counter restarted (e.g. after a power cycle):
            # continue from where the stored day left off.
            self.offset_wh = self.last_effective_wh
            effective = raw_wh + self.offset_wh

        self.last_effective_wh = max(self.last_effective_wh, effective)
        return self.last_effective_wh
