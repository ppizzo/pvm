"""Exact legacy frame vectors for the Kaco SP4600 parser."""

from pvm.protocol import (
    DETAILS_HEADER,
    DETAILS_LEN,
    TOTALS_HEADER,
    TOTALS_LEN,
    parse_details,
    parse_totals,
    status_kind,
    status_label,
)

DETAILS_FRAME = (
    b"\n*010   4 393.4 10.11  3978 242.6 15.74  3819  40   9716 \xef SP4600\r"
)
TOTALS_FRAME = b"\n*013  5452  12798  69265  89805      7:38   4359:19   4359:19\r"


def test_frame_lengths_match_protocol():
    assert len(DETAILS_FRAME) == DETAILS_LEN
    assert len(TOTALS_FRAME) == TOTALS_LEN
    assert DETAILS_FRAME.startswith(DETAILS_HEADER)
    assert TOTALS_FRAME.startswith(TOTALS_HEADER)


def test_parse_details():
    details = parse_details(DETAILS_FRAME)
    assert details is not None
    assert details.status_code == 4
    assert details.pv_voltage_v == 393.4
    assert details.pv_current_a == 10.11
    assert details.pv_power_w == 3978.0
    assert details.grid_voltage_v == 242.6
    assert details.grid_current_a == 15.74
    assert details.delivered_power_w == 3819.0
    assert details.device_temperature_c == 40.0
    assert details.raw_yield_wh == 9716.0
    assert details.checksum == "\ufffd"
    assert details.inverter_type == "SP4600"


def test_parse_totals():
    totals = parse_totals(TOTALS_FRAME)
    assert totals is not None
    assert totals.daily_max_power_w == 5452.0
    assert totals.daily_energy_wh == 12798.0
    assert totals.lifetime_kwh == 6926.5
    assert totals.partial_kwh == 8980.5
    assert totals.daily_running_hours == "7:38"
    assert totals.lifetime_running_hours == "4359:19"
    assert totals.partial_running_hours == "4359:19"


def test_truncated_frames_are_rejected():
    assert parse_details(DETAILS_FRAME[:-1]) is None
    assert parse_totals(TOTALS_FRAME[:-1]) is None


def test_wrong_header_or_inverter_is_rejected():
    assert parse_details(b"\n*013" + DETAILS_FRAME[5:]) is None
    wrong_type = DETAILS_FRAME.replace(b"SP4600", b"XX4600")
    assert parse_details(wrong_type) is None


def test_empty_numeric_field_is_rejected():
    empty_voltage = DETAILS_FRAME.replace(b"393.4", b"     ")
    assert parse_details(empty_voltage) is None
    empty_totals = TOTALS_FRAME.replace(b"69265", b"     ")
    assert parse_totals(empty_totals) is None


def test_garbage_checksum_is_kept_not_validated():
    details = parse_details(DETAILS_FRAME.replace(b"\xef", b"x"))
    assert details is not None
    assert details.checksum == "x"


def test_status_labels_and_kinds():
    assert status_label(4) == "Feed-in mode"
    assert status_kind(4) == "ok"
    assert status_kind(10) == "error"
    assert status_kind(18) == "error"
    assert status_kind(59) == "error"
    assert status_kind(1) == "warn"
    assert status_kind(99) == "warn"
    assert status_label(99) == "Unknown status 99"
    assert status_label(58) == "Overtemperature control board "
