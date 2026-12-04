"""Kaco SP4600 RS485 frame parsing.

The byte offsets mirror the legacy ``rs485.py`` parser exactly. Do not
"fix" field widths or the checksum: the legacy checksum check was known
broken and is intentionally not performed.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

DETAILS_CMD = b"#010\r"
TOTALS_CMD = b"#013\r"
DETAILS_HEADER = b"\n*010"
TOTALS_HEADER = b"\n*013"
DETAILS_LEN = 66
TOTALS_LEN = 63
INVERTER_TYPE = "SP4600"

logger = logging.getLogger("pvm.protocol")

STATUS_LABELS = {
    "0": "Inverter has just switched on",
    "1": "Waiting to start",
    "2": "Waiting to switch off",
    "3": "Constant volt. control",
    "4": "Feed-in mode",
    "8": "Self test",
    "9": "Test mode",
    "11": "Power limitation",
    "60": "PV voltage too high for feed-in",
    "61": "Power Control",
    "62": "Standalone mode",
    "63": "P(f) frequency-dependent power reduction",
    "64": "Output current limiting",
    "10": "Temperature inside high in unit",
    "18": "Error current switch-off",
    "19": "Generator insulation fault",
    "30": "Error measurement",
    "31": "RCD module error",
    "32": "Fault self test",
    "33": "Fault DC feed-in",
    "34": "Fault communication",
    "35": "Protection shutdown (SW)",
    "36": "Protection shutdown (HW)",
    "38": "Fault PV overvoltage",
    "41": "Line failure undervoltage L1",
    "42": "Line failure overvoltage L1",
    "43": "Line failure undervoltage L2",
    "44": "Line failure overvoltage L2",
    "45": "Line failure undervoltage L3",
    "46": "Line failure overvoltage L3",
    "47": "Line failure line-to-line voltage",
    "48": "Line failure: underfreq.",
    "49": "Line failure: overfreq.",
    "50": "Line failure average voltage",
    "57": "Waiting reconnect",
    "58": "Overtemperature control board ",
    "59": "Self test error",
}

_ERROR_STATUSES = {
    10, 18, 19, 30, 31, 32, 33, 34, 35, 36, 38, 41, 42, 43, 44, 45, 46, 47,
    48, 49, 50, 57, 58, 59,
}


@dataclass(frozen=True)
class Details:
    status_code: int
    pv_voltage_v: float
    pv_current_a: float
    pv_power_w: float
    grid_voltage_v: float
    grid_current_a: float
    delivered_power_w: float
    device_temperature_c: float
    raw_yield_wh: float
    checksum: str
    inverter_type: str


@dataclass(frozen=True)
class Totals:
    daily_max_power_w: float
    daily_energy_wh: float
    lifetime_kwh: float
    partial_kwh: float
    daily_running_hours: str
    lifetime_running_hours: str
    partial_running_hours: str


def status_label(code: int) -> str:
    return STATUS_LABELS.get(str(code), f"Unknown status {code}")


def status_kind(code: int) -> str:
    if code == 4:
        return "ok"
    if code in _ERROR_STATUSES:
        return "error"
    return "warn"


def parse_details(frame: bytes) -> Details | None:
    if len(frame) != DETAILS_LEN or not frame.startswith(DETAILS_HEADER):
        logger.warning("invalid details frame: %r", frame)
        return None
    payload = frame[5:].decode("ascii", errors="replace")
    try:
        status = payload[3:4].strip()
        pv_voltage = payload[5:10].strip()
        pv_current = payload[11:16].strip()
        pv_power = payload[17:22].strip()
        grid_voltage = payload[23:28].strip()
        grid_current = payload[29:34].strip()
        delivered = payload[35:40].strip()
        temperature = payload[41:44].strip()
        raw_yield = payload[45:51].strip()
        checksum = payload[52:53].strip()
        inverter_type = payload[54:60].strip()

        if inverter_type != INVERTER_TYPE:
            logger.warning(
                "inverter type does not match: found %r, expected %r",
                inverter_type,
                INVERTER_TYPE,
            )
            return None
        if not status:
            logger.warning("details frame has no status code: %r", frame)
            return None
        return Details(
            status_code=int(status),
            pv_voltage_v=float(pv_voltage),
            pv_current_a=float(pv_current),
            pv_power_w=float(pv_power),
            grid_voltage_v=float(grid_voltage),
            grid_current_a=float(grid_current),
            delivered_power_w=float(delivered),
            device_temperature_c=float(temperature),
            raw_yield_wh=float(raw_yield),
            checksum=checksum,
            inverter_type=inverter_type,
        )
    except (ValueError, IndexError, TypeError) as exc:
        logger.warning("cannot parse details frame %r: %s", frame, exc)
        return None


def parse_totals(frame: bytes) -> Totals | None:
    if len(frame) != TOTALS_LEN or not frame.startswith(TOTALS_HEADER):
        logger.warning("invalid totals frame: %r", frame)
        return None
    payload = frame[5:].decode("ascii", errors="replace")
    try:
        daily_max_power = payload[1:6].strip()
        daily_energy = payload[7:13].strip()
        lifetime = payload[14:20].strip()
        partial = payload[21:27].strip()
        daily_hours = payload[28:37].strip()
        lifetime_hours = payload[38:47].strip()
        partial_hours = payload[48:57].strip()
        return Totals(
            daily_max_power_w=float(daily_max_power),
            daily_energy_wh=float(daily_energy),
            lifetime_kwh=float(lifetime) / 10,
            partial_kwh=float(partial) / 10,
            daily_running_hours=daily_hours,
            lifetime_running_hours=lifetime_hours,
            partial_running_hours=partial_hours,
        )
    except (ValueError, IndexError, TypeError) as exc:
        logger.warning("cannot parse totals frame %r: %s", frame, exc)
        return None
