"""Single-threaded inverter poller.

One thread owns the serial port and the SQLite writer connection. Everything
the API sees is copied under ``state_lock`` so no request ever touches serial
or a mutable snapshot.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from dataclasses import dataclass, replace
from datetime import date, datetime, time as dtime, timedelta
from typing import Callable

import serial

from .config import Config
from .energy import DailyEnergyTracker, local_day
from .protocol import (
    DETAILS_CMD,
    DETAILS_HEADER,
    DETAILS_LEN,
    TOTALS_CMD,
    TOTALS_HEADER,
    TOTALS_LEN,
    Details,
    parse_details,
    parse_totals,
)
from .storage import Storage

logger = logging.getLogger("pvm.serial")

LEGACY_KEYS = (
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
)


@dataclass
class RealtimeSnapshot:
    ts: int | None = None
    status_code: int | None = None
    pv_voltage_v: float | None = None
    pv_current_a: float | None = None
    pv_power_w: float | None = None
    grid_voltage_v: float | None = None
    grid_current_a: float | None = None
    delivered_power_w: float | None = None
    device_temperature_c: float | None = None
    raw_yield_wh: float | None = None
    checksum: str | None = None
    inverter_type: str | None = None
    effective_wh: float | None = None
    connected: bool = False
    last_error: str | None = None
    frames_total: int = 0
    frames_invalid: int = 0


def get_snapshot(lock: threading.Lock, snapshot: RealtimeSnapshot) -> RealtimeSnapshot:
    with lock:
        return replace(snapshot)


def snapshot_from_row(row: dict) -> RealtimeSnapshot:
    """Rebuild a snapshot from the newest DB row (restart / no worker)."""
    return RealtimeSnapshot(
        ts=row.get("ts"),
        status_code=row.get("status"),
        pv_voltage_v=row.get("pv_voltage_v"),
        pv_current_a=row.get("pv_current_a"),
        pv_power_w=row.get("pv_power_w"),
        grid_voltage_v=row.get("grid_voltage_v"),
        grid_current_a=row.get("grid_current_a"),
        delivered_power_w=row.get("delivered_power_w"),
        device_temperature_c=row.get("device_temperature_c"),
        raw_yield_wh=row.get("raw_yield_wh"),
        effective_wh=row.get("energy_wh"),
        inverter_type="SP4600",
    )


def monitoring_active(start: dtime, stop: dtime, now: dtime) -> bool:
    if start <= stop:
        return start <= now < stop
    # Overnight window, e.g. 22:00 -> 05:00.
    return now >= start or now < stop


def legacy_payload(snapshot: RealtimeSnapshot, tz=None) -> dict:
    """The exact legacy /rt.json object, values stringified as before."""
    if snapshot.ts is None:
        raise ValueError("snapshot has no timestamp")
    if tz is None:
        from zoneinfo import ZoneInfo

        tz = ZoneInfo("Europe/Rome")
    timestamp = datetime.fromtimestamp(snapshot.ts, tz).strftime("%Y-%m-%d %H:%M:%S")
    return {
        "timestamp": timestamp,
        "status": str(snapshot.status_code),
        "generator_voltage": f"{snapshot.pv_voltage_v:.1f}",
        "generator_current": f"{snapshot.pv_current_a:.2f}",
        "generator_power": f"{snapshot.pv_power_w:.0f}",
        "grid_voltage": f"{snapshot.grid_voltage_v:.1f}",
        "grid_current": f"{snapshot.grid_current_a:.2f}",
        "delivered_power": f"{snapshot.delivered_power_w:.0f}",
        "device_temperature": f"{snapshot.device_temperature_c:.0f}",
        "daily_yeld": f"{snapshot.raw_yield_wh:.0f}",
        "checksum": snapshot.checksum or "\ufffd",
        "inverter_type": snapshot.inverter_type or "SP4600",
    }


def read_frame(ser, header: bytes, length: int, deadline: float = 2.0) -> bytes | None:
    """Scan for ``header`` then read exactly ``length`` bytes or give up."""
    end = time.monotonic() + deadline
    window = b""
    found = False
    while time.monotonic() < end:
        chunk = ser.read(1)
        if not chunk:
            continue
        window = (window + chunk)[-len(header):]
        if window == header:
            found = True
            break
    if not found:
        _reset(ser)
        return None

    data = bytearray(header)
    while len(data) < length and time.monotonic() < end:
        chunk = ser.read(length - len(data))
        if chunk:
            data.extend(chunk)
    if len(data) != length:
        _reset(ser)
        return None
    return bytes(data)


def _reset(ser) -> None:
    try:
        ser.reset_input_buffer()
    except Exception:  # noqa: BLE001 - port may already be gone
        pass


class SerialWorker(threading.Thread):
    def __init__(
        self,
        config: Config,
        storage: Storage,
        state_lock: threading.Lock,
        snapshot: RealtimeSnapshot,
        serial_factory: Callable[..., object] = serial.Serial,
    ) -> None:
        super().__init__(name="pvm-serial", daemon=True)
        self.config = config
        self.storage = storage
        self.state_lock = state_lock
        self.snapshot = snapshot
        self.serial_factory = serial_factory
        self.stop_event = threading.Event()
        self.ser = None
        self.writer = None
        self.tracker: DailyEnergyTracker | None = None
        self.next_totals = 0.0
        self._last_housekeeping_day: date | None = None
        self._last_connect_log = 0.0
        self._rt_error_logged = False

    # -- lifecycle -------------------------------------------------------

    def stop(self) -> None:
        self.stop_event.set()

    def run(self) -> None:  # noqa: C901 - one explicit polling loop
        today = datetime.now(self.config.plant.tz).date()
        self.storage.recompute_daily(today - timedelta(days=1))
        self.storage.recompute_daily(today)
        summary = self.storage.day_summary(today)
        self.tracker = DailyEnergyTracker(
            today,
            last_effective_wh=float(summary["energy_wh"]) if summary else 0.0,
        )
        self.writer = self.storage.writer()
        next_tick = time.monotonic()
        self.next_totals = time.time()
        logger.info("serial worker started (%s)", self.config.serial.device)
        try:
            while not self.stop_event.is_set():
                local_now = datetime.now(self.config.plant.tz)
                self._maybe_housekeeping(local_now)
                if not monitoring_active(
                    self.config.serial.monitor_start,
                    self.config.serial.monitor_stop,
                    local_now.time(),
                ):
                    if self.stop_event.wait(30):
                        break
                    continue

                try:
                    opened = self._cycle(local_now)
                except Exception as exc:  # noqa: BLE001 - survive unplug/replug
                    self._serial_failure(exc)
                    if self.stop_event.wait(5):
                        break
                    next_tick = time.monotonic()
                    continue
                if not opened:
                    if self.stop_event.wait(5):
                        break
                    next_tick = time.monotonic()
                    continue

                monotonic_now = time.monotonic()
                if next_tick + self.config.serial.details_delay <= monotonic_now:
                    next_tick = monotonic_now + self.config.serial.details_delay
                else:
                    next_tick += self.config.serial.details_delay
                if self.stop_event.wait(max(0.0, next_tick - time.monotonic())):
                    break
        finally:
            self._close_serial()
            if self.writer is not None:
                self.writer.close()
                self.writer = None
            logger.info("serial worker stopped")

    # -- one poll --------------------------------------------------------

    def _cycle(self, local_now: datetime) -> bool:
        if self.ser is None:
            if not self._open_serial():
                return False
        assert self.ser is not None
        now = time.time()

        self.ser.write(DETAILS_CMD)
        frame = read_frame(self.ser, DETAILS_HEADER, DETAILS_LEN, deadline=2.0)
        details = parse_details(frame) if frame is not None else None
        if details is None:
            self._record_invalid()
        else:
            self._store_details(details)

        if now >= self.next_totals:
            self.ser.write(TOTALS_CMD)
            frame = read_frame(self.ser, TOTALS_HEADER, TOTALS_LEN, deadline=2.0)
            totals = parse_totals(frame) if frame is not None else None
            if totals is None:
                self._record_invalid()
            else:
                assert self.writer is not None
                self.storage.lifetime_from_totals(self.writer, totals)
                self.next_totals = now + self.config.serial.totals_delay
                logger.info(
                    "totals: daily=%sWh lifetime=%.1fkWh hours=%s",
                    totals.daily_energy_wh,
                    totals.lifetime_kwh,
                    totals.lifetime_running_hours,
                )

        return True

    def _maybe_housekeeping(self, local_now: datetime) -> None:
        if (
            local_now.time() < self.config.storage.housekeeping_time
            or self._last_housekeeping_day == local_now.date()
            or self.writer is None
        ):
            return
        try:
            self.storage.run_maintenance(self.writer, int(time.time()))
        except Exception:  # noqa: BLE001 - maintenance must not kill polling
            logger.exception("housekeeping failed")
        self._last_housekeeping_day = local_now.date()

    def _open_serial(self) -> bool:
        cfg = self.config.serial
        try:
            self.ser = self.serial_factory(
                port=cfg.device,
                baudrate=cfg.baudrate,
                timeout=0.25,
                write_timeout=1,
                parity=serial.PARITY_NONE,
                stopbits=serial.STOPBITS_ONE,
                bytesize=serial.EIGHTBITS,
            )
        except Exception as exc:  # noqa: BLE001 - retry forever
            self._set_serial_state(False, str(exc))
            now = time.monotonic()
            if now - self._last_connect_log >= 60:
                logger.warning("cannot open serial port %s: %s", cfg.device, exc)
                self._last_connect_log = now
            return False
        try:
            self.ser.reset_input_buffer()
        except Exception:  # noqa: BLE001
            pass
        logger.info("serial port open: %s", cfg.device)
        self._set_serial_state(True, None)
        return True

    def _store_details(self, details: Details) -> None:
        assert self.tracker is not None and self.writer is not None
        ts = int(time.time())
        effective = self.tracker.update(local_day(ts, self.config.plant.tz), details.raw_yield_wh)
        self.storage.insert_frame(self.writer, ts, details, effective)
        with self.state_lock:
            self.snapshot.ts = ts
            self.snapshot.status_code = details.status_code
            self.snapshot.pv_voltage_v = details.pv_voltage_v
            self.snapshot.pv_current_a = details.pv_current_a
            self.snapshot.pv_power_w = details.pv_power_w
            self.snapshot.grid_voltage_v = details.grid_voltage_v
            self.snapshot.grid_current_a = details.grid_current_a
            self.snapshot.delivered_power_w = details.delivered_power_w
            self.snapshot.device_temperature_c = details.device_temperature_c
            self.snapshot.raw_yield_wh = details.raw_yield_wh
            self.snapshot.checksum = details.checksum
            self.snapshot.inverter_type = details.inverter_type
            self.snapshot.effective_wh = effective
            self.snapshot.connected = True
            self.snapshot.last_error = None
            self.snapshot.frames_total += 1
            current = replace(self.snapshot)
        self.write_legacy_rt_json(current)
        logger.info(
            "frame %s status=%s pv=%.0fW grid=%.0fW energy=%.0fWh",
            ts,
            details.status_code,
            details.pv_power_w,
            details.delivered_power_w,
            effective,
        )

    def _record_invalid(self) -> None:
        with self.state_lock:
            self.snapshot.frames_invalid += 1
        logger.warning("invalid or missing inverter frame")

    def _set_serial_state(self, connected: bool, error: str | None) -> None:
        with self.state_lock:
            self.snapshot.connected = connected
            self.snapshot.last_error = error

    def _serial_failure(self, exc: Exception) -> None:
        logger.warning("serial error: %s", exc)
        self._close_serial()
        self._set_serial_state(False, str(exc))

    def _close_serial(self) -> None:
        if self.ser is not None:
            try:
                self.ser.close()
            except Exception:  # noqa: BLE001
                pass
            self.ser = None
        self._set_serial_state(False, None)

    # -- legacy rt.json --------------------------------------------------

    def write_legacy_rt_json(self, snapshot: RealtimeSnapshot) -> None:
        path = self.config.web.legacy_rt_json
        if not path:
            return
        try:
            payload = legacy_payload(snapshot, self.config.plant.tz)
            tmp = f"{path}.tmp"
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(payload, handle)
            os.replace(tmp, path)
            self._rt_error_logged = False
        except OSError as exc:
            if not self._rt_error_logged:
                logger.error("cannot write %s: %s", path, exc)
                self._rt_error_logged = True
