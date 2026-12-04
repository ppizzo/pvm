"""Legacy importer tiering, fallbacks, archive and idempotency."""

from __future__ import annotations

import importlib.util
import lzma
import sqlite3
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "import_legacy", ROOT / "tools" / "import_legacy.py"
)
assert SPEC and SPEC.loader
import_legacy = importlib.util.module_from_spec(SPEC)
sys.modules["import_legacy"] = import_legacy
SPEC.loader.exec_module(import_legacy)

ROME = ZoneInfo("Europe/Rome")

LEGACY_SCHEMA = """
CREATE TABLE daily_details (
  timestamp text, status integer, generator_voltage real,
  generator_current real, generator_power real, grid_voltage real,
  grid_current real, delivered_power real, device_temperature integer,
  daily_yeld real
);
CREATE TABLE daily_totals (
  timestamp text, daily_max_delivered_power real, daily_delivered_power real,
  total_delivered_power real, partial_delivered_power real,
  daily_running_hours text, total_running_hours text,
  partial_running_hours text
);
CREATE TABLE reference_production (
  month integer, daily_production real, monthly_production real
);
"""


def _timestamp(day: date, hour: int = 12, second: int = 0) -> str:
    return datetime.combine(day, time(hour, 0, second)).strftime("%Y-%m-%d %H:%M:%S")


def _create_legacy(path: Path, days: dict[date, list[float]], totals: dict[date, float]) -> None:
    conn = sqlite3.connect(path)
    try:
        conn.executescript(LEGACY_SCHEMA)
        for day, energies in days.items():
            for index, energy in enumerate(energies):
                conn.execute(
                    "INSERT INTO daily_details VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        _timestamp(day, second=index * 10),
                        4,
                        400.0,
                        5.0,
                        2000.0,
                        230.0,
                        8.7,
                        1900.0,
                        30,
                        energy,
                    ),
                )
        for day, energy in totals.items():
            conn.execute(
                "INSERT INTO daily_totals VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    _timestamp(day, hour=18),
                    4000.0,
                    energy,
                    85084.0,
                    energy,
                    "10:00",
                    "55264:17",
                    "10:00",
                ),
            )
        conn.execute(
            "INSERT INTO reference_production VALUES (6, 12345.0, 370.35)"
        )
        conn.commit()
    finally:
        conn.close()


def _rows(target: Path, sql: str) -> list[sqlite3.Row]:
    conn = sqlite3.connect(target)
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


def _run(tmp_path: Path, source: Path, target: Path) -> int:
    return import_legacy.main(
        [
            "--source-dir",
            str(tmp_path),
            "--source",
            str(source),
            "--target",
            str(target),
            "--timezone",
            "Europe/Rome",
        ]
    )


def test_import_tiers_totals_fallback_and_idempotency(tmp_path):
    today = date.today()
    recent = today - timedelta(days=1)
    middle = today - timedelta(days=100)
    old = today - timedelta(days=800)
    totals_only = today - timedelta(days=3)
    source = tmp_path / "pvm-2024.db"
    target = tmp_path / "pvm-v2.db"
    _create_legacy(
        source,
        {
            recent: [1000.0, 2000.0],
            middle: [3000.0, 4000.0],
            old: [5000.0, 6000.0],
        },
        {totals_only: 5000.0, old: 9999.0},
    )

    assert _run(tmp_path, source, target) == 0

    resolutions = {
        row["resolution"]: row["n"]
        for row in _rows(
            target,
            "SELECT resolution, COUNT(*) AS n FROM measurements GROUP BY resolution",
        )
    }
    assert resolutions == {10: 2, 60: 1, 300: 1}

    summaries = {
        row["day"]: (row["energy_wh"], row["peak_delivered_w"])
        for row in _rows(target, "SELECT * FROM daily_summary")
    }
    assert summaries[recent.isoformat()] == (2000.0, 1900.0)
    assert summaries[middle.isoformat()] == (4000.0, 1900.0)
    assert summaries[old.isoformat()] == (6000.0, 1900.0)
    assert summaries[totals_only.isoformat()] == (5000.0, 4000.0)

    reference = _rows(
        target, "SELECT daily_wh, monthly_kwh FROM reference_month WHERE month = 6"
    )
    assert reference[0]["daily_wh"] == 12345.0
    assert reference[0]["monthly_kwh"] == 370.35

    meta = {
        row["key"]: row["value"]
        for row in _rows(target, "SELECT key, value FROM meta")
    }
    assert meta["lifetime_kwh"] == "85084.0"
    assert meta["lifetime_running_hours"] == "55264:17"

    log = _rows(target, "SELECT * FROM import_log WHERE source = 'pvm-2024.db'")
    assert len(log) == 1
    assert log[0]["complete"] == 0
    assert log[0]["last_rowid"] == 6

    before = _rows(target, "SELECT COUNT(*) AS n FROM measurements")[0]["n"]
    assert _run(tmp_path, source, target) == 0
    after = _rows(target, "SELECT COUNT(*) AS n FROM measurements")[0]["n"]
    assert after == before


def test_archive_is_imported_once_and_temp_is_removed(tmp_path):
    today = date.today()
    source_db = tmp_path / "build.db"
    _create_legacy(source_db, {today - timedelta(days=1): [1000.0, 2000.0]}, {})
    archive = tmp_path / "pvm-2013.db.xz"
    with open(source_db, "rb") as src, lzma.open(archive, "wb") as dst:
        dst.write(src.read())
    source_db.unlink()
    target = tmp_path / "pvm-v2.db"

    assert _run(tmp_path, archive, target) == 0
    assert _rows(target, "SELECT COUNT(*) AS n FROM measurements")[0]["n"] == 2
    log = _rows(target, "SELECT * FROM import_log WHERE source = 'pvm-2013.db.xz'")
    assert log[0]["complete"] == 1
    assert not list(tmp_path.glob("import-tmp-*"))

    assert _run(tmp_path, archive, target) == 0
    assert _rows(target, "SELECT COUNT(*) AS n FROM measurements")[0]["n"] == 2


def test_no_sources_returns_failure(tmp_path):
    assert import_legacy.main(["--source-dir", str(tmp_path)]) == 1
