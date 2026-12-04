"""Deterministic inverter simulator used by local runs and tests.

It produces the same 66/63-byte frames as the Kaco SP4600. The CLI wrapper in
``tools/simulate_inverter.py`` exposes it over a pseudo-terminal so the real
pyserial code path can be exercised on a laptop.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field

from .protocol import (
    DETAILS_HEADER,
    DETAILS_LEN,
    INVERTER_TYPE,
    TOTALS_HEADER,
    TOTALS_LEN,
    Details,
    Totals,
)

PEAK_W = 4200.0
SUNRISE_HOUR = 5.0
SUNSET_HOUR = 22.0


def solar_power(hour: float) -> float:
    if hour < SUNRISE_HOUR or hour > SUNSET_HOUR:
        return 0.0
    x = (hour - SUNRISE_HOUR) / (SUNSET_HOUR - SUNRISE_HOUR)
    base = math.sin(math.pi * x) ** 1.3
    ripple = 1.0 + 0.02 * math.sin(hour * 7.0)
    return max(0.0, PEAK_W * base * ripple)


def _hours(seconds: float) -> str:
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    return f"{hours}:{minutes:02d}"


@dataclass
class SimulatedInverter:
    hour: float = 13.0
    speed: float = 60.0
    daily_wh: float = 0.0
    daily_peak_w: float = 0.0
    lifetime_kwh: float = 6926.5
    lifetime_seconds: float = 4359 * 3600 + 19 * 60
    daily_seconds: float = 0.0
    _last_tick: float = field(default_factory=time.monotonic, repr=False)

    def advance(self, real_seconds: float) -> None:
        """Advance the simulated clock; integrate energy over the interval."""
        if real_seconds <= 0:
            return
        remaining = real_seconds * self.speed
        while remaining > 0:
            to_midnight = (24.0 - self.hour) * 3600.0
            step = min(remaining, to_midnight)
            midpoint = (self.hour + step / 7200.0) % 24.0
            power = solar_power(midpoint)
            energy = power * step / 3600.0
            self.daily_wh += energy
            self.daily_peak_w = max(self.daily_peak_w, power)
            self.lifetime_kwh += energy / 1000.0
            if power > 0:
                self.daily_seconds += step
                self.lifetime_seconds += step
            self.hour += step / 3600.0
            remaining -= step
            if self.hour >= 24.0:
                self.hour -= 24.0
                self.daily_wh = 0.0
                self.daily_peak_w = 0.0
                self.daily_seconds = 0.0

    def tick(self) -> None:
        now = time.monotonic()
        elapsed = now - self._last_tick
        self._last_tick = now
        self.advance(elapsed)

    def details(self) -> Details:
        power = solar_power(self.hour)
        ratio = power / PEAK_W
        pv_voltage = 300.0 + 100.0 * ratio
        pv_current = power / pv_voltage if pv_voltage else 0.0
        grid_voltage = 230.0 + 2.0 * math.sin(self.hour * 3.0)
        delivered = power * 0.96
        grid_current = delivered / grid_voltage
        return Details(
            status_code=4 if power > 50 else 1,
            pv_voltage_v=round(pv_voltage, 1),
            pv_current_a=round(pv_current, 2),
            pv_power_w=float(round(power)),
            grid_voltage_v=round(grid_voltage, 1),
            grid_current_a=round(grid_current, 2),
            delivered_power_w=float(round(delivered)),
            device_temperature_c=float(round(15.0 + 22.0 * ratio)),
            raw_yield_wh=round(self.daily_wh),
            checksum="\ufffd",
            inverter_type=INVERTER_TYPE,
        )

    def totals(self) -> Totals:
        return Totals(
            daily_max_power_w=float(round(self.daily_peak_w)),
            daily_energy_wh=float(round(self.daily_wh)),
            lifetime_kwh=round(self.lifetime_kwh, 1),
            partial_kwh=round(self.daily_wh / 1000.0, 1),
            daily_running_hours=_hours(self.daily_seconds),
            lifetime_running_hours=_hours(self.lifetime_seconds),
            partial_running_hours=_hours(self.daily_seconds),
        )


def details_frame(details: Details) -> bytes:
    text = (
        f"   {details.status_code:d} "
        f"{details.pv_voltage_v:5.1f} {details.pv_current_a:5.2f} "
        f"{details.pv_power_w:5.0f} {details.grid_voltage_v:5.1f} "
        f"{details.grid_current_a:5.2f} {details.delivered_power_w:5.0f} "
        f"{details.device_temperature_c:3.0f} {details.raw_yield_wh:6.0f} "
    )
    frame = DETAILS_HEADER + text.encode("ascii") + b"\xef SP4600\r"
    if len(frame) != DETAILS_LEN:
        raise ValueError(f"simulated details frame is {len(frame)} bytes, expected {DETAILS_LEN}: {frame!r}")
    return frame


def totals_frame(totals: Totals) -> bytes:
    text = (
        f" {totals.daily_max_power_w:5.0f} {totals.daily_energy_wh:6.0f} "
        f"{totals.lifetime_kwh * 10:6.0f} {totals.partial_kwh * 10:6.0f} "
        f"{totals.daily_running_hours:>9} {totals.lifetime_running_hours:>9} "
        f"{totals.partial_running_hours:>9}\r"
    )
    frame = TOTALS_HEADER + text.encode("ascii")
    if len(frame) != TOTALS_LEN:
        raise ValueError(f"simulated totals frame is {len(frame)} bytes, expected {TOTALS_LEN}: {frame!r}")
    return frame
