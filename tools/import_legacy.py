#!/usr/bin/env python3
"""Import legacy PVM SQLite databases into the tiered PVM 2 database.

Sources are opened read-only. Archives are decompressed to a temporary file,
imported and deleted. The script is incremental and idempotent: re-running it
only adds rows after ``import_log.last_rowid`` and recomputes daily summaries.
"""

from __future__ import annotations

import argparse
import lzma
import shutil
import sqlite3
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "server"))

from pvm.storage import Storage  # noqa: E402

EXCLUDED = {
    "pvm-v2.db",
    "pvm-smoke.db",
    "pvm-broken.db",
    "pvm01.db.xz",
}

FIELDS = {
    "pv_voltage_v": "generator_voltage",
    "pv_current_a": "generator_current",
    "pv_power_w": "generator_power",
    "grid_voltage_v": "grid_voltage",
    "grid_current_a": "grid_current",
    "delivered_power_w": "delivered_power",
    "device_temperature_c": "device_temperature",
}

INSERT_SQL = """
INSERT OR IGNORE INTO measurements
  (ts, status, pv_voltage_v, pv_current_a, pv_power_w, grid_voltage_v,
   grid_current_a, delivered_power_w, device_temperature_c, energy_wh,
   raw_yield_wh, resolution)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""


@dataclass
class ImportStats:
    source: str
    rows_read: int = 0
    rows_inserted: int = 0
    first_day: date | None = None
    last_day: date | None = None
    detail_rows: int = 0
    total_rows: int = 0


def _open_readonly(path: Path) -> sqlite3.Connection:
    uri = f"file:{quote(str(path.resolve()))}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


def _table_names(conn: sqlite3.Connection) -> set[str]:
    return {
        row["name"]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }


def _to_float(value) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _parse_timestamp(value, tz: ZoneInfo) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=tz)
    return parsed


class _Bucket:
    __slots__ = ("status", "sums", "counts", "energy")

    def __init__(self) -> None:
        self.status: int | None = None
        self.sums = {field: 0.0 for field in FIELDS}
        self.counts = {field: 0 for field in FIELDS}
        self.energy: float | None = None

    def add(self, row: sqlite3.Row) -> None:
        for field, column in FIELDS.items():
            value = _to_float(row[column])
            if value is not None:
                self.sums[field] += value
                self.counts[field] += 1
        status = _to_float(row["status"])
        if status is not None:
            current = int(status)
            self.status = current if self.status is None else max(self.status, current)
        energy = _to_float(row["daily_yeld"])
        if energy is not None:
            self.energy = energy if self.energy is None else max(self.energy, energy)

    def values(self, ts: int, resolution: int) -> tuple:
        averaged = [
            (self.sums[field] / self.counts[field]) if self.counts[field] else None
            for field in FIELDS
        ]
        return (
            ts,
            self.status,
            *averaged,
            self.energy,
            self.energy,
            resolution,
        )


def _raw_values(ts: int, row: sqlite3.Row) -> tuple:
    values = []
    for field in FIELDS:
        values.append(_to_float(row[FIELDS[field]]))
    status = _to_float(row["status"])
    energy = _to_float(row["daily_yeld"])
    return (
        ts,
        int(status) if status is not None else None,
        *values,
        energy,
        energy,
        10,
    )


def _load_totals(source: sqlite3.Connection, tz: ZoneInfo) -> dict[date, sqlite3.Row]:
    totals: dict[date, sqlite3.Row] = {}
    for row in source.execute("SELECT * FROM daily_totals ORDER BY timestamp, rowid"):
        parsed = _parse_timestamp(row["timestamp"], tz)
        if parsed is not None:
            totals[parsed.date()] = row
    return totals


def _set_import_log(
    target: sqlite3.Connection,
    source: str,
    last_rowid: int,
    last_timestamp: str | None,
    complete: int,
) -> None:
    target.execute(
        """
        INSERT INTO import_log (source, last_rowid, last_timestamp, complete)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(source) DO UPDATE SET
          last_rowid = excluded.last_rowid,
          last_timestamp = excluded.last_timestamp,
          complete = excluded.complete
        """,
        (source, last_rowid, last_timestamp, complete),
    )


def _copy_reference(source: sqlite3.Connection, target: sqlite3.Connection) -> None:
    if "reference_production" not in _table_names(source):
        return
    rows = []
    for row in source.execute(
        "SELECT month, daily_production, monthly_production FROM reference_production"
    ):
        month = _to_float(row["month"])
        daily = _to_float(row["daily_production"])
        monthly = _to_float(row["monthly_production"])
        if month is not None and daily is not None and monthly is not None:
            rows.append((int(month), daily, monthly))
    if rows:
        target.executemany(
            "INSERT OR REPLACE INTO reference_month (month, daily_wh, monthly_kwh) "
            "VALUES (?, ?, ?)",
            rows,
        )


def _copy_lifetime(storage: Storage, source: sqlite3.Connection, target: sqlite3.Connection) -> None:
    if "daily_totals" not in _table_names(source):
        return
    row = source.execute(
        "SELECT total_delivered_power, total_running_hours FROM daily_totals "
        "ORDER BY timestamp DESC, rowid DESC LIMIT 1"
    ).fetchone()
    if row is None:
        return
    total = _to_float(row["total_delivered_power"])
    if total is not None:
        storage.meta_set("lifetime_kwh", f"{total:.1f}", conn=target)
    if row["total_running_hours"] is not None:
        storage.meta_set("lifetime_running_hours", str(row["total_running_hours"]), conn=target)


def _import_source(
    storage: Storage,
    target: sqlite3.Connection,
    path: Path,
    label: str,
    tz: ZoneInfo,
    now: int,
    *,
    archive: bool,
    allow_details: bool = True,
) -> ImportStats:
    source = _open_readonly(path)
    try:
        tables = _table_names(source)
        if not tables:
            raise sqlite3.DatabaseError(f"{path}: no tables")
        has_details = allow_details and "daily_details" in tables
        has_totals = "daily_totals" in tables
        if not has_details and not has_totals:
            raise sqlite3.DatabaseError(f"{path}: no daily_details or daily_totals")

        stats = ImportStats(source=label)
        totals_by_day = _load_totals(source, tz) if has_totals else {}
        stats.total_rows = len(totals_by_day)

        state = target.execute(
            "SELECT last_rowid FROM import_log WHERE source = ?", (label,)
        ).fetchone()
        last_rowid = int(state["last_rowid"]) if state is not None else 0
        last_timestamp: str | None = None

        raw_cutoff = now - storage.raw_retention_days * 86400
        minute_cutoff = now - storage.minute_retention_days * 86400

        def process_day(day: date, rows: list[tuple[int, sqlite3.Row]], end_rowid: int) -> None:
            nonlocal last_timestamp
            raw_rows: list[tuple] = []
            buckets: dict[tuple[int, int], _Bucket] = {}
            for ts, row in rows:
                if ts >= raw_cutoff:
                    raw_rows.append(_raw_values(ts, row))
                else:
                    bucket = 60 if ts >= minute_cutoff else 300
                    key = (bucket, ts - (ts % bucket))
                    buckets.setdefault(key, _Bucket()).add(row)
            before = target.total_changes
            with storage.transaction(target):
                if raw_rows:
                    target.executemany(INSERT_SQL, raw_rows)
                for (resolution, bucket_ts), bucket in buckets.items():
                    target.execute(
                        INSERT_SQL.replace("INSERT OR IGNORE", "INSERT OR REPLACE"),
                        bucket.values(bucket_ts, resolution),
                    )
                stats.rows_inserted += target.total_changes - before
                storage.recompute_daily(day, conn=target)
                summary = target.execute(
                    "SELECT 1 FROM daily_summary WHERE day = ?", (day.isoformat(),)
                ).fetchone()
                if summary is None:
                    totals = totals_by_day.get(day)
                    if totals is not None:
                        energy = _to_float(totals["daily_delivered_power"])
                        peak = _to_float(totals["daily_max_delivered_power"])
                        if energy is not None:
                            storage.upsert_daily(target, day, energy, peak, None)
                last_timestamp = rows[-1][1]["timestamp"]
                _set_import_log(target, label, end_rowid, last_timestamp, 0)
            if stats.first_day is None or day < stats.first_day:
                stats.first_day = day
            if stats.last_day is None or day > stats.last_day:
                stats.last_day = day

        if has_details:
            current_day: date | None = None
            day_rows: list[tuple[int, sqlite3.Row]] = []
            day_last_rowid = last_rowid
            last_seen_rowid = last_rowid
            cursor = source.execute(
                "SELECT rowid AS _rowid, * FROM daily_details WHERE rowid > ? "
                "ORDER BY rowid",
                (last_rowid,),
            )
            for row in cursor:
                stats.rows_read += 1
                stats.detail_rows += 1
                rowid = int(row["_rowid"])
                last_seen_rowid = rowid
                parsed = _parse_timestamp(row["timestamp"], tz)
                if parsed is None:
                    continue
                day = parsed.date()
                if current_day is not None and day != current_day:
                    process_day(current_day, day_rows, day_last_rowid)
                    day_rows = []
                current_day = day
                day_rows.append((int(parsed.timestamp()), row))
                day_last_rowid = rowid
                if stats.rows_read % 100_000 == 0:
                    print(f"  {stats.rows_read:,} rows read", flush=True)
            if current_day is not None and day_rows:
                process_day(current_day, day_rows, day_last_rowid)
            last_rowid = max(day_last_rowid, last_seen_rowid)

        # Days known only from daily_totals (or with no usable detail rows).
        with storage.transaction(target):
            for day, totals in sorted(totals_by_day.items()):
                summary = target.execute(
                    "SELECT 1 FROM daily_summary WHERE day = ?", (day.isoformat(),)
                ).fetchone()
                if summary is not None:
                    continue
                energy = _to_float(totals["daily_delivered_power"])
                peak = _to_float(totals["daily_max_delivered_power"])
                if energy is not None:
                    storage.upsert_daily(target, day, energy, peak, None)
                    if stats.first_day is None or day < stats.first_day:
                        stats.first_day = day
                    if stats.last_day is None or day > stats.last_day:
                        stats.last_day = day

        with storage.transaction(target):
            _copy_reference(source, target)
            _copy_lifetime(storage, source, target)
            _set_import_log(
                target, label, last_rowid, last_timestamp, 1 if archive else 0
            )
        return stats
    finally:
        source.close()


def _recover_database(path: Path, workdir: Path) -> Path | None:
    recovered = workdir / f"import-tmp-recovered-{path.name}"
    for suffix in ("", "-wal", "-shm"):
        try:
            Path(f"{recovered}{suffix}").unlink()
        except FileNotFoundError:
            pass
    try:
        dump = subprocess.run(
            ["sqlite3", str(path), ".recover"],
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["sqlite3", str(recovered)],
            input=dump.stdout,
            check=True,
            capture_output=True,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"  recovery failed for {path.name}: {exc}", flush=True)
        return None
    return recovered


def _extract_archive(path: Path, workdir: Path) -> Path:
    target = workdir / f"import-tmp-{path.name.removesuffix('.xz')}"
    required = int(path.stat().st_size * 1.3)
    free = shutil.disk_usage(workdir).free
    if free < required:
        raise OSError(
            f"not enough disk space for {path.name}: need {required} bytes, have {free}"
        )
    with lzma.open(path, "rb") as source, open(target, "wb") as destination:
        shutil.copyfileobj(source, destination, length=1024 * 1024)
    return target


def _remove_database(path: Path) -> None:
    for suffix in ("", "-wal", "-shm"):
        try:
            Path(f"{path}{suffix}").unlink()
        except FileNotFoundError:
            pass


def _discover(source_dir: Path) -> list[Path]:
    sources = []
    for path in sorted(source_dir.iterdir()):
        name = path.name
        if not path.is_file():
            continue
        if not name.startswith("pvm-"):
            continue
        if not (name.endswith(".db") or name.endswith(".db.xz")):
            continue
        if name in EXCLUDED:
            continue
        sources.append(path)
    return sources


def _is_complete(target: sqlite3.Connection, label: str) -> bool:
    row = target.execute(
        "SELECT complete FROM import_log WHERE source = ?", (label,)
    ).fetchone()
    return row is not None and bool(row["complete"])


def _gap_report(storage: Storage) -> None:
    coverage = storage.coverage()
    conn = storage.read()
    try:
        days = [
            date.fromisoformat(row["day"])
            for row in conn.execute("SELECT day FROM daily_summary ORDER BY day")
        ]
    finally:
        conn.close()
    print(
        f"Coverage: {coverage['first_day'] or 'none'} .. "
        f"{coverage['last_day'] or 'none'} ({len(days)} days)"
    )
    missing: set[date] = set()
    for previous, current in zip(days, days[1:]):
        cursor = previous.fromordinal(previous.toordinal() + 1)
        while cursor < current:
            missing.add(cursor)
            cursor = cursor.fromordinal(cursor.toordinal() + 1)
    if not missing:
        print("Coverage gaps: none")
        return
    years = sorted({day.year for day in missing})
    ranges: list[str] = []
    start = years[0]
    previous = years[0]
    for year in years[1:]:
        if year == previous + 1:
            previous = year
            continue
        ranges.append(str(start) if start == previous else f"{start}–{previous}")
        start = previous = year
    ranges.append(str(start) if start == previous else f"{start}–{previous}")
    print(f"Coverage gaps: {', '.join(ranges)}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-dir", default="/data", help="directory with legacy DBs")
    parser.add_argument("--target", default=None, help="target DB (default: <source-dir>/pvm-v2.db)")
    parser.add_argument("--source", action="append", default=None, help="explicit source file (repeatable)")
    parser.add_argument("--timezone", default="Europe/Rome")
    args = parser.parse_args(argv)

    source_dir = Path(args.source_dir)
    target_path = Path(args.target) if args.target else source_dir / "pvm-v2.db"
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tz = ZoneInfo(args.timezone)
    storage = Storage(str(target_path), tz)
    storage.init()
    target = storage.writer()
    now = int(time.time())

    sources = [Path(item) for item in args.source] if args.source else _discover(source_dir)
    if not sources:
        print(f"No legacy sources found in {source_dir}")
        target.close()
        return 1

    readable = 0
    for path in sources:
        label = path.name
        archive = label.endswith(".xz")
        if archive and _is_complete(target, label):
            print(f"{label}: already imported, skipping")
            readable += 1
            continue
        temp: Path | None = None
        try:
            db_path = path
            if archive:
                temp = _extract_archive(path, target_path.parent)
                db_path = temp
            try:
                stats = _import_source(
                    storage, target, db_path, label, tz, now, archive=archive
                )
            except sqlite3.DatabaseError as exc:
                print(f"{label}: {exc}; attempting sqlite3 .recover")
                recovered = _recover_database(db_path, target_path.parent)
                if recovered is None:
                    raise
                try:
                    try:
                        stats = _import_source(
                            storage, target, recovered, label, tz, now, archive=archive
                        )
                    except sqlite3.DatabaseError:
                        print(f"{label}: recovered details unusable; importing totals only")
                        stats = _import_source(
                            storage,
                            target,
                            recovered,
                            label,
                            tz,
                            now,
                            archive=archive,
                            allow_details=False,
                        )
                finally:
                    _remove_database(recovered)
            readable += 1
            print(
                f"{label}: {stats.rows_read} rows read, "
                f"{stats.rows_inserted} inserted, "
                f"{stats.first_day or 'n/a'}..{stats.last_day or 'n/a'}"
            )
        except (OSError, sqlite3.DatabaseError, lzma.LZMAError) as exc:
            print(f"{label}: cannot import: {exc}")
        finally:
            if temp is not None:
                _remove_database(temp)

    final_now = int(time.time())
    raw_until = final_now - 90 * 86400
    minute_until = final_now - 730 * 86400
    storage.meta_set("raw_compacted_until", str(raw_until - raw_until % 60))
    storage.meta_set(
        "minute_compacted_until", str(minute_until - minute_until % 300)
    )
    _gap_report(storage)
    target.close()
    return 0 if readable else 1


if __name__ == "__main__":
    raise SystemExit(main())
