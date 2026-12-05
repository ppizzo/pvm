"""Serial worker loop, frame reader and the simulator."""

from __future__ import annotations

import threading
import time
from dataclasses import replace
from datetime import datetime, time as dtime, timedelta
from zoneinfo import ZoneInfo

from pvm.config import Config, PlantConfig, SerialConfig, StorageConfig, WebConfig
from pvm.protocol import (
    DETAILS_HEADER,
    DETAILS_LEN,
    TOTALS_HEADER,
    TOTALS_LEN,
    parse_details,
    parse_totals,
)
from pvm.serial_worker import (
    RealtimeSnapshot,
    SerialWorker,
    get_snapshot,
    monitoring_active,
    read_frame,
    snapshot_from_row,
)
from pvm.simulator import SimulatedInverter, details_frame, totals_frame

ROME = ZoneInfo("Europe/Rome")


def make_config(tmp_path, *, details_delay=1):
    return Config(
        serial=SerialConfig(
            device="/dev/fake",
            baudrate=9600,
            details_delay=details_delay,
            totals_delay=600,
            enabled=True,
            monitor_start=dtime(0, 0),
            monitor_stop=dtime(23, 59),
        ),
        storage=StorageConfig(
            db_path=str(tmp_path / "pvm.db"),
            raw_retention_days=90,
            minute_retention_days=730,
            housekeeping_time=dtime(23, 0),
            maintenance_enabled=False,
        ),
        web=WebConfig(dist_dir="web/dist"),
        plant=PlantConfig(name="PVM", tz=ROME, inverter_type="SP4600"),
    )


class FakeSerial:
    def __init__(self, data: bytes = b"", **_kwargs):
        self.buffer = bytearray(data)
        self.position = 0
        self.writes: list[bytes] = []
        self.closed = False
        self.resets = 0

    def read(self, size: int = 1) -> bytes:
        if self.position >= len(self.buffer):
            return b""
        chunk = bytes(self.buffer[self.position : self.position + size])
        self.position += len(chunk)
        return chunk

    def write(self, data: bytes) -> int:
        self.writes.append(bytes(data))
        return len(data)

    def reset_input_buffer(self) -> None:
        self.resets += 1

    def close(self) -> None:
        self.closed = True


def _simulated_frames() -> tuple[bytes, bytes]:
    inverter = SimulatedInverter(hour=13.0, speed=0.0)
    return details_frame(inverter.details()), totals_frame(inverter.totals())


def test_read_frame_resyncs_after_garbage():
    details, _ = _simulated_frames()
    serial = FakeSerial(b"garbage" + details)
    assert read_frame(serial, DETAILS_HEADER, DETAILS_LEN, 0.5) == details


def test_read_frame_returns_none_for_truncated_frame():
    details, _ = _simulated_frames()
    serial = FakeSerial(details[:40])
    assert read_frame(serial, DETAILS_HEADER, DETAILS_LEN, 0.05) is None
    assert serial.resets >= 1


def test_read_frame_honours_partial_chunks():
    details, _ = _simulated_frames()
    serial = FakeSerial(details)
    assert read_frame(serial, DETAILS_HEADER, DETAILS_LEN, 0.5) == details
    assert len(serial.buffer) == DETAILS_LEN


def test_worker_polls_and_stores(storage, tmp_path):
    details, totals = _simulated_frames()
    config = make_config(tmp_path)
    lock = threading.Lock()
    snapshot = RealtimeSnapshot()
    created: list[FakeSerial] = []

    def factory(**_kwargs):
        fake = FakeSerial(details + totals)
        created.append(fake)
        return fake

    worker = SerialWorker(
        config, storage, lock, snapshot, serial_factory=factory
    )
    worker.start()
    deadline = time.time() + 3
    while time.time() < deadline:
        if (
            get_snapshot(lock, snapshot).frames_total >= 1
            and storage.meta_get("lifetime_kwh") == "6926.5"
        ):
            break
        time.sleep(0.01)
    worker.stop()
    worker.join(2)

    snap = get_snapshot(lock, snapshot)
    assert snap.frames_total >= 1
    assert snap.pv_power_w and snap.pv_power_w > 1000
    assert snap.delivered_power_w
    assert created and created[0].writes[:2] == [b"#010\r", b"#013\r"]
    latest = storage.latest()
    assert latest is not None
    assert latest["raw_yield_wh"] == snap.raw_yield_wh


