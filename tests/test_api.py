"""HTTP API shapes, validation, legacy compatibility and headers."""

from __future__ import annotations

import time
from datetime import datetime, time as dtime
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from pvm.api import create_app
from pvm.config import Config, PlantConfig, SerialConfig, StorageConfig, WebConfig
from pvm.storage import Storage

ROME = ZoneInfo("Europe/Rome")
KEYS = [
    "timestamp",
    "status",
    "generator_voltage",
    "generator_current",
    "generator_power",
    "grid_voltage",
    "grid_current",
    "delivered_power",
    "device_temperature",
    "daily_yeld",
    "checksum",
    "inverter_type",
]


def make_config(tmp_path, *, serial_enabled=False, dist_dir=None):
    return Config(
        serial=SerialConfig(
            device="/dev/fake",
            baudrate=9600,
            details_delay=10,
            totals_delay=600,
            enabled=serial_enabled,
            monitor_start=dtime(0, 0),
            monitor_stop=dtime(23, 59),
        ),
        storage=StorageConfig(
            db_path=str(tmp_path / "api.db"),
            raw_retention_days=90,
            minute_retention_days=730,
            housekeeping_time=dtime(23, 0),
            maintenance_enabled=False,
        ),
        web=WebConfig(
            dist_dir=str(dist_dir or (tmp_path / "missing-dist")),
            legacy_rt_json=str(tmp_path / "rt.json"),
        ),
        plant=PlantConfig(name="PVM", tz=ROME, inverter_type="SP4600"),
    )


@pytest.fixture
def env(tmp_path, make_details):
    config = make_config(tmp_path)
    store = Storage(config.storage.db_path, ROME, maintenance_enabled=False)
    store.init()
    conn = store.writer()
    try:
        now = int(time.time()) - 3
        store.insert_frame(conn, now, make_details(), 778.0)
        store.meta_set("lifetime_kwh", "6926.5", conn=conn)
        store.meta_set("lifetime_running_hours", "4359:19", conn=conn)
    finally:
        conn.close()
    app = create_app(config, start_worker=False)
    with TestClient(app) as client:
        yield client, store, config, now


def test_realtime_shape_and_values(env):
    client, store, config, ts = env
    response = client.get("/api/realtime")
    assert response.status_code == 200
    body = response.json()
    assert body["timestamp_unix"] == ts
    assert body["timestamp"].startswith(datetime.fromtimestamp(ts, ROME).strftime("%Y-%m-%dT%H:%M:%S"))
    assert body["status_code"] == 4
    assert body["status"] == "Feed-in mode"
    assert body["status_kind"] == "ok"
    assert body["state"] == "offline"  # serial disabled in local/demo mode
    assert body["age_seconds"] >= 0
    assert body["generator_voltage_v"] == 393.4
    assert body["generator_current_a"] == 10.11
    assert body["generator_power_w"] == 3978
    assert body["grid_voltage_v"] == 242.6
    assert body["grid_current_a"] == 15.74
    assert body["delivered_power_w"] == 3819
    assert body["device_temperature_c"] == 40
    assert body["daily_yield_kwh"] == 0.778
    assert body["reference_kwh_today"] == round(
        store.reference(datetime.now(ROME).month)[0] / 1000.0, 3
    )
    assert body["inverter_type"] == "SP4600"
    assert body["lifetime_kwh"] == 6926.5
    assert body["lifetime_running_hours"] == "4359:19"


def test_realtime_empty_database(tmp_path):
    config = make_config(tmp_path)
    Storage(config.storage.db_path, ROME, maintenance_enabled=False).init()
    with TestClient(create_app(config, start_worker=False)) as client:
        body = client.get("/api/realtime").json()
    assert body["state"] == "offline"
    assert body["timestamp"] is None
    assert body["status_code"] is None
    assert body["status"] is None
    assert body["status_kind"] is None
    assert body["age_seconds"] is None
    assert body["generator_power_w"] is None
    assert body["daily_yield_kwh"] is None
    assert body["lifetime_kwh"] is None
    assert body["reference_kwh_today"] is not None


def test_daily_points_summary_and_reference(env, make_details):
    client, store, _, _ = env
    conn = store.writer()
    try:
        base = int(datetime(2026, 6, 15, 12, 0, tzinfo=ROME).timestamp())
        store.insert_frame(conn, base, make_details(delivered_power_w=1000, pv_power_w=1200), 1000)
        store.insert_frame(
            conn, base + 120,
            make_details(delivered_power_w=2000, pv_power_w=2200, device_temperature_c=30),
            1500,
        )
    finally:
        conn.close()
    response = client.get("/api/daily?date=2026-06-15")
    assert response.status_code == 200
    body = response.json()
    assert body["date"] == "2026-06-15"
    assert body["resolution_seconds"] == 120
    assert len(body["points"]) == 2
    assert body["points"][0]["time"] == "12:00"
    assert body["points"][0]["power_w"] == 1000
    assert body["points"][0]["energy_kwh"] == 1.0
    assert body["summary"] == {
        "energy_kwh": 1.5,
        "peak_power_w": 2000,
        "pv_peak_w": 2200,
    }
    assert body["reference_kwh"] == 27.673
    assert body["reference_month_kwh"] == 830.184


