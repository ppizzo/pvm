"""Configuration loading and logging setup."""

from __future__ import annotations

import logging
import os
import sys
import tomllib
from dataclasses import dataclass
from datetime import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_CONFIG_PATH = "/data/pvm.toml"

_FALSE_VALUES = {"0", "false", "no", "off"}
_TRUE_VALUES = {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class SerialConfig:
    device: str
    baudrate: int
    details_delay: int
    totals_delay: int
    enabled: bool
    monitor_start: time
    monitor_stop: time


@dataclass(frozen=True)
class StorageConfig:
    db_path: str
    raw_retention_days: int
    minute_retention_days: int
    housekeeping_time: time
    maintenance_enabled: bool


@dataclass(frozen=True)
class WebConfig:
    dist_dir: str
    legacy_rt_json: str | None


@dataclass(frozen=True)
class PlantConfig:
    name: str
    tz: ZoneInfo
    inverter_type: str


@dataclass(frozen=True)
class Config:
    serial: SerialConfig
    storage: StorageConfig
    web: WebConfig
    plant: PlantConfig


def _section(raw: dict, name: str, path: str) -> dict:
    value = raw.get(name)
    if not isinstance(value, dict):
        raise ValueError(f"{path}: missing [{name}] section")
    return value


def _get(section: dict, section_name: str, key: str, path: str):
    try:
        return section[key]
    except KeyError:
        raise ValueError(f"{path}: missing {section_name}.{key}") from None


def _get_str(section: dict, section_name: str, key: str, path: str) -> str:
    value = _get(section, section_name, key, path)
    if not isinstance(value, str) or not value:
        raise ValueError(
            f"{path}: {section_name}.{key} must be a non-empty string (got {value!r})"
        )
    return value


def _get_optional_str(section: dict, section_name: str, key: str, path: str) -> str | None:
    value = section.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{path}: {section_name}.{key} must be a string (got {value!r})")
    return value or None


def _get_int(section: dict, section_name: str, key: str, path: str) -> int:
    value = _get(section, section_name, key, path)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{path}: {section_name}.{key} must be an integer (got {value!r})")
    return value


def _get_bool(section: dict, section_name: str, key: str, path: str) -> bool:
    value = _get(section, section_name, key, path)
    if not isinstance(value, bool):
        raise ValueError(f"{path}: {section_name}.{key} must be a boolean (got {value!r})")
    return value


def _get_time(section: dict, section_name: str, key: str, path: str) -> time:
    value = _get(section, section_name, key, path)
    if not isinstance(value, str):
        raise ValueError(f"{path}: {section_name}.{key} must be HH:MM (got {value!r})")
    try:
        hour, minute = value.split(":")
        return time(int(hour), int(minute))
    except (ValueError, TypeError):
        raise ValueError(
            f"{path}: {section_name}.{key} must be HH:MM (got {value!r})"
        ) from None


def _enabled_override(path: str) -> bool | None:
    raw = os.environ.get("PVM_SERIAL_ENABLED")
    if raw is None:
        return None
    value = raw.strip().lower()
    if value in _FALSE_VALUES:
        return False
    if value in _TRUE_VALUES:
        return True
    raise ValueError(
        f"{path}: invalid PVM_SERIAL_ENABLED={raw!r} "
        f"(expected one of {sorted(_FALSE_VALUES | _TRUE_VALUES)})"
    )


def _timezone(section: dict, path: str) -> ZoneInfo:
    name = _get_str(section, "plant", "timezone", path)
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError(f"{path}: plant.timezone is not a known zone: {name!r}") from None


def load_config(path: str | None = None) -> Config:
    """Load and validate a TOML configuration file.

    The path comes from the argument, then ``PVM_CONFIG``, then
    ``/data/pvm.toml``. Missing files and invalid values raise with the path
    and the offending value in the message.
    """
    path = path or os.environ.get("PVM_CONFIG") or DEFAULT_CONFIG_PATH
    try:
        with open(path, "rb") as handle:
            raw = tomllib.load(handle)
    except FileNotFoundError:
        raise FileNotFoundError(f"configuration file not found: {path}") from None
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"{path}: invalid TOML: {exc}") from None
    except OSError as exc:
        raise OSError(f"cannot read configuration file {path}: {exc}") from exc

    serial_section = _section(raw, "serial", path)
    storage_section = _section(raw, "storage", path)
    web_section = _section(raw, "web", path)
    plant_section = _section(raw, "plant", path)

    enabled = _get_bool(serial_section, "serial", "enabled", path)
    override = _enabled_override(path)
    if override is not None:
        enabled = override

    serial = SerialConfig(
        device=_get_str(serial_section, "serial", "device", path),
        baudrate=_get_int(serial_section, "serial", "baudrate", path),
        details_delay=_get_int(serial_section, "serial", "details_delay", path),
        totals_delay=_get_int(serial_section, "serial", "totals_delay", path),
        enabled=enabled,
        monitor_start=_get_time(serial_section, "serial", "monitor_start", path),
        monitor_stop=_get_time(serial_section, "serial", "monitor_stop", path),
    )
    storage = StorageConfig(
        db_path=_get_str(storage_section, "storage", "db_path", path),
        raw_retention_days=_get_int(storage_section, "storage", "raw_retention_days", path),
        minute_retention_days=_get_int(storage_section, "storage", "minute_retention_days", path),
        housekeeping_time=_get_time(storage_section, "storage", "housekeeping_time", path),
        maintenance_enabled=_get_bool(
            storage_section, "storage", "maintenance_enabled", path
        ),
    )
    web = WebConfig(
        dist_dir=_get_str(web_section, "web", "dist_dir", path),
        legacy_rt_json=_get_optional_str(web_section, "web", "legacy_rt_json", path),
    )
    plant = PlantConfig(
        name=_get_str(plant_section, "plant", "name", path),
        tz=_timezone(plant_section, path),
        inverter_type=_get_str(plant_section, "plant", "inverter_type", path),
    )

    if serial.baudrate < 1:
        raise ValueError(f"{path}: serial.baudrate must be >= 1 (got {serial.baudrate})")
    if serial.details_delay < 1:
        raise ValueError(
            f"{path}: serial.details_delay must be >= 1 (got {serial.details_delay})"
        )
    if serial.totals_delay < serial.details_delay:
        raise ValueError(
            f"{path}: serial.totals_delay must be >= serial.details_delay "
            f"({serial.totals_delay} < {serial.details_delay})"
        )
    if storage.raw_retention_days < 1:
        raise ValueError(
            f"{path}: storage.raw_retention_days must be >= 1 "
            f"(got {storage.raw_retention_days})"
        )
    if storage.minute_retention_days <= storage.raw_retention_days:
        raise ValueError(
            f"{path}: storage.minute_retention_days must be > "
            f"storage.raw_retention_days ({storage.minute_retention_days} <= "
            f"{storage.raw_retention_days})"
        )

    return Config(serial=serial, storage=storage, web=web, plant=plant)


def setup_logging(level: str | None = None) -> None:
    """Configure stdout logging; the container runtime handles rotation."""
    name = (level or os.environ.get("PVM_LOG_LEVEL") or "INFO").upper()
    levels = logging.getLevelNamesMapping()
    if name not in levels:
        raise ValueError(f"invalid log level: {name!r}")
    logging.basicConfig(
        stream=sys.stdout,
        level=levels[name],
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
