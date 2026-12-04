"""Storage schema, summaries, tiering and maintenance."""

from __future__ import annotations

import time
from datetime import date, datetime, timedelta

from pvm.storage import REFERENCE_MONTHS

ROME_NAME = "Europe/Rome"


def _insert_measurement(conn, ts, *, resolution=10, energy=0.0, delivered=0.0, pv=0.0):
    conn.execute(
        """
        INSERT OR REPLACE INTO measurements
          (ts, status, pv_voltage_v, pv_current_a, pv_power_w, grid_voltage_v,
           grid_current_a, delivered_power_w, device_temperature_c, energy_wh,
           raw_yield_wh, resolution)
        VALUES (?, 4, 400, 5, ?, 230, 6, ?, 30, ?, ?, ?)
        """,
        (ts, pv, delivered, energy, energy, resolution),
    )


def test_init_creates_schema_and_seeds_reference(storage):
    conn = storage.read()
    try:
        tables = {
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        assert {
            "measurements",
            "daily_summary",
            "reference_month",
            "meta",
            "import_log",
        } <= tables
        rows = conn.execute(
            "SELECT month, daily_wh, monthly_kwh FROM reference_month ORDER BY month"
        ).fetchall()
        assert [(r["month"], r["daily_wh"], r["monthly_kwh"]) for r in rows] == [
            (m, d, k) for m, d, k in REFERENCE_MONTHS
        ]
        assert storage.meta_get("schema_version", conn=conn) == "2"
        assert storage.meta_get("inverter_type", conn=conn) == "SP4600"
        raw_until = int(storage.meta_get("raw_compacted_until", conn=conn))
        minute_until = int(storage.meta_get("minute_compacted_until", conn=conn))
        now = int(time.time())
        assert abs(raw_until - (now - 90 * 86400)) < 60
        assert abs(minute_until - (now - 730 * 86400)) < 60
    finally:
        conn.close()


def test_init_rejects_unknown_schema_version(storage, tmp_path):
    from pvm.storage import Storage

    storage.meta_set("schema_version", "3")
    try:
        Storage(str(tmp_path / "pvm.db"), storage.tz).init()
    except RuntimeError as exc:
        assert "schema version" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected RuntimeError")


def test_insert_frames_and_daily_upsert_is_monotonic(storage, make_details):
    conn = storage.writer()
    try:
        ts = int(datetime(2026, 6, 15, 12, 0, tzinfo=storage.tz).timestamp())
        storage.insert_frame(conn, ts, make_details(), 1000.0)
        storage.insert_frame(conn, ts, make_details(), 1000.0)  # duplicate ts ignored
        storage.insert_frame(
            conn,
            ts + 10,
            make_details(delivered_power_w=5000.0, pv_power_w=5200.0),
            1010.0,
        )
        count = conn.execute("SELECT COUNT(*) FROM measurements").fetchone()[0]
        assert count == 2
        summary = conn.execute(
            "SELECT * FROM daily_summary WHERE day = '2026-06-15'"
        ).fetchone()
        assert summary["energy_wh"] == 1010.0
        assert summary["peak_delivered_w"] == 5000.0
        assert summary["peak_pv_w"] == 5200.0
        # A lower late value must not reduce the stored summary.
        storage.upsert_daily(conn, date(2026, 6, 15), 10.0, 100.0, 100.0)
        summary = conn.execute(
            "SELECT * FROM daily_summary WHERE day = '2026-06-15'"
        ).fetchone()
        assert summary["energy_wh"] == 1010.0
        assert summary["peak_delivered_w"] == 5000.0
    finally:
        conn.close()


def test_day_points_use_120_second_buckets_for_recent_days(storage):
    today = datetime.now(storage.tz).date()
    base = int(datetime.combine(today, datetime.min.time(), tzinfo=storage.tz).timestamp()) + 12 * 3600
    conn = storage.writer()
    try:
        for offset, delivered in ((0, 1000), (10, 2000), (20, 3000), (30, 4000)):
            _insert_measurement(
                conn, base + offset, delivered=delivered, pv=delivered + 100, energy=offset
            )
        _insert_measurement(conn, base + 120, delivered=500, pv=600, energy=500)
    finally:
        conn.close()
    points, step = storage.day_points(today)
    assert step == 120
    assert len(points) == 2
    assert points[0]["time"] == "12:00"
    assert points[0]["power_w"] == 2500.0
    assert points[0]["pv_power_w"] == 2600.0
    assert points[0]["energy_kwh"] == 0.03
    assert points[1]["time"] == "12:02"
    assert points[1]["power_w"] == 500.0


def test_day_points_use_300_second_buckets_for_old_days(storage):
    old_day = date(2020, 6, 15)
    base = int(datetime.combine(old_day, datetime.min.time(), tzinfo=storage.tz).timestamp()) + 12 * 3600
    conn = storage.writer()
    try:
        _insert_measurement(conn, base, delivered=100)
        _insert_measurement(conn, base + 60, delivered=300)
    finally:
        conn.close()
    points, step = storage.day_points(old_day)
    assert step == 300
    assert points[0]["power_w"] == 200.0


def test_month_data_has_every_day_nulls_and_references(storage):
    conn = storage.writer()
    try:
        storage.upsert_daily(conn, date(2026, 6, 1), 31200, 4200, 4500)
        storage.upsert_daily(conn, date(2026, 6, 2), 10000, 1200, 1300)
    finally:
        conn.close()
    month = storage.month_data("2026-06")
    assert month["month"] == "2026-06"
    assert len(month["days"]) == 30
    assert month["days"][0]["date"] == "2026-06-01"
    assert month["days"][0]["production_kwh"] == 31.2
    assert month["days"][0]["peak_power_w"] == 4200
    assert month["days"][2]["production_kwh"] is None
    assert month["days"][2]["peak_power_w"] is None
    assert month["days"][0]["reference_kwh"] == 27.673
    assert month["reference_daily_kwh"] == 27.673
    assert month["reference_month_kwh"] == 830.184
    assert round(month["total_kwh"], 3) == 41.2


def test_year_data_has_every_month_nulls_and_references(storage):
    conn = storage.writer()
    try:
        storage.upsert_daily(conn, date(2026, 6, 1), 31200, 4200, 4500)
        storage.upsert_daily(conn, date(2026, 6, 2), 10000, 1200, 1300)
    finally:
        conn.close()
    year = storage.year_data(2026)
    assert year["year"] == 2026
    assert len(year["months"]) == 12
    assert year["months"][0]["month"] == 1
    assert year["months"][0]["production_kwh"] is None
    assert year["months"][5]["production_kwh"] == 41.2
    assert year["months"][5]["reference_kwh"] == 830.184
    assert round(year["total_kwh"], 3) == 41.2
    assert round(year["reference_total_kwh"], 3) == 7060.309
    assert storage.coverage() == {"first_day": "2026-06-01", "last_day": "2026-06-02"}


def test_coverage_empty(storage):
    assert storage.coverage() == {"first_day": None, "last_day": None}


def test_recompute_daily_from_measurements(storage):
    day = date(2026, 6, 15)
    base = int(datetime.combine(day, datetime.min.time(), tzinfo=storage.tz).timestamp()) + 12 * 3600
    conn = storage.writer()
    try:
        _insert_measurement(conn, base, delivered=1000, pv=2000, energy=5000)
        _insert_measurement(conn, base + 10, delivered=3000, pv=3200, energy=12000)
        storage.recompute_daily(day, conn=conn)
    finally:
        conn.close()
    summary = storage.day_summary(day)
    assert summary["energy_wh"] == 12000
    assert summary["peak_delivered_w"] == 3000
    assert summary["peak_pv_w"] == 3200


def test_recompute_daily_keeps_missing_day_absent(storage):
    storage.recompute_daily(date(2026, 6, 20))
    assert storage.day_summary("2026-06-20") is None


def test_maintenance_compacts_old_raw_and_minute_rows(storage):
    now = int(time.time())
    conn = storage.writer()
    try:
        raw_base = now - 100 * 86400
        raw_base -= raw_base % 60
        for i in range(6):
            _insert_measurement(
                conn,
                raw_base + i * 10,
                resolution=10,
                energy=i * 10,
                delivered=100 + i * 100,
            )
        minute_base = now - 800 * 86400
        minute_base -= minute_base % 300
        for i in range(5):
            _insert_measurement(
                conn,
                minute_base + i * 60,
                resolution=60,
                energy=i * 100,
                delivered=200 + i * 200,
            )
        storage.meta_set("raw_compacted_until", str(now - 101 * 86400), conn=conn)
        storage.meta_set("minute_compacted_until", str(now - 801 * 86400), conn=conn)
        storage.run_maintenance(conn, now)
        raw_left = conn.execute(
            "SELECT COUNT(*) FROM measurements WHERE resolution = 10 AND ts >= ? AND ts < ?",
            (now - 110 * 86400, now - 90 * 86400),
        ).fetchone()[0]
        assert raw_left == 0
        minute_row = conn.execute(
            "SELECT * FROM measurements WHERE resolution = 60 AND ts >= ? AND ts < ?",
            (raw_base, raw_base + 3600),
        ).fetchone()
        assert minute_row is not None
        assert minute_row["energy_wh"] == 50
        assert minute_row["delivered_power_w"] == 350.0

        old_minute_left = conn.execute(
            "SELECT COUNT(*) FROM measurements WHERE resolution = 60 AND ts >= ? AND ts < ?",
            (now - 810 * 86400, now - 730 * 86400),
        ).fetchone()[0]
        assert old_minute_left == 0
        compacted = conn.execute(
            "SELECT * FROM measurements WHERE resolution = 300 AND ts >= ? AND ts < ?",
            (minute_base - 600, minute_base + 3600),
        ).fetchone()
        assert compacted is not None
        assert compacted["energy_wh"] == 400
        raw_until = now - 90 * 86400
        minute_until = now - 730 * 86400
        assert int(storage.meta_get("raw_compacted_until", conn=conn)) == raw_until - raw_until % 60
        assert (
            int(storage.meta_get("minute_compacted_until", conn=conn))
            == minute_until - minute_until % 300
        )
    finally:
        conn.close()


def test_maintenance_disabled_is_noop(tmp_path):
    from pvm.storage import Storage

    store = Storage(str(tmp_path / "pvm.db"), __import__("zoneinfo").ZoneInfo(ROME_NAME), maintenance_enabled=False)
    store.init()
    now = int(time.time())
    conn = store.writer()
    try:
        base = now - 100 * 86400
        _insert_measurement(conn, base, resolution=10, energy=1)
        store.meta_set("raw_compacted_until", str(now - 101 * 86400), conn=conn)
        store.run_maintenance(conn, now)
        count = conn.execute(
            "SELECT COUNT(*) FROM measurements WHERE ts = ?", (base,)
        ).fetchone()[0]
        assert count == 1
    finally:
        conn.close()


def test_meta_roundtrip_and_lifetime(storage, make_details):
    from pvm.protocol import Totals

    conn = storage.writer()
    try:
        storage.lifetime_from_totals(
            conn,
            Totals(5452, 12798, 6926.5, 8980.5, "7:38", "4359:19", "4359:19"),
        )
        assert storage.meta_get("lifetime_kwh", conn=conn) == "6926.5"
        assert storage.meta_get("lifetime_running_hours", conn=conn) == "4359:19"
    finally:
        conn.close()


def test_latest_returns_newest_row(storage, make_details):
    assert storage.latest() is None
    conn = storage.writer()
    try:
        ts = int(datetime(2026, 6, 15, 12, 0, tzinfo=storage.tz).timestamp())
        storage.insert_frame(conn, ts, make_details(), 1000.0)
        storage.insert_frame(conn, ts + 10, make_details(raw_yield_wh=9800), 1010.0)
    finally:
        conn.close()
    latest = storage.latest()
    assert latest["ts"] == ts + 10
    assert latest["raw_yield_wh"] == 9800
    assert latest["resolution"] == 10
