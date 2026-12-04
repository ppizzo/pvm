# PVM 2.0 — PhotoVoltaic Monitor

PVM monitors a **Kaco SP4600** grid-tied inverter over RS485 and publishes live and historical production data. It runs as a single container on a Raspberry Pi 3 and serves a responsive dark dashboard, a typed JSON API, and the legacy `/rt.json` feed.

The rebuild replaces the old two-thread pandas/Taipy application with:

- one serial polling thread that owns the port;
- an indexed SQLite database with tiered retention;
- FastAPI with no ORM and no pandas;
- a static vanilla TypeScript + Tailwind + Apache ECharts dashboard;
- a byte-compatible `/rt.json` endpoint for the existing consumer.

Deployment: behind an existing nginx reverse proxy with TLS.

<p align="center">
  <img src="docs/diagrams/architecture.svg" alt="PVM system architecture: inverter, serial worker, SQLite, FastAPI, nginx, dashboard and legacy consumer" width="100%">
</p>

## Highlights

- **Live dashboard** — delivered/generator power, daily and lifetime energy, grid and generator voltage/current, temperature, inverter status. Values update every 10 s without reloading the page.
- **History** — selected-day power and cumulative energy, monthly daily-production bars, yearly monthly-production bars, with design-reference lines and date navigation.
- **One serial owner** — reconnects after USB unplug/replug, resynchronises on garbage bytes, skips malformed frames, handles inverter counter resets and midnight rollover.
- **Tiered storage** — 10 s samples for 90 days, 1-minute averages to 2 years, 5-minute averages beyond that, and one permanent `daily_summary` row per day.
- **Legacy compatibility** — `GET /rt.json` preserves the original key names, key order, string-typed values, timestamp format and CORS header. `/api/*` is the new typed API.
- **Deterministic simulator** — a synthetic inverter on a PTY exercises the real pyserial path on a laptop.
- **No external assets** — fonts, icons and charts are bundled; no CDNs, analytics or authentication.

## Stack

| Layer | Technology |
|---|---|
| Runtime | Python 3.12, FastAPI, uvicorn, pyserial |
| Storage | SQLite (stdlib `sqlite3`, WAL), no ORM |
| Frontend | TypeScript 5, Vite 5, Tailwind CSS 3, ECharts 5 |
| Packaging | Multi-stage Docker image, `linux/arm64` |
| Edge | External nginx reverse proxy, TLS termination |

## Repository layout

```text
server/pvm/
  config.py          TOML config, validation, stdout logging
  protocol.py        Kaco #010 / #013 frame parsing and status labels
  energy.py          local-day boundaries and counter-reset tracker
  storage.py         schema, writes, queries, tiering, maintenance
  serial_worker.py   single polling thread, reconnect, legacy rt.json
  api.py             FastAPI app, JSON endpoints, static UI
  simulator.py       synthetic inverter frames
tools/
  import_legacy.py   idempotent, tiered history importer
  make_demo_db.py    deterministic demo database
  simulate_inverter.py  PTY wrapper around the simulator
tests/               protocol, storage, API, importer and worker tests
web/                 index.html, TypeScript sources, Vite/Tailwind config
deploy/              Pi, local and simulator configs + run script
docs/diagrams/       architecture, storage and deployment diagrams
Dockerfile            Node build stage + Python runtime
```

## Quick start with Docker

No host Python, pip or uvicorn is required.

```sh
docker buildx build --platform linux/arm64 -t pvm:2 --load .
```

### Simulator + dashboard in one container

Docker Desktop cannot see a macOS PTY, so run the simulator **inside** the same container as the app:

