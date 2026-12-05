"""Daily energy tracker behaviour, including counter resets and restarts."""

from datetime import date
from zoneinfo import ZoneInfo

from pvm.energy import DailyEnergyTracker, day_bounds_utc, local_day

ROME = ZoneInfo("Europe/Rome")
DAY = date(2026, 6, 15)


def test_normal_increase():
    tracker = DailyEnergyTracker(DAY)
    assert tracker.update(DAY, 100) == 100
    assert tracker.update(DAY, 200) == 200
    assert tracker.update(DAY, 200) == 200


def test_runtime_counter_reset_continues_from_stored_energy():
    tracker = DailyEnergyTracker(DAY)
    assert tracker.update(DAY, 1000) == 1000
    assert tracker.update(DAY, 10) == 1010
    assert tracker.update(DAY, 20) == 1020


def test_restart_with_lower_raw_counter_continues_from_stored_energy():
    tracker = DailyEnergyTracker(DAY, last_effective_wh=1000)
    assert tracker.update(DAY, 500) == 1500
    assert tracker.update(DAY, 600) == 1600


def test_restart_without_reset_keeps_raw_counter():
    tracker = DailyEnergyTracker(DAY, last_effective_wh=1000)
    assert tracker.update(DAY, 1005) == 1005


def test_midnight_resets():
    tracker = DailyEnergyTracker(DAY)
    assert tracker.update(DAY, 1000) == 1000
    next_day = date(2026, 6, 16)
    assert tracker.update(next_day, 0) == 0
    assert tracker.update(next_day, 100) == 100


def test_stale_counter_after_midnight_does_not_offset_the_day():
    tracker = DailyEnergyTracker(DAY)
    assert tracker.update(DAY, 15543) == 15543
    next_day = date(2026, 6, 16)
    # The inverter still reports yesterday's total on its first frame.
    assert tracker.update(next_day, 15543) == 0
    assert tracker.update(next_day, 0) == 0
    assert tracker.update(next_day, 120) == 120


def test_restored_tracker_ignores_previous_day_counter():
    tracker = DailyEnergyTracker(DAY, last_raw_wh=15543, rollover_from_wh=15543)
    assert tracker.update(DAY, 15543) == 0
    assert tracker.update(DAY, 0) == 0
    assert tracker.update(DAY, 30) == 30


def test_power_cycle_resumes_but_new_day_resets():
    tracker = DailyEnergyTracker(DAY)
    assert tracker.update(DAY, 1000) == 1000
    # Inverter power cycle within the same day: resume from stored energy.
    assert tracker.update(DAY, 0) == 1000
    assert tracker.update(DAY, 50) == 1050
    next_day = date(2026, 6, 16)
    # New day: the stale previous counter is ignored, the day restarts at 0.
    assert tracker.update(next_day, 50) == 0
    assert tracker.update(next_day, 0) == 0
    assert tracker.update(next_day, 30) == 30


def test_small_dip_is_not_a_reset():
    tracker = DailyEnergyTracker(DAY)
    assert tracker.update(DAY, 1000) == 1000
    assert tracker.update(DAY, 996) == 1000
    assert tracker.update(DAY, 1001) == 1001


def test_stored_energy_never_decreases():
    tracker = DailyEnergyTracker(DAY)
    values = [tracker.update(DAY, raw) for raw in (0, 50, 40, 60, 55, 70)]
    assert values == sorted(values)


def test_local_day_and_bounds_handle_dst():
    winter = date(2026, 1, 15)
    summer = date(2026, 7, 15)
    winter_start, winter_end = day_bounds_utc(winter, ROME)
    summer_start, summer_end = day_bounds_utc(summer, ROME)
    assert winter_end - winter_start == 24 * 3600
    assert summer_end - summer_start == 24 * 3600
    assert local_day(winter_start, ROME) == winter
    assert local_day(winter_end - 1, ROME) == winter

    dst_start = date(2026, 3, 29)
    start, end = day_bounds_utc(dst_start, ROME)
    assert end - start == 23 * 3600
    assert local_day(start, ROME) == dst_start
    assert local_day(end - 1, ROME) == dst_start

    dst_end = date(2026, 10, 25)
    start, end = day_bounds_utc(dst_end, ROME)
    assert end - start == 25 * 3600
    assert local_day(start, ROME) == dst_end
    assert local_day(end - 1, ROME) == dst_end
