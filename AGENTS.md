# AGENTS.md

Instructions for agents and contributors working on PVM 2.0.

## Read first

- `README.md` — user-facing overview, commands and deployment model.
- `documentation/fields` — the byte-level RS485 reference. Treat the offsets as load-bearing.
- `docs/diagrams/` — architecture, storage and deployment contracts. Update the relevant diagram when changing those contracts.
- `server/pvm/protocol.py`, `storage.py`, `serial_worker.py`, `api.py` — the compatibility surface.

## Non-negotiables

1. **Never commit to `main`.** Work on a local branch and commit there. Do not push to any remote unless the user explicitly asks.
2. **Do not touch the old `/data/pvm` checkout or production data on the Pi.** Rollback depends on the old collector, old database and old image.
3. **One serial owner.** Exactly one thread may open the serial port or write to the inverter. Do not add a second reader/writer, and do not share the writer connection across threads.
4. **Preserve the legacy protocol.** Do not “fix” field widths, the one-character status slice or the checksum. The legacy checksum check is known broken; validating it would drop valid frames.
5. **Preserve `/rt.json`.** Exact key names, key order, string-typed values, timestamp format, `Content-Type: application/json; charset=utf-8`, CORS `*` and `Cache-Control: no-cache`. Consumers needing numbers must use `/api/realtime`.
6. **No pandas, no ORM.** Use stdlib `sqlite3` and plain Python structures.
7. **No new runtime dependency** without a concrete need and a check that it fits the Pi’s 1 GB RAM / arm64 image.
8. **No external requests from the UI.** Fonts, icons and charts are bundled; no CDNs, analytics, telemetry or localStorage.
9. **No authentication.** The dashboard and API are intentionally read-only and unauthenticated, matching the previous site. Do not add users or login.

## Branch and commit workflow

- Confirm the current branch before editing: `git branch --show-current`.
- Keep `main` untouched. Create/continue a local topic branch (for example `pvm-2`).
- Do not rewrite unrelated work or discard untracked data. Old DBs, logs, `www/rt.json`, `img/`, `test/` fixtures and `.taipy/` are user data.
- Commit only source, tests, configs, docs and the lockfile. Never commit `web/dist`, `web/node_modules`, `.venv`, `pvm*.db*`, logs, `pvm.toml`, `rt*.json` or `__pycache__`.
- Use `commit.draft()` in the eval tooling for selective commits when available; otherwise `git add` only the files you changed.
- Do not use `git add -A` in this repository.

## Repository map

```text
server/pvm/config.py          frozen dataclasses, TOML/env validation, logging
server/pvm/protocol.py        frame constants, parsers, STATUS_LABELS, status_kind
server/pvm/energy.py          local_day, day_bounds_utc, DailyEnergyTracker
server/pvm/storage.py         schema, inserts, queries, maintenance, imports
server/pvm/serial_worker.py   polling thread, reconnect, legacy_payload, rt.json
server/pvm/api.py             create_app, endpoints, static UI, lazy module app
server/pvm/simulator.py       deterministic frame generator
tools/import_legacy.py        tiered/idempotent legacy import
tools/make_demo_db.py         deterministic demo DB
tools/simulate_inverter.py    PTY wrapper for the simulator
tests/                         unit/API/importer tests; no real serial
web/src/                       TypeScript dashboard sources
deploy/                        Pi, local and simulator configs + run-pvm.sh
docs/diagrams/                 SVG architecture/storage/deployment diagrams
```

## Local setup and checks

Backend:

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

Local app:

```sh
python tools/make_demo_db.py --out /tmp/pvm-demo.db --date 2026-06-15 --days 3
PVM_CONFIG=deploy/config.local.toml PVM_SERIAL_ENABLED=0 \
  uvicorn --app-dir server pvm.api:app --port 8099
```

Simulator on the host:

```sh
python tools/simulate_inverter.py --link /tmp/pvm-sim-tty --start-time 13:00 --speed 60
PVM_CONFIG=deploy/config.sim.toml \
  uvicorn --app-dir server pvm.api:app --port 8098
```

Docker smoke:

```sh
docker buildx build --platform linux/arm64 -t pvm:2 --load .
docker run --rm pvm:2 python -c "import fastapi, serial, pvm.api; print('ok')"
```