```sh
docker run -d --name pvm-sim -p 8098:8000 \
  -v "$PWD/deploy/config.sim.toml:/tmp/sim.toml:ro" \
  -e PVM_CONFIG=/tmp/sim.toml \
  pvm:2 sh -c '
    python /app/tools/simulate_inverter.py --link /tmp/pvm-sim-tty --start-time 13:00 --speed 60 >/tmp/sim.log 2>&1 &
    exec uvicorn --app-dir server pvm.api:app --host 0.0.0.0 --port 8000 --no-access-log
  '
docker logs -f pvm-sim
```

Open <http://localhost:8098/>. The card timestamp and charts advance while the simulator runs.

### Demo database, no serial

```sh
mkdir -p /tmp/pvm-app
docker run --rm --user "$(id -u):$(id -g)" -v /tmp/pvm-app:/data pvm:2 \
  python /app/tools/make_demo_db.py --out /data/pvm-smoke.db --date 2026-06-15 --days 3
cp deploy/smoke.toml /tmp/pvm-app/pvm.toml

docker run -d --name pvm-app -p 8099:8000 \
  --user "$(id -u):$(id -g)" \
  -v /tmp/pvm-app:/data -e PVM_CONFIG=/data/pvm.toml pvm:2
```

Open <http://localhost:8099/?date=2026-06-15>. `smoke.toml` disables serial, so the live cards show `Offline` while history renders.

## Local development

Requires Python 3.12+ and Node 20+.

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements-dev.txt
pytest -q
```

Frontend:

```sh
cd web
npm ci
npm run typecheck
npm run build
```

Run the API against the demo database:

```sh
python tools/make_demo_db.py --out /tmp/pvm-demo.db --date 2026-06-15 --days 3
PVM_CONFIG=deploy/config.local.toml PVM_SERIAL_ENABLED=0 \
  uvicorn --app-dir server pvm.api:app --port 8099
```

### Host simulator

On macOS/Linux the simulator exposes a pseudo-terminal:

```sh
python tools/simulate_inverter.py --link /tmp/pvm-sim-tty --start-time 13:00 --speed 60
PVM_CONFIG=deploy/config.sim.toml \
  uvicorn --app-dir server pvm.api:app --port 8098
```

`--speed 60` advances one simulated minute per real second; `--start-time 13:00` starts at peak sun.

## Configuration

Configuration is TOML, loaded from `PVM_CONFIG` (default `/data/pvm.toml`). `PVM_SERIAL_ENABLED` and `PVM_LOG_LEVEL` override the file.

| Section | Keys |
|---|---|
| `[serial]` | `device`, `baudrate`, `details_delay`, `totals_delay`, `enabled`, `monitor_start`, `monitor_stop` |
| `[storage]` | `db_path`, `raw_retention_days`, `minute_retention_days`, `housekeeping_time`, `maintenance_enabled` |
| `[web]` | `dist_dir`, `legacy_rt_json` |
| `[plant]` | `name`, `timezone`, `inverter_type` |

Use `config.toml.example` as the starting point. `deploy/config.pi.toml` is the production config; `deploy/config.local.toml` and `deploy/config.sim.toml` are for local runs.

## API

| Endpoint | Description |
|---|---|
| `GET /api/realtime` | Latest frame, status label/kind, live/stale/offline state, daily and lifetime energy |
| `GET /api/daily?date=YYYY-MM-DD` | Bucketed power/temperature/energy points, daily summary and design reference |
| `GET /api/monthly?month=YYYY-MM` | Every calendar day with production, peak power and reference |
| `GET /api/yearly?year=YYYY` | Twelve months with production and reference totals |
| `GET /api/coverage` | First and last day present in `daily_summary` |
| `GET /api/health` | Version, today, serial state, DB size/counts, free disk |
| `GET /rt.json` | Legacy feed: 12 keys, string values, `application/json; charset=utf-8`, CORS `*` |
| `GET /` | Static dashboard from `web/dist` |

OpenAPI is available at `/api/openapi.json`. All API responses are `Cache-Control: no-store`; `/rt.json` is `no-cache`.

## Storage and retention

<p align="center">
  <img src="docs/diagrams/storage-model.svg" alt="PVM SQLite tables and tiered retention" width="100%">
</p>

Timestamps are UTC epoch seconds. Day boundaries, chart labels and `daily_summary.day` use `Europe/Rome`, including DST transitions.

`measurements` is append-only and keyed by `ts`. `daily_summary` is recomputed from measurements after restarts and imports. `reference_month` holds the 12 design values used for dashed reference lines. `meta` stores schema version, lifetime counters and maintenance watermarks. `import_log` makes legacy imports resumable and idempotent.

Maintenance compacts only complete 60 s / 300 s buckets, so a partial average can never replace a full one. Daily summaries are never compacted away.

### Importing history

Legacy databases are opened read-only. Archives (`.xz`) are decompressed to a temporary file, imported and deleted; live `.db` files are read incrementally by `rowid`. Rows are tiered by age, daily summaries are recomputed from the target, and reruns only add new rows.

```sh
docker run --rm --user 1000:1000 -v /data/pvm:/data pvm:2 \
  python /app/tools/import_legacy.py --source-dir /data --target /data/pvm-v2.db
