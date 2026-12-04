"""Shared test fixtures."""

from __future__ import annotations

from zoneinfo import ZoneInfo

import pytest

from pvm.protocol import Details
from pvm.storage import Storage

ROME = ZoneInfo("Europe/Rome")


@pytest.fixture
def storage(tmp_path):
    store = Storage(str(tmp_path / "pvm.db"), ROME)
    store.init()
    return store


@pytest.fixture
def make_details():
    def make(**overrides) -> Details:
        base = dict(
            status_code=4,
            pv_voltage_v=393.4,
            pv_current_a=10.11,
            pv_power_w=3978.0,
            grid_voltage_v=242.6,
            grid_current_a=15.74,
            delivered_power_w=3819.0,
            device_temperature_c=40.0,
            raw_yield_wh=9716.0,
            checksum="x",
            inverter_type="SP4600",
        )
        base.update(overrides)
        return Details(**base)

    return make