Do not run the full build or whole suite repeatedly while edits are still in flight. Run the narrow tests for the changed area first, then the full suite once at the end.

## Backend rules

### Configuration

- `load_config()` reads the argument, then `PVM_CONFIG`, then `/data/pvm.toml`.
- Errors must include the config path and the offending value.
- `SerialConfig.monitor_start/stop` are `datetime.time`; `PlantConfig.tz` is a `ZoneInfo`.
- `setup_logging()` writes to stdout only. Container log rotation is handled by Docker; do not add file handlers.
- Do not add a config key without updating `config.toml.example`, `deploy/config.pi.toml`, `deploy/config.local.toml` and `deploy/config.sim.toml` where relevant.

### Time

- Store UTC epoch seconds in `measurements.ts`.
- Use `local_day(ts, tz)` and `day_bounds_utc(day, tz)` for Europe/Rome boundaries. Never assume a day is 86,400 seconds; DST days are 23 or 25 hours.
- `daily_summary.day` is `YYYY-MM-DD` in `Europe/Rome`.
- API timestamps are ISO 8601 with the local offset; `/rt.json` timestamps are `YYYY-MM-DD HH:MM:SS` local.

### SQLite

- Schema version is `2`; `Storage.init()` must raise on an unknown version. There is no migration path — a schema change requires an explicit design and importer/upgrade plan.
- WAL mode, `synchronous=NORMAL`, `busy_timeout=5000`.
- The serial worker owns one long-lived writer connection. API reads use short-lived connections.
- Batched writes/imports use `Storage.transaction(conn)`.
- `measurements.ts` is the primary key. Do not add redundant indexes without evidence.
- `upsert_daily()` is monotonic: energy and peaks must never decrease.
- Maintenance may only compact complete buckets. Aligning chunk boundaries to 60 s / 300 s is deliberate; a partial bucket must never replace a full one.
- `daily_summary` must survive every tier; do not let maintenance delete it.
- `raw_compacted_until` and `minute_compacted_until` are resumable watermarks. Keep them advancing atomically with the compaction chunk.

### Serial worker and protocol

- `SerialWorker` is the only thread that touches serial or the writer connection.
- Keep the read loop resilient: reconnect forever, resync on `\n*010` / `\n*013`, discard bytes before the header, honour the 2 s deadline, reset the input buffer on failure.
- Malformed or missing frames increment `frames_invalid`, log, and are skipped. They must not stop polling.
- Preserve the inverter counter reset guard (`DailyEnergyTracker`): raw counters can reset after a power cycle.
- `legacy_payload()` is shared by the worker and API. Keep its insertion order and formatting exact.
- `/rt.json` must be regenerated from the latest DB row after a restart, not only from memory. `legacy_rt_json` writes are `path + ".tmp"` → `os.replace`.
- The worker does not decide live/stale/offline; the API does from the snapshot age and monitoring window.

### API

- `create_app(config, start_worker=True)` is the only app factory. Tests use `start_worker=False`.
- The module-level app is lazy so `import pvm.api` works without `/data/pvm.toml`; uvicorn’s first call must still validate config and fail fast.
- Preserve response envelopes, rounding and null semantics exactly. See `tests/test_api.py`.
- `/api/*` and `/rt.json` get CORS `*`. API responses are `no-store`; `/rt.json` is `no-cache`.
- Security headers (nosniff, SAMEORIGIN, CSP) are added by middleware. Do not loosen CSP to load external assets.
- Static UI: `/` returns 503 text when `web/dist/index.html` is missing; API must keep working.
- Missing/invalid query parameters: invalid dates/months/years return 400 with `{"detail": ...}`. Future dates return empty data, not errors.

## Frontend rules

