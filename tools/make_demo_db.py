#!/usr/bin/env python3
"""Create a deterministic demo database for local UI/API verification."""

from __future__ import annotations

import argparse
import math
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "server"))

from pvm.storage import Storage  # noqa: E402

PEAK_W = 4200.0
SAMPLE_SECONDS = 10
START_HOUR = 5
END_HOUR = 22


def solar_power(hour: float) -> float:
    if hour < START_HOUR or hour > END_HOUR:
        return 0.0
    if hour <= 13:
        x = (hour - START_HOUR) / (13 - START_HOUR)
    else:
        x = (END_HOUR - hour) / (END_HOUR - 13)
    return max(0.0, PEAK_W * math.sin(math.pi * x / 2) ** 3.0)


def build_day(day: date, tz: ZoneInfo) -> tuple[list[tuple], float, float, float]:
    rows: list[tuple] = []
    energy_wh = 0.0
    peak_delivered = 0.0
    peak_pv = 0.0
    start = datetime.combine(day, time(START_HOUR, 0), tzinfo=tz)
    total_seconds = (END_HOUR - START_HOUR) * 3600
    for offset in range(0, total_seconds + SAMPLE_SECONDS, SAMPLE_SECONDS):
        moment = start + timedelta(seconds=offset)
        hour = moment.hour + moment.minute / 60 + moment.second / 3600
        pv_power = solar_power(hour)
        delivered = pv_power * 0.96
        energy_wh += pv_power * SAMPLE_SECONDS / 3600
        peak_delivered = max(peak_delivered, delivered)
        peak_pv = max(peak_pv, pv_power)
        pv_voltage = 300.0 + 100.0 * pv_power / PEAK_W
        pv_current = pv_power / pv_voltage if pv_voltage else 0.0
        grid_voltage = 230.0 + 1.5 * math.sin(offset / 3600.0)
        grid_current = delivered / grid_voltage
        temperature = 12.0 + 26.0 * pv_power / PEAK_W
        rows.append(
            (
                int(moment.timestamp()),
                4 if pv_power > 0 else 1,
                round(pv_voltage, 1),
                round(pv_current, 2),
                round(pv_power, 0),
                round(grid_voltage, 1),
                round(grid_current, 2),
                round(delivered, 0),
                round(temperature, 0),
                round(energy_wh, 2),
                round(energy_wh, 2),
                10,
            )
        )
    return rows, energy_wh, peak_delivered, peak_pv


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default="/tmp/pvm-demo.db")
    parser.add_argument("--date", default=date.today().isoformat(), help="last day (YYYY-MM-DD)")
    parser.add_argument("--days", type=int, default=3)
    parser.add_argument("--timezone", default="Europe/Rome")
    args = parser.parse_args(argv)

    out = Path(args.out)
    for suffix in ("", "-wal", "-shm"):
        try:
            Path(f"{out}{suffix}").unlink()
        except FileNotFoundError:
            pass
    out.parent.mkdir(parents=True, exist_ok=True)
    last_day = date.fromisoformat(args.date)
    tz = ZoneInfo(args.timezone)
    storage = Storage(str(out), tz, maintenance_enabled=False)
    storage.init()
    conn = storage.writer()
    total_rows = 0
    try:
        with storage.transaction(conn):
            for offset in range(args.days - 1, -1, -1):
                day = last_day - timedelta(days=offset)
                rows, energy_wh, peak_delivered, peak_pv = build_day(day, tz)
                conn.executemany(
                    """
                    INSERT OR REPLACE INTO measurements
                      (ts, status, pv_voltage_v, pv_current_a, pv_power_w,
                       grid_voltage_v, grid_current_a, delivered_power_w,
                       device_temperature_c, energy_wh, raw_yield_wh, resolution)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    rows,
                )
                storage.upsert_daily(
                    conn, day, energy_wh, peak_delivered, peak_pv
                )
                total_rows += len(rows)
            storage.meta_set("lifetime_kwh", "6926.5", conn=conn)
            storage.meta_set("lifetime_running_hours", "4359:19", conn=conn)
    finally:
        conn.close()
    first_day = last_day - timedelta(days=args.days - 1)
    print(
        f"Wrote {total_rows} rows to {out} "
        f"({first_day.isoformat()}..{last_day.isoformat()})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