def test_daily_future_and_empty_day(env):
    client, *_ = env
    body = client.get("/api/daily?date=2099-01-01").json()
    assert body["points"] == []
    assert body["summary"] is None
    assert body["reference_kwh"] == 11.066
    assert client.get("/api/daily?date=2026-13-01").status_code == 400
    assert client.get("/api/daily?date=nope").json() == {"detail": "invalid date"}


def test_daily_summary_recomputed_from_points_when_row_missing(env, make_details):
    client, store, _, _ = env
    conn = store.writer()
    try:
        day = int(datetime(2026, 7, 1, 12, 0, tzinfo=ROME).timestamp())
        store.insert_frame(conn, day, make_details(delivered_power_w=1111, pv_power_w=2222), 3333)
        conn.execute("DELETE FROM daily_summary WHERE day = '2026-07-01'")
    finally:
        conn.close()
    body = client.get("/api/daily?date=2026-07-01").json()
    assert body["summary"] == {
        "energy_kwh": 3.333,
        "peak_power_w": 1111,
        "pv_peak_w": 2222,
    }


def test_monthly_shape_nulls_and_reference(env):
    client, store, _, _ = env
    conn = store.writer()
    try:
        store.upsert_daily(conn, "2019-06-01", 31200, 4200, 4500)
    finally:
        conn.close()
    body = client.get("/api/monthly?month=2019-06").json()
    assert body["month"] == "2019-06"
    assert len(body["days"]) == 30
    assert body["days"][0] == {
        "date": "2019-06-01",
        "production_kwh": 31.2,
        "reference_kwh": 27.673,
        "peak_power_w": 4200,
    }
    assert body["days"][1]["production_kwh"] is None
    assert body["days"][1]["peak_power_w"] is None
    assert body["reference_daily_kwh"] == 27.673
    assert body["reference_month_kwh"] == 830.184
    assert body["total_kwh"] == 31.2
    assert client.get("/api/monthly?month=2026-13").status_code == 400
    assert client.get("/api/monthly?month=2026-6").status_code == 400


def test_yearly_shape_nulls_and_reference(env):
    client, store, _, _ = env
    conn = store.writer()
    try:
        store.upsert_daily(conn, "2019-06-01", 31200, 4200, 4500)
    finally:
        conn.close()
    body = client.get("/api/yearly?year=2019").json()
    assert body["year"] == 2019
    assert len(body["months"]) == 12
    assert body["months"][0] == {
        "month": 1,
        "production_kwh": None,
        "reference_kwh": 343.032,
    }
    assert body["months"][5]["production_kwh"] == 31.2
    assert body["months"][5]["reference_kwh"] == 830.184
    assert body["total_kwh"] == 31.2
    assert body["reference_total_kwh"] == 7060.309
    assert client.get("/api/yearly?year=abcd").status_code == 400


def test_coverage_and_health(env):
    client, store, config, _ = env
    coverage = client.get("/api/coverage").json()
    assert coverage["first_day"] is not None
    health = client.get("/api/health")
    assert health.status_code == 200
    body = health.json()
    assert body["status"] == "ok"
    assert body["version"] == "2.0.0"
    assert body["today"] == datetime.now(ROME).date().isoformat()
    assert body["serial"] == {
        "enabled": False,
        "connected": False,
        "last_frame_at": body["serial"]["last_frame_at"],
        "last_frame_age_seconds": body["serial"]["last_frame_age_seconds"],
        "last_error": None,
        "frames_total": 0,
        "frames_invalid": 0,
    }
    assert body["db"]["path"] == config.storage.db_path
    assert body["db"]["measurements"] == 1
    assert body["db"]["size_bytes"] > 0
    assert body["db"]["first_day"] is not None
    assert body["disk_free_bytes"] > 0


def test_rt_json_exact_legacy_shape(env):
    client, *_ = env
    response = client.get("/rt.json")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json; charset=utf-8"
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["access-control-allow-origin"] == "*"
    payload = response.json()
    assert list(payload) == KEYS
    assert payload["status"] == "4"
    assert payload["generator_voltage"] == "393.4"
    assert payload["generator_current"] == "10.11"
    assert payload["generator_power"] == "3978"
    assert payload["grid_voltage"] == "242.6"
    assert payload["grid_current"] == "15.74"
    assert payload["delivered_power"] == "3819"
    assert payload["device_temperature"] == "40"
    assert payload["daily_yeld"] == "9716"
    assert payload["checksum"] == "\ufffd"
    assert payload["inverter_type"] == "SP4600"
    assert all(isinstance(value, str) for value in payload.values())


def test_rt_json_404_without_data(tmp_path):
    config = make_config(tmp_path)
    Storage(config.storage.db_path, ROME, maintenance_enabled=False).init()
    with TestClient(create_app(config, start_worker=False)) as client:
        assert client.get("/rt.json").status_code == 404


def test_static_ui_missing_returns_503_but_api_works(env):
    client, *_ = env
    response = client.get("/")
    assert response.status_code == 503
    assert "Web UI not built" in response.text
    assert client.get("/api/coverage").status_code == 200


def test_api_headers(env):
    client, *_ = env
    response = client.get("/api/realtime")
    assert response.headers["access-control-allow-origin"] == "*"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "SAMEORIGIN"
    assert "default-src 'self'" in response.headers["content-security-policy"]