def test_restore_tracker_marks_previous_day_counter_stale(
    storage, tmp_path, make_details
):
    today = datetime.now(ROME).date()
    yesterday = today - timedelta(days=1)
    ts = int(datetime.combine(yesterday, dtime(12), tzinfo=ROME).timestamp())
    conn = storage.writer()
    try:
        storage.insert_frame(conn, ts, make_details(raw_yield_wh=15543.0), 15543.0)
    finally:
        conn.close()

    worker = SerialWorker(
        make_config(tmp_path), storage, threading.Lock(), RealtimeSnapshot()
    )
    tracker = worker._restore_tracker(today)
    assert tracker.last_raw_wh == 15543.0
    assert tracker.update(today, 15543.0) == 0.0
    assert tracker.update(today, 0.0) == 0.0
    assert tracker.update(today, 60.0) == 60.0


def test_worker_survives_missing_serial(storage, tmp_path):
    def factory(**_kwargs):
        raise OSError("no adapter")

    lock = threading.Lock()
    snapshot = RealtimeSnapshot()
    worker = SerialWorker(
        make_config(tmp_path), storage, lock, snapshot, serial_factory=factory
    )
    worker.start()
    time.sleep(0.3)
    snap = get_snapshot(lock, snapshot)
    assert worker.is_alive()
    assert snap.connected is False
    assert snap.last_error == "no adapter"
    worker.stop()
    worker.join(2)
    assert not worker.is_alive()


def test_housekeeping_runs_outside_monitor_window(storage, tmp_path):
    config = make_config(tmp_path)
    config = replace(
        config,
        serial=replace(
            config.serial, monitor_start=dtime(22), monitor_stop=dtime(5)
        ),
        storage=replace(config.storage, housekeeping_time=dtime(0, 0)),
    )
    calls: list[int] = []
    storage.run_maintenance = lambda _conn, now: calls.append(now)  # type: ignore[method-assign]
    worker = SerialWorker(
        config, storage, threading.Lock(), RealtimeSnapshot(), serial_factory=FakeSerial
    )
    worker.writer = object()  # type: ignore[assignment]
    now = datetime.now(ROME)
    worker._maybe_housekeeping(now)
    assert len(calls) == 1
    worker._maybe_housekeeping(now)
    assert len(calls) == 1


def test_monitoring_window():
    assert monitoring_active(dtime(5), dtime(22), dtime(12))
    assert not monitoring_active(dtime(5), dtime(22), dtime(23))
    assert monitoring_active(dtime(22), dtime(5), dtime(23))
    assert monitoring_active(dtime(22), dtime(5), dtime(1))
    assert not monitoring_active(dtime(22), dtime(5), dtime(12))


def test_snapshot_from_row():
    row = {
        "ts": 100,
        "status": 4,
        "pv_voltage_v": 400.0,
        "pv_current_a": 5.0,
        "pv_power_w": 2000.0,
        "grid_voltage_v": 230.0,
        "grid_current_a": 8.0,
        "delivered_power_w": 1900.0,
        "device_temperature_c": 30.0,
        "energy_wh": 1000.0,
        "raw_yield_wh": 900.0,
    }
    snapshot = snapshot_from_row(row)
    assert snapshot.ts == 100
    assert snapshot.status_code == 4
    assert snapshot.raw_yield_wh == 900.0
    assert snapshot.connected is False


def test_simulator_frames_roundtrip():
    inverter = SimulatedInverter(hour=13.0, speed=0.0)
    details = inverter.details()
    frame = details_frame(details)
    assert len(frame) == DETAILS_LEN
    parsed = parse_details(frame)
    assert parsed is not None
    assert parsed.pv_power_w == details.pv_power_w
    assert parsed.delivered_power_w == details.delivered_power_w
    assert parsed.inverter_type == "SP4600"

    totals = inverter.totals()
    totals_bytes = totals_frame(totals)
    assert len(totals_bytes) == TOTALS_LEN
    parsed_totals = parse_totals(totals_bytes)
    assert parsed_totals is not None
    assert parsed_totals.lifetime_kwh == totals.lifetime_kwh
    assert parsed_totals.lifetime_running_hours == "4359:19"


def test_simulator_advances_energy_and_resets_at_midnight():
    inverter = SimulatedInverter(hour=13.0, speed=1.0)
    inverter.advance(600)
    assert inverter.daily_wh > 0
    assert inverter.details().raw_yield_wh > 0
    night = SimulatedInverter(hour=2.0, speed=1.0)
    night.advance(600)
    details = night.details()
    assert details.status_code == 1
    assert details.pv_power_w == 0
    assert details.raw_yield_wh == 0
