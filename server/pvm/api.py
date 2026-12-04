"""FastAPI application: typed JSON API and static UI."""

from __future__ import annotations

import logging
import os
import shutil
import sqlite3
import threading
from contextlib import asynccontextmanager
from datetime import date, datetime

from fastapi import FastAPI, Query, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from . import __version__
from .config import Config, load_config, setup_logging
from .protocol import status_kind, status_label
from .serial_worker import (
    RealtimeSnapshot,
    SerialWorker,
    get_snapshot,
    monitoring_active,
    snapshot_from_row,
)
from .storage import Storage

logger = logging.getLogger("pvm.api")

CSP = (
    "default-src 'self'; img-src 'self' data:; "
    "style-src 'self' 'unsafe-inline'; script-src 'self'"
)

# PWA icons are unversioned files; allow a short cache but keep them fresh.
_ICON_CACHE = "public, max-age=86400"


def _round(value, digits: int):
    return None if value is None else round(value, digits)


def _round_int(value):
    return None if value is None else int(round(value))


def _iso(ts: int | None, tz) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, tz).isoformat(timespec="seconds")


def create_app(config: Config, start_worker: bool = True) -> FastAPI:
    storage = Storage(
        config.storage.db_path,
        config.plant.tz,
        config.storage.raw_retention_days,
        config.storage.minute_retention_days,
        config.storage.maintenance_enabled,
    )
    state_lock = threading.Lock()
    snapshot = RealtimeSnapshot()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        setup_logging()
        storage.init()
        worker = None
        if config.serial.enabled and start_worker:
            worker = SerialWorker(config, storage, state_lock, snapshot)
            worker.start()
            logger.info("serial worker enabled")
        else:
            logger.info("serial worker disabled; API reads the database")
        try:
            yield
        finally:
            if worker is not None:
                worker.stop()
                worker.join(timeout=10)

    app = FastAPI(
        title="PVM API",
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )
    app.add_middleware(GZipMiddleware, minimum_size=1024)

    @app.middleware("http")
    async def headers(request: Request, call_next):
        response = await call_next(request)
        path = request.url.path
        if path.startswith("/api/"):
            response.headers["Access-Control-Allow-Origin"] = "*"
            response.headers["Cache-Control"] = "no-store"
        elif path == "/":
            response.headers["Cache-Control"] = "no-cache"
        elif path.startswith("/assets/"):
            response.headers["Cache-Control"] = (
                "public, max-age=31536000, immutable"
            )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "SAMEORIGIN"
        response.headers["Content-Security-Policy"] = CSP
        return response

    def current_snapshot() -> RealtimeSnapshot:
        snap = get_snapshot(state_lock, snapshot)
        if snap.ts is None:
            row = storage.latest()
            if row is not None:
                snap = snapshot_from_row(row)
        return snap

    def state_of(snap: RealtimeSnapshot, now: float) -> tuple[str, int | None]:
        if snap.ts is None:
            return "offline", None
        age = max(0, int(now - snap.ts))
        if not config.serial.enabled:
            return "offline", age
        if age <= max(30, config.serial.details_delay * 3) and monitoring_active(
            config.serial.monitor_start,
            config.serial.monitor_stop,
            datetime.now(config.plant.tz).time(),
        ):
            return "live", age
        if age <= 300:
            return "stale", age
        return "offline", age

    # -- API -----------------------------------------------------------

    @app.get("/api/realtime")
    def realtime():
        snap = current_snapshot()
        now = datetime.now(config.plant.tz)
        state, age = state_of(snap, datetime.now().timestamp() if snap.ts else 0)
        ref_daily, _ = storage.reference(now.month)
        body = {
            "timestamp": _iso(snap.ts, config.plant.tz),
            "timestamp_unix": snap.ts,
            "status_code": snap.status_code,
            "status": status_label(snap.status_code) if snap.status_code is not None else None,
            "status_kind": status_kind(snap.status_code) if snap.status_code is not None else None,
            "state": state,
            "age_seconds": age,
            "generator_voltage_v": _round(snap.pv_voltage_v, 1),
            "generator_current_a": _round(snap.pv_current_a, 2),
            "generator_power_w": _round_int(snap.pv_power_w),
            "grid_voltage_v": _round(snap.grid_voltage_v, 1),
            "grid_current_a": _round(snap.grid_current_a, 2),
            "delivered_power_w": _round_int(snap.delivered_power_w),
            "device_temperature_c": _round_int(snap.device_temperature_c),
            "daily_yield_kwh": _round(
                (snap.effective_wh / 1000.0) if snap.effective_wh is not None else None,
                3,
            ),
            "reference_kwh_today": _round(ref_daily / 1000.0, 3),
            "inverter_type": snap.inverter_type or "SP4600",
            "lifetime_kwh": _round(
                float(storage.meta_get("lifetime_kwh"))
                if storage.meta_get("lifetime_kwh") is not None
                else None,
                1,
            ),
            "lifetime_running_hours": storage.meta_get("lifetime_running_hours"),
        }
        return JSONResponse(body)

    @app.get("/api/daily")
    def daily(date_str: str = Query(..., alias="date")):
        try:
            day = date.fromisoformat(date_str)
        except ValueError:
            return JSONResponse({"detail": "invalid date"}, status_code=400)
        points, resolution = storage.day_points(day)
        row = storage.day_summary(day)
        summary = None
        if row is not None:
            summary = {
                "energy_kwh": _round(row["energy_wh"] / 1000.0, 3),
                "peak_power_w": _round_int(row["peak_delivered_w"]),
                "pv_peak_w": _round_int(row["peak_pv_w"]),
            }
        elif points:
            summary = {
                "energy_kwh": _round(
                    max((p["energy_kwh"] or 0.0) for p in points), 3
                ),
                "peak_power_w": _round_int(
                    max((p["power_w"] or 0.0) for p in points)
                ),
                "pv_peak_w": _round_int(
                    max((p["pv_power_w"] or 0.0) for p in points)
                ),
            }
        ref_daily, ref_month = storage.reference(day.month)
        for point in points:
            point["power_w"] = _round_int(point["power_w"])
            point["pv_power_w"] = _round_int(point["pv_power_w"])
            point["temperature_c"] = _round_int(point["temperature_c"])
            point["energy_kwh"] = _round(point["energy_kwh"], 3)
        return JSONResponse(
            {
                "date": day.isoformat(),
                "resolution_seconds": resolution,
                "points": points,
                "summary": summary,
                "reference_kwh": _round(ref_daily / 1000.0, 3),
                "reference_month_kwh": _round(ref_month, 3),
            }
        )

    @app.get("/api/monthly")
    def monthly(month: str = Query(...)):
        try:
            if len(month) != 7 or month[4] != "-":
                raise ValueError
            year_part, month_part = month.split("-")
            if len(year_part) != 4 or len(month_part) != 2:
                raise ValueError
            data = storage.month_data(month)
        except ValueError:
            return JSONResponse({"detail": "invalid month"}, status_code=400)
        for item in data["days"]:
            item["production_kwh"] = _round(item["production_kwh"], 3)
            item["reference_kwh"] = _round(item["reference_kwh"], 3)
            item["peak_power_w"] = _round_int(item["peak_power_w"])
        data["reference_daily_kwh"] = _round(data["reference_daily_kwh"], 3)
        data["reference_month_kwh"] = _round(data["reference_month_kwh"], 3)
        data["total_kwh"] = _round(data["total_kwh"], 3)
        return JSONResponse(data)

    @app.get("/api/yearly")
    def yearly(year: str = Query(...)):
        try:
            if len(year) != 4:
                raise ValueError
            year_int = int(year)
            data = storage.year_data(year_int)
        except ValueError:
            return JSONResponse({"detail": "invalid year"}, status_code=400)
        for item in data["months"]:
            item["production_kwh"] = _round(item["production_kwh"], 3)
            item["reference_kwh"] = _round(item["reference_kwh"], 3)
        data["total_kwh"] = _round(data["total_kwh"], 3)
        data["reference_total_kwh"] = _round(data["reference_total_kwh"], 3)
        return JSONResponse(data)

    @app.get("/api/coverage")
    def coverage():
        return JSONResponse(storage.coverage())

    @app.get("/api/health")
    def health():
        today = datetime.now(config.plant.tz).date().isoformat()
        snap = get_snapshot(state_lock, snapshot)
        now = datetime.now().timestamp()
        if snap.ts is None:
            row = storage.latest()
            if row is not None:
                snap = snapshot_from_row(row)
        try:
            conn = storage.read()
            try:
                measurements = conn.execute(
                    "SELECT COUNT(*) FROM measurements"
                ).fetchone()[0]
            finally:
                conn.close()
            cov = storage.coverage()
            db_size = (
                os.path.getsize(config.storage.db_path)
                if os.path.exists(config.storage.db_path)
                else 0
            )
            disk_free = shutil.disk_usage(
                os.path.dirname(os.path.abspath(config.storage.db_path))
            ).free
        except (sqlite3.Error, OSError) as exc:
            logger.error("health check failed: %s", exc)
            return JSONResponse(
                {"status": "error", "detail": str(exc)}, status_code=503
            )
        body = {
            "status": "ok",
            "version": __version__,
            "today": today,
            "serial": {
                "enabled": config.serial.enabled,
                "connected": snap.connected,
                "last_frame_at": _iso(snap.ts, config.plant.tz),
                "last_frame_age_seconds": (
                    max(0, int(now - snap.ts)) if snap.ts is not None else None
                ),
                "last_error": snap.last_error,
                "frames_total": snap.frames_total,
                "frames_invalid": snap.frames_invalid,
            },
            "db": {
                "path": config.storage.db_path,
                "size_bytes": db_size,
                "first_day": cov["first_day"],
                "last_day": cov["last_day"],
                "measurements": measurements,
            },
            "disk_free_bytes": disk_free,
        }
        return JSONResponse(body)

    # -- static UI -----------------------------------------------------

    dist = config.web.dist_dir

    def static_file(name: str, media_type: str, cache_control: str):
        path = os.path.join(dist, name)
        if not os.path.isfile(path):
            return JSONResponse({"detail": "not found"}, status_code=404)
        return FileResponse(
            path, media_type=media_type, headers={"Cache-Control": cache_control}
        )

    @app.get("/", include_in_schema=False)
    def index():
        path = os.path.join(dist, "index.html")
        if not os.path.isfile(path):
            return PlainTextResponse(
                "Web UI not built (run npm run build)", status_code=503
            )
        return FileResponse(path, headers={"Cache-Control": "no-cache"})

    @app.get("/favicon.svg", include_in_schema=False)
    def favicon():
        return static_file("favicon.svg", "image/svg+xml", "no-cache")

    @app.get("/manifest.webmanifest", include_in_schema=False)
    def manifest():
        return static_file(
            "manifest.webmanifest", "application/manifest+json", "no-cache"
        )

    @app.get("/sw.js", include_in_schema=False)
    def service_worker():
        return static_file("sw.js", "text/javascript; charset=utf-8", "no-cache")

    @app.get("/apple-touch-icon-180.png", include_in_schema=False)
    @app.get("/apple-touch-icon.png", include_in_schema=False)
    def apple_touch_icon():
        return static_file("apple-touch-icon-180.png", "image/png", _ICON_CACHE)

    @app.get("/icon-192.png", include_in_schema=False)
    def icon_192():
        return static_file("icon-192.png", "image/png", _ICON_CACHE)

    @app.get("/icon-512.png", include_in_schema=False)
    def icon_512():
        return static_file("icon-512.png", "image/png", _ICON_CACHE)

    @app.get("/icon-maskable-512.png", include_in_schema=False)
    def icon_maskable_512():
        return static_file("icon-maskable-512.png", "image/png", _ICON_CACHE)

    assets = os.path.join(dist, "assets")
    if os.path.isdir(assets):
        app.mount("/assets", StaticFiles(directory=assets), name="assets")

    return app


class _LazyApp:
    """Build the real app on the first ASGI call.

    This keeps ``import pvm.api`` usable in tooling and image smoke tests
    without a mounted ``/data/pvm.toml``; uvicorn's startup call still loads
    and validates the configuration, failing fast when it is missing.
    """

    def __init__(self) -> None:
        self._app: FastAPI | None = None

    async def __call__(self, scope, receive, send):
        if self._app is None:
            self._app = create_app(load_config())
        await self._app(scope, receive, send)


app = _LazyApp()
