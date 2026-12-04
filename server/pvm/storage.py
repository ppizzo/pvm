"""SQLite storage: schema, tiered retention, daily summaries and queries."""

from __future__ import annotations

import calendar
import logging
import sqlite3
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Iterator
from zoneinfo import ZoneInfo

from .energy import day_bounds_utc, local_day
from .protocol import Details, Totals

logger = logging.getLogger("pvm.storage")

SCHEMA_VERSION = "2"

REFERENCE_MONTHS = [
    (1, 11066, 343.032),
    (2, 13632, 395.323),
    (3, 19130, 593.028),
    (4, 22134, 664.007),
    (5, 26207, 812.403),
    (6, 27673, 830.184),
    (7, 28052, 869.609),
    (8, 25347, 785.771),
    (9, 20652, 619.555),
    (10, 16265, 504.218),
    (11, 11874, 356.208),
    (12, 9257, 286.971),
]

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS measurements (
  ts INTEGER PRIMARY KEY,
  status INTEGER,
  pv_voltage_v REAL, pv_current_a REAL, pv_power_w REAL,
  grid_voltage_v REAL, grid_current_a REAL, delivered_power_w REAL,
  device_temperature_c REAL,
  energy_wh REAL,
  raw_yield_wh REAL,
  resolution INTEGER NOT NULL DEFAULT 10
);
CREATE TABLE IF NOT EXISTS daily_summary (
  day TEXT PRIMARY KEY,
  energy_wh REAL NOT NULL DEFAULT 0,
  peak_delivered_w REAL,
  peak_pv_w REAL
);
CREATE TABLE IF NOT EXISTS reference_month (
  month INTEGER PRIMARY KEY CHECK (month BETWEEN 1 AND 12),
  daily_wh REAL NOT NULL,
  monthly_kwh REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS import_log (
  source TEXT PRIMARY KEY,
  last_rowid INTEGER NOT NULL DEFAULT 0,
  last_timestamp TEXT,
  complete INTEGER NOT NULL DEFAULT 0
);
"""


class Storage:
    def __init__(
        self,
        db_path: str,
        tz: ZoneInfo,
        raw_retention_days: int = 90,
        minute_retention_days: int = 730,
        maintenance_enabled: bool = True,
    ) -> None:
        self.db_path = db_path
        self.tz = tz
        self.raw_retention_days = raw_retention_days
        self.minute_retention_days = minute_retention_days
        self.maintenance_enabled = maintenance_enabled

    # -- connections -----------------------------------------------------

    def _connect(self, *, writer: bool = False) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=5, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000")
        if writer:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA cache_size=-8000")
            conn.execute("PRAGMA temp_store=MEMORY")
        return conn

    def init(self) -> None:
        conn = self._connect(writer=True)
        try:
            conn.executescript(SCHEMA_SQL)
            self._seed_reference(conn)
            version = self.meta_get("schema_version", conn=conn)
            if version is None:
                self.meta_set("schema_version", SCHEMA_VERSION, conn=conn)
            elif version != SCHEMA_VERSION:
                raise RuntimeError(
                    f"{self.db_path}: unsupported schema version {version!r} "
                    f"(expected {SCHEMA_VERSION!r}); no migration path"
                )
            if self.meta_get("inverter_type", conn=conn) is None:
                self.meta_set("inverter_type", "SP4600", conn=conn)
            now = int(time.time())
            if self.meta_get("raw_compacted_until", conn=conn) is None:
                self.meta_set(
                    "raw_compacted_until",
                    now - self.raw_retention_days * 86400,
                    conn=conn,
                )
            if self.meta_get("minute_compacted_until", conn=conn) is None:
                self.meta_set(
                    "minute_compacted_until",
                    now - self.minute_retention_days * 86400,
                    conn=conn,
                )
        finally:
            conn.close()

    def writer(self) -> sqlite3.Connection:
        return self._connect(writer=True)

    def read(self) -> sqlite3.Connection:
        return self._connect()

    @contextmanager
    def _tx(self, conn: sqlite3.Connection) -> Iterator[None]:
        conn.execute("BEGIN")
        try:
            yield
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        else:
            conn.execute("COMMIT")

    @contextmanager
    def transaction(self, conn: sqlite3.Connection) -> Iterator[None]:
        """Explicit transaction for importers and batched writes."""
        with self._tx(conn):
            yield

    def _seed_reference(self, conn: sqlite3.Connection) -> None:
        count = conn.execute("SELECT COUNT(*) FROM reference_month").fetchone()[0]
        if count == 0:
            conn.executemany(
                "INSERT INTO reference_month (month, daily_wh, monthly_kwh) "
                "VALUES (?, ?, ?)",
                REFERENCE_MONTHS,
            )

    # -- writes ----------------------------------------------------------

    def insert_frame(
        self, conn: sqlite3.Connection, ts: int, d: Details, effective_wh: float
    ) -> None:
        conn.execute(
            """
            INSERT OR IGNORE INTO measurements
              (ts, status, pv_voltage_v, pv_current_a, pv_power_w,
               grid_voltage_v, grid_current_a, delivered_power_w,
               device_temperature_c, energy_wh, raw_yield_wh, resolution)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 10)
            """,
            (
                ts,
                d.status_code,
                d.pv_voltage_v,
                d.pv_current_a,
                d.pv_power_w,
                d.grid_voltage_v,
                d.grid_current_a,
                d.delivered_power_w,
                d.device_temperature_c,
                effective_wh,
                d.raw_yield_wh,
            ),
        )
        self.upsert_daily(
            conn,
            local_day(ts, self.tz),
            effective_wh,
            d.delivered_power_w,
            d.pv_power_w,
        )

    def upsert_daily(
        self,
        conn: sqlite3.Connection,
        day: date | str,
        energy_wh: float,
        peak_delivered_w: float | None,
        peak_pv_w: float | None,
    ) -> None:
        day_str = day.isoformat() if isinstance(day, date) else str(day)
        conn.execute(
            """
            INSERT INTO daily_summary (day, energy_wh, peak_delivered_w, peak_pv_w)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(day) DO UPDATE SET
              energy_wh = MAX(daily_summary.energy_wh, excluded.energy_wh),
              peak_delivered_w = MAX(
                COALESCE(daily_summary.peak_delivered_w, 0),
                COALESCE(excluded.peak_delivered_w, 0)),
              peak_pv_w = MAX(
                COALESCE(daily_summary.peak_pv_w, 0),
                COALESCE(excluded.peak_pv_w, 0))
            """,
            (day_str, energy_wh, peak_delivered_w, peak_pv_w),
        )

    def recompute_daily(
        self, day: date, conn: sqlite3.Connection | None = None
    ) -> None:
        own = conn is None
        if own:
            conn = self._connect(writer=True)
        try:
            start, end = day_bounds_utc(day, self.tz)
            row = conn.execute(
                """
                SELECT COUNT(*) AS n, MAX(energy_wh) AS energy,
                       MAX(delivered_power_w) AS peak_delivered,
                       MAX(pv_power_w) AS peak_pv
                FROM measurements WHERE ts >= ? AND ts < ?
                """,
                (start, end),
            ).fetchone()
            if row["n"]:
                self.upsert_daily(
                    conn, day, row["energy"] or 0.0, row["peak_delivered"], row["peak_pv"]
                )
        finally:
            if own:
                conn.close()

    def meta_get(
        self, key: str, conn: sqlite3.Connection | None = None, default=None
    ):
        own = conn is None
        if own:
            conn = self._connect()
        try:
            row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
            return row["value"] if row is not None else default
        finally:
            if own:
                conn.close()

    def meta_set(self, key: str, value: str, conn: sqlite3.Connection | None = None) -> None:
        own = conn is None
        if own:
            conn = self._connect(writer=True)
        try:
            conn.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, str(value)),
            )
        finally:
            if own:
                conn.close()

    def lifetime_from_totals(self, conn: sqlite3.Connection, totals: Totals) -> None:
        self.meta_set("lifetime_kwh", f"{totals.lifetime_kwh:.1f}", conn=conn)
        self.meta_set("lifetime_running_hours", totals.lifetime_running_hours, conn=conn)

    # -- reads -----------------------------------------------------------

    def latest(self) -> dict | None:
        conn = self.read()
        try:
            row = conn.execute(
                "SELECT * FROM measurements ORDER BY ts DESC LIMIT 1"
            ).fetchone()
            return dict(row) if row is not None else None
        finally:
            conn.close()

    def day_summary(self, day: date | str) -> dict | None:
        day_str = day.isoformat() if isinstance(day, date) else str(day)
        conn = self.read()
        try:
            row = conn.execute(
                "SELECT * FROM daily_summary WHERE day = ?", (day_str,)
            ).fetchone()
            return dict(row) if row is not None else None
        finally:
            conn.close()

    def day_points(self, day: date) -> tuple[list[dict], int]:
        today = datetime.now(self.tz).date()
        step = 120 if day >= today - timedelta(days=730) else 300
        start, end = day_bounds_utc(day, self.tz)
        conn = self.read()
        try:
            rows = conn.execute(
                """
                SELECT ts - (ts % ?) AS b,
                       AVG(pv_power_w) AS pv_power_w,
                       AVG(delivered_power_w) AS power_w,
                       AVG(device_temperature_c) AS temperature_c,
                       MAX(energy_wh) AS energy_wh
                FROM measurements
                WHERE ts >= ? AND ts < ?
                GROUP BY b ORDER BY b
                """,
                (step, start, end),
            ).fetchall()
        finally:
            conn.close()
        points = []
        for row in rows:
            local = datetime.fromtimestamp(row["b"], self.tz)
            energy = row["energy_wh"]
            points.append(
                {
                    "time": local.strftime("%H:%M"),
                    "power_w": row["power_w"],
                    "pv_power_w": row["pv_power_w"],
                    "temperature_c": row["temperature_c"],
                    "energy_kwh": (energy / 1000.0) if energy is not None else None,
                }
            )
        return points, step

    def _reference(self, conn: sqlite3.Connection, month: int) -> tuple[float, float]:
        row = conn.execute(
            "SELECT daily_wh, monthly_kwh FROM reference_month WHERE month = ?",
            (month,),
        ).fetchone()
        if row is None:
            raise RuntimeError(f"{self.db_path}: reference_month has no row for {month}")
        return row["daily_wh"], row["monthly_kwh"]

    def reference(self, month: int) -> tuple[float, float]:
        conn = self.read()
        try:
            return self._reference(conn, month)
        finally:
            conn.close()

    def month_data(self, year_month: str) -> dict:
        year, month = (int(part) for part in year_month.split("-"))
        last_day = calendar.monthrange(year, month)[1]
        first = date(year, month, 1)
        last = date(year, month, last_day)
        conn = self.read()
        try:
            daily_wh, monthly_kwh = self._reference(conn, month)
            rows = conn.execute(
                "SELECT day, energy_wh, peak_delivered_w FROM daily_summary "
                "WHERE day >= ? AND day <= ? ORDER BY day",
                (first.isoformat(), last.isoformat()),
            ).fetchall()
        finally:
            conn.close()
        by_day = {row["day"]: row for row in rows}
        reference_kwh = daily_wh / 1000.0
        days = []
        total = 0.0
        for day_number in range(1, last_day + 1):
            day_str = date(year, month, day_number).isoformat()
            row = by_day.get(day_str)
            production = row["energy_wh"] / 1000.0 if row is not None else None
            if production is not None:
                total += production
            days.append(
                {
                    "date": day_str,
                    "production_kwh": production,
                    "reference_kwh": reference_kwh,
                    "peak_power_w": row["peak_delivered_w"] if row is not None else None,
                }
            )
        return {
            "month": f"{year:04d}-{month:02d}",
            "days": days,
            "reference_daily_kwh": reference_kwh,
            "reference_month_kwh": monthly_kwh,
            "total_kwh": total,
        }

    def year_data(self, year: int) -> dict:
        conn = self.read()
        try:
            rows = conn.execute(
                "SELECT substr(day, 1, 7) AS month, SUM(energy_wh) AS energy_wh "
                "FROM daily_summary WHERE day >= ? AND day <= ? GROUP BY 1",
                (f"{year:04d}-01-01", f"{year:04d}-12-31"),
            ).fetchall()
            references = {
                row["month"]: row["monthly_kwh"]
                for row in conn.execute(
                    "SELECT month, monthly_kwh FROM reference_month"
                ).fetchall()
            }
        finally:
            conn.close()
        by_month = {row["month"]: row["energy_wh"] for row in rows}
        months = []
        total = 0.0
        for month in range(1, 13):
            key = f"{year:04d}-{month:02d}"
            energy = by_month.get(key)
            production = energy / 1000.0 if energy is not None else None
            if production is not None:
                total += production
            months.append(
                {
                    "month": month,
                    "production_kwh": production,
                    "reference_kwh": references.get(month, 0.0),
                }
            )
        return {
            "year": year,
            "months": months,
            "total_kwh": total,
            "reference_total_kwh": sum(references.values()),
        }

    def coverage(self) -> dict:
        conn = self.read()
        try:
            row = conn.execute(
                "SELECT MIN(day) AS first_day, MAX(day) AS last_day FROM daily_summary"
            ).fetchone()
            return {"first_day": row["first_day"], "last_day": row["last_day"]}
        finally:
            conn.close()

    # -- maintenance -----------------------------------------------------

    def run_maintenance(self, conn: sqlite3.Connection, now: int) -> None:
        if not self.maintenance_enabled:
            return
        cutoff_raw = now - self.raw_retention_days * 86400
        cutoff_min = now - self.minute_retention_days * 86400
        self._compact(
            conn,
            "raw_compacted_until",
            cutoff_raw,
            source_resolution=10,
            target_resolution=60,
            bucket=60,
        )
        self._compact(
            conn,
            "minute_compacted_until",
            cutoff_min,
            source_resolution=60,
            target_resolution=300,
            bucket=300,
        )

    def _compact(
        self,
        conn: sqlite3.Connection,
        meta_key: str,
        cutoff: int,
        *,
        source_resolution: int,
        target_resolution: int,
        bucket: int,
    ) -> None:
        watermark = int(self.meta_get(meta_key, conn=conn) or 0)
        # Work on complete buckets only: a chunk boundary inside a bucket
        # would replace a full average with a partial one.
        start = watermark - (watermark % bucket)
        limit = cutoff - (cutoff % bucket)
        if start >= limit:
            return
        inserted_total = 0
        deleted_total = 0
        while start < limit:
            end = min(limit, start + 86400)
            with self._tx(conn):
                inserted = conn.execute(
                    """
                    INSERT OR REPLACE INTO measurements
                      (ts, status, pv_voltage_v, pv_current_a, pv_power_w,
                       grid_voltage_v, grid_current_a, delivered_power_w,
                       device_temperature_c, energy_wh, raw_yield_wh, resolution)
                    SELECT ts - (ts % ?), MAX(status), AVG(pv_voltage_v),
                           AVG(pv_current_a), AVG(pv_power_w), AVG(grid_voltage_v),
                           AVG(grid_current_a), AVG(delivered_power_w),
                           AVG(device_temperature_c), MAX(energy_wh),
                           MAX(raw_yield_wh), ?
                    FROM measurements
                    WHERE resolution = ? AND ts >= ? AND ts < ?
                    GROUP BY ts - (ts % ?)
                    """,
                    (bucket, target_resolution, source_resolution, start, end, bucket),
                ).rowcount
                deleted = conn.execute(
                    "DELETE FROM measurements WHERE resolution = ? "
                    "AND ts >= ? AND ts < ?",
                    (source_resolution, start, end),
                ).rowcount
                self.meta_set(meta_key, str(end), conn=conn)
            inserted_total += inserted
            deleted_total += deleted
            start = end
        logger.info(
            "compacted resolution %ss before %s: %s rows in, %s rows out",
            source_resolution,
            cutoff,
            deleted_total,
            inserted_total,
        )