- Vanilla TypeScript (`strict`), Vite, Tailwind utilities plus the CSS token layer. No React/Vue/Svelte.
- Colors come from CSS variables in `web/src/styles.css` (`--bg`, `--surface`, `--border`, `--text`, `--muted`, `--accent`, `--accent-2`, `--success`, `--warning`, `--danger`). Use them; do not introduce a second palette.
- Use ECharts modular imports already registered in `charts.ts`. Keep stable series `id`s and update with `setOption(option, { notMerge: false, lazyUpdate: true })`; never dispose/recreate a chart on refresh.
- When a series has no data, call `chart.clear()` and show the HTML empty overlay. Do not draw only reference lines.
- Do not add external fonts, icon packs, CDNs, analytics or `localStorage`.
- Keep the layout responsive: no horizontal overflow at 390 px; charts are 300/320/380 px tall by breakpoint; controls remain at least 44 px.
- Current live-card contract: eight equal-width cards, two rows on desktop. First row **Generator power · Delivered power · Status · Daily energy**; second row **Generator · Grid · Temperature · Lifetime energy**. Icons are decorative (`aria-hidden`) and must not replace labels.
- The Status card mirrors `/api/realtime`: label, `Code N · Live/Stale/Offline`, and green/red icon for `ok`/`error`; connection failures show `Connection lost / Retrying…`.
- Polling: realtime every 10 s, charts every 60 s when viewing today and every 5 min otherwise. Pause when hidden, refresh immediately when visible, use `AbortController`, keep the last good data on failure.
- `npm run build` runs `tsc --noEmit` first. Typecheck and build must both pass.
- Update `docs/diagrams/architecture.svg` or `deployment.svg` when the topology changes.

## Legacy importer rules

- Open sources read-only (`file:...?mode=ro`). Never modify or delete a source database.
- `.xz` archives are streamed to `import-tmp-*` in the target directory, imported, and removed in `finally`; check free disk before extraction.
- `.db` sources are incremental by `rowid`; archives are skipped when `import_log.complete = 1`.
- Tier by age on import: ≤ 90 days raw, ≤ 2 years 60 s buckets, older 300 s buckets.
- Recompute daily summaries from the target after each day. Fall back to the last `daily_totals` row only when no measurements exist.
- Update `import_log` in the same transaction as the day’s rows. Keep reruns idempotent.
- Report gaps by year; do not invent missing history. Exit 0 when at least one readable source was imported.
- Recovery via `sqlite3 .recover` is allowed; if detail recovery fails, import totals only and say so.

## Deployment rules

- Build on the Mac (`docker buildx --platform linux/arm64`), transfer with `docker save | gzip | ssh`, never install Python on the Pi.
- Pi config lives at `/data/pvm/pvm.toml`; data at `/data/pvm`; container port 8000 published as host 82.
- Serial access uses the `/dev` mount plus device-cgroup rules and the `dialout` group. If that fails, fall back to an explicit `--device=/dev/ttyACM0` and restart after a stale USB reconnect.
- Preserve `--restart unless-stopped`, log rotation (`max-size=10m`, `max-file=3`) and `--user 1000:1000`.
- `deploy/docker-compose.pi.yml` is the registry-pull alternative. Keep its image configurable through `PVM_IMAGE`; never commit `.env` or hardcode a private registry, hostname or IP.
- Cutover requires stopping/disabling `pvm.service` with sudo and removing the old Taipy container. Do not perform cutover or rollback unless the user explicitly authorizes it.
- Keep the old image, old database and old checkout for rollback until 24 hours of green checks.

## Definition of done

A change is done only when the checks that cover it have run after the last edit:

- Backend: targeted tests, then `pytest -q` at the end.
- Frontend: `npm run typecheck` and `npm run build`; for visible changes, open the page at 1440×900 and 390×844, check console errors and horizontal overflow.
- Protocol/storage/worker: exact frame vectors and maintenance tier tests must stay green.
- API: `/rt.json` key order/string types and `/api/*` null/rounding behavior must stay covered.
- Docker/image changes: arm64 build plus `python -c "import fastapi, serial, pvm.api"`.
- Docs/diagrams: update alongside the code; keep SVGs self-contained and viewBox-scalable.

## Common pitfalls

- **DST:** use zoneinfo boundaries; do not divide by 86400 to find tomorrow.
- **Bucket alignment:** compacting a partial bucket replaces a full average and silently corrupts charts.
- **Legacy JSON:** numbers instead of strings break the existing consumer.
- **Serial concurrency:** a second reader causes interleaved bytes, missing frames and fake checksum errors.
- **Restart state:** recompute yesterday/today and restore `DailyEnergyTracker` from `daily_summary`; otherwise energy jumps backwards.
- **Config import:** keep the module-level API app lazy; smoke tests import without `/data/pvm.toml`.
- **UI polling:** do not reload the page, do not create a chart per refresh, and do not let stale responses overwrite a newer date.
- **Data:** never delete old DBs, archives or `/data/pvm` contents without explicit approval.