```

The importer discovers `pvm-*.db` and `pvm-*.db.xz`, excludes known bad/duplicate files, reports coverage gaps by year, and exits 0 even when history is incomplete. The current history has a deliberate `2015–2021` gap.

## Deployment

<p align="center">
  <img src="docs/diagrams/deployment.svg" alt="PVM deployment from Mac build to Raspberry Pi container behind nginx" width="100%">
</p>

Build and transfer the arm64 image from the Mac:

```sh
docker buildx build --platform linux/arm64 -t pvm:2 --load .
docker save pvm:2 | gzip -1 | ssh inverter-host 'gunzip | docker load'
```

On the Pi, `/data/pvm/pvm.toml` comes from `deploy/config.pi.toml`; start the container with `deploy/run-pvm.sh`. The script publishes port `82`, mounts `/data/pvm` and `/dev`, adds the `dialout` group and sets `--restart unless-stopped`.

For registry-based deploys, use the Compose file instead:

```sh
cp deploy/docker-compose.pi.yml /data/pvm/
cp deploy/pvm.env.example /data/pvm/.env
# edit PVM_IMAGE, PVM_UID, PVM_GID and DIALOUT_GID in /data/pvm/.env

docker rm -f pvm 2>/dev/null || true
docker compose --env-file /data/pvm/.env -f /data/pvm/docker-compose.pi.yml pull
docker compose --env-file /data/pvm/.env -f /data/pvm/docker-compose.pi.yml up -d
```

The Compose file keeps the same port, volumes, device-cgroup rules, user mapping, restart policy, log rotation and healthcheck. Keep `/data/pvm/.env` out of git.

nginx terminates TLS for the public dashboard hostname and forwards to the inverter host on port 82. The old collector (`pvm.service`), old Taipy container, old database and old image are retained until the new stack has passed its cutover checks and 24 hours of operation.

Do not run `git pull` or modify the old `/data/pvm` checkout on the Pi: rollback depends on it.

## Compatibility notes

- Protocol offsets in `documentation/fields` are load-bearing. Do not “fix” field widths or the checksum; the legacy checksum check was broken and is intentionally not performed.
- `/rt.json` values stay strings. Consumers that need numbers should move to `/api/realtime`.
- Unknown/malformed frames are logged, counted in `frames_invalid` and skipped; they do not stop the worker.
- The site is intentionally read-only and unauthenticated, matching the previous deployment.

## Development notes

Agent and contributor instructions live in [AGENTS.md](AGENTS.md). The short version:

```sh
pytest -q
cd web && npm ci && npm run typecheck && npm run build
```

The Docker image is the deployment artifact; the Pi does not need a Python environment, pip installs or a git checkout.

## License

GPL-3.0. See [LICENSE](LICENSE).
