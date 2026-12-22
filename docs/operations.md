# Operations: architecture, settings, logs

Adds details to the [README](../README.md). Database tables: [database.md](database.md).

## Modes (`MODE`)

- **`server`** (default, standalone): the logger takes over the role of the RCT portal and polls the inverter in the portal's cycle (`app/subscription.json`): subscribe to values, heartbeat, energy counters every 5 min. It is more economical than the portal, e.g. 5-minute history hourly instead of every 90 s ([polling.md](polling.md)).
- **`proxy`** (development only): forwards to `UPSTREAM_HOST` and evaluates the inverter's responses. If the upstream is not set or not reachable, `server` applies.

## Architecture

Two event loops: the main loop talks to the inverters (receive, poll, store, reload watcher); the dashboard runs in its own thread with its own loop.

- **Monitoring:** `/health` returns 503 if the main loop has not shown a sign of life for more than 60 s. After `STALL_EXIT` the dashboard thread ends the process so that Docker restarts it (Docker does not restart a container that is merely reported "unhealthy"). The main loop writes to the DB synchronously; if it waits longer than 2 s (e.g. for the write lock), all inverter connections stall, which `rct.log` reports as "main loop … blocked".
- **New code:** `app/rct_reload.py` checks for changed files every 5 s and ends the logger cleanly; Docker restarts it (`restart: unless-stopped`). Code with a syntax error or an error on import (test import in a separate process) does not trigger a restart; the error is logged.
- **Shutdown:** on `docker stop` (SIGTERM), buffered values are still written.

### Inverter outside the home network: fixed address required

**The inverter does not cope with changing IP addresses.** It does not resolve the server name again but keeps dialling the old IP. If the public IP in front of the server changes (dynamic DNS), it stays away.

- **Evidence:** a router capture at the connection of a remote inverter, about two hours after an IP change: a new attempt to the old IP every 76 s, none to the new one, and no DNS query for the server name. A fixed IP and DNS server 1.1.1.1 in the inverter did not help.
- **Workaround:** save server and port again in the RCT Power app. That only lasts until the next IP change.
- **Solution:** enter an address in the inverter that never changes. For that, connect the routers of both networks via a site-to-site VPN (e.g. WireGuard; on AVM FRITZ!Box routers "Netzwerke koppeln") and enter the internal IP of the server with port 8899 in the inverter. When the public IP changes, only the routers need to re-establish the tunnel. The two home networks need different address ranges, and only the inverter and the server should be allowed through the tunnel.

Observed on one inverter; the same is to be expected for others. With the VPN, that inverter reconnected. Whether it then survives an IP change without intervention has not been verified yet.

### Writing to the database

Live and one-minute values are held in memory immediately, so the dashboard shows them without delay. They go into the DB collected for all inverters in one commit: every `FLUSH_INTERVAL` seconds, at the end of each connection and on shutdown. The timestamp is the time of reception.

- If the DB is locked, the values stay in the buffer until the next cycle.
- On a crash or power failure, at most the last `FLUSH_INTERVAL` seconds are lost.
- 5-minute history and archive are written immediately. On a DB error the response counts as not received: the logger asks again or records the gap.
- The connection to the inverter is kept in any case.

### History and archive from the inverter

- **5-minute history:** after every connection and then hourly. On first contact everything the inverter still has for the last 28 days (`BACKFILL_DAYS` in `app/rct_inverter.py`), afterwards only the gap since the last value.
- **Energy archive:** at most once a day, only up to the stored state. A reconnect does not trigger a new read.

### Aggregating and deleting

Runs hourly (`app/rct_store.py`). Every completed day is aggregated into daily, weekly, monthly and yearly values before the detailed data is deleted after `DETAIL_DAYS` (in batches, so the logger never blocks). It looks up each inverter and measurement via the primary key instead of scanning the table. The boundary moves at midnight, so only the first run of the day deletes anything. If the completed day is in the inverter's energy archive, its exact value applies even if one-minute values were missing; week, month and year are then summed up again.

## Settings

Environment variables under `environment:`. Set your own values in `docker-compose.override.yml` (ignored by git, see [README](../README.md#settings)) rather than in `docker-compose.yml`. Changes take effect with `docker compose up -d`.

| Variable | Default | Meaning |
|---|---|---|
| `TZ` | `Europe/Berlin` | time zone of the inverter (IANA name, e.g. `Europe/London`); determines where days start in the statistics, how the inverter's local times in history and archive are read, and the backup time |
| `MODE` | `server` | see [modes](#modes-mode) |
| `UPSTREAM_HOST` / `UPSTREAM_PORT` | empty / 8899 | target in `proxy` mode |
| `LOG_LEVEL` | `INFO` | verbosity of `data/rct.log` |
| `AUTO_RELOAD` | 1 | restart on changed code |
| `SAMPLE_INTERVAL` | 60 s | minimum interval of one-minute values |
| `FLUSH_INTERVAL` | 60 s | cycle for writing to the DB |
| `DETAIL_DAYS` | 500 | retention of detailed data in days (roughly 0.3 GB per inverter in 500 days, plus `BACKUP_KEEP` backups of the same size) |
| `COUNTER_DAYS` | 35 | retention of energy counters in `samples` (unused after aggregation) |
| `LINK_DAYS` | 90 | retention of the connection statistics `link_stats` |
| `LINK_REPORT` | 600 s | interval of the connection statistics |
| `STALL_EXIT` | 300 s | restart when the main loop hangs (0 = off) |
| `BACKUP_HOUR` / `BACKUP_KEEP` | 2 / 3 | time (local) and number of backups |
| `APP_LOG_BYTES` / `APP_LOG_BACKUPS` | 1 MB / 4 | size and number of old files of `rct.log` |
| `APP_LOG_LIMIT` | 10 | entries per message type and hour |
| `SECURITY_LOG_BYTES` / `SECURITY_LOG_BACKUPS` | 1 MB / 4 | same for `security.log` |
| `ALLOW_ALL` | 0 | 1 = accept all inverters without an approval list (for testing only, no login possible) |
| `COOKIE_SECURE` | 0 | 1 = cookie over HTTPS only ([internet access](security.md#access-from-the-internet)) |
| `MAX_CONNECTIONS` / `SERIAL_TIMEOUT` | 20 / 20 s | limits for port 8899 |
| `WEB_MAX_CONNECTIONS` / `WEB_REQUEST_TIMEOUT` | 50 / 10 s | limits for port 8087 |
| `LOGIN_FAIL_DELAY` | 1 s | delay per wrong PIN (brake against guessing) |

## Application log

`data/rct.log` contains everything from `LOG_LEVEL` up: start and restart, inverter connections including statistics, history and archive, aggregation and deletion, backup.

- The Docker log only receives errors. If `rct.log` cannot be written (permissions on `data/`), it receives everything.
- Web requests and the inverter's heartbeat responses are not logged individually. Security events are in [`security.log`](security.md#security-log).
- **Size:** 1 MB per file, 4 old files, at most 5 MB in total.
- **Throttling:** at most 10 entries per message type per hour, the rest as one summary line `… more entries of type "…" summarised`; tracebacks only with the first entry. That way a repeating error does not push out the older history.

Code: `app/rct_logfile.py`.

## Backup

Restoring: [README](../README.md#retention-and-backup). Code: `app/rct_backup.py`.

- Each file is a complete, consistent SQLite database (`VACUUM INTO` while running), about 27 MB with one inverter.
- First `….sqlite.tmp` is written, checked (`PRAGMA quick_check`) and then renamed. A file with its final name is never partial or broken.
- If the day's backup is missing after a restart, it is made up (from 2 minutes after the start).
- **Not included:** the approval list (`data/allowed_serials.txt`, back it up yourself), the logs and the cookie key `data/cookie_secret` (with it, any login could be forged). If it is missing after a restore, the logger creates a new one and everyone logs in again.

## Dashboard (`app/web/`)

No build step and no external libraries; data comes only from the project's own API. The files are read fresh on every request, no restart needed. The UI follows the browser language: German for German browsers, English otherwise (`rct-i18n.js`).

| File | Contents |
|---|---|
| `rct-flow.js` | energy flow |
| `rct-history.js` | balance (daily chart) |
| `rct-energy-compare.js` | statistics and self-sufficiency |
| `rct-app.js` | technical view, login |
| `rct-shared.js` | shared building blocks |
| `rct-i18n.js` | translations (German/English) |

Today's balance updates without extra requests to the inverter: every minute the last ~6 minutes, every 15 minutes the whole day (gaps filled later), plus the live values as a provisional end. `/api/series` also returns one-minute values that are still waiting for the DB commit. It redraws at most every 5 s, only when visible and not during user interaction.

- **Drill-down:** in the statistics, the blue marker under the selected bar leads to the next level, down to the day's balance. Right-click or long press shows all targets.
- **Previous-year comparison** (year, all years): running periods only up to today's date; without complete previous-year values it is omitted.
- **Inverter fault:** red exclamation mark on the "technical" icon, details under technical → fault status.
- **Battery ageing** (technical → battery): appears once the values span 30 days.
- **Battery usage** (technical → battery): shows whether the battery is used well or is too large or too small. One cell per week with the usage in % (mean of the daily values, not the SoC); the selected week also shows the kWh delivered by the battery (counter `battery.used_energy`, [`battery_energy_days`](database.md#battery_energy_days)), one row per quarter, one year selectable. Below, boxes with usage and delivered kWh show the days Mon–Sun of the selected (otherwise the current) week. Daily value = phase from the day's charging peak to the low before the next charging peak, i.e. including the discharge overnight ([`soc_days`](database.md#soc_days)): (peak − low) ÷ 90 %, counted only between 7 % (empty) and 97 % (full), fixed in `rct_store.SOC_EMPTY`/`SOC_FULL`; the day's kWh are those delivered in this phase. The calendar day is no good because the discharge almost always runs past midnight. Green 100 % = fully charged and then fully discharged once every day; if the battery only swings between 60 and 100 % in summer, for example, the cell stays pale (lower capacity unused), and likewise without sun in winter. A verdict on the size therefore needs the whole year. Until charging starts again, the most recent day shows a provisional value (unmarked, updated hourly, included in the weekly mean). A phase counts from 80 % of its 5-minute values (`SOC_PHASE_COVER`); a week has a value from one such day on (including weeks in progress), otherwise it is hatched. Phases with a calibration charge do not count: recognised by a peak above 98 % or a low below 3 % (normally 5–97 %; the calibration charges to ~99 % and discharges to 0 %, `SOC_CALIB_MAX`/`SOC_CALIB_MIN`).
- **Download** (gear → download data): yearly, monthly and daily values since commissioning as CSV (`Years.csv`, `Months.csv`, `Days.csv`; comma separated, decimal point, English headers), without one-minute values. The "Note" column marks running and incomplete periods.

## API

Login required; the serial number always comes from the cookie.

| Request | Contents |
|---|---|
| `/api/me` | master data of the active inverter, `accounts` = all logged in in this browser |
| `/api/latest` | current values |
| `/api/series?keys=pv_power,grid_power,…&from=ISO&to=ISO` | one-minute values, at most 2 days |
| `/api/series/days?from=YYYY-MM-DD&to=YYYY-MM-DD` | days with history (drill-down from statistics to balance) |
| `/api/energy/daily?from=YYYY-MM-DD&to=YYYY-MM-DD` | daily energy |
| `/api/archive` | monthly and yearly values from the inverter archive |
| `/api/battery` | battery ageing: state of health (SoH) and cycles per day |
| `/api/battery/usage` | battery usage per week: usage 0..1, mean low/peak, valid days, calibration days, delivered kWh, plus per day Mon–Sun usage, kWh of the phase and kind (`ok`, `teil` = partial, `kal` = calibration, `offen` = open) |
| `/api/export` | ZIP with `Years.csv`, `Months.csv`, `Days.csv` |
| `POST /api/login`, `POST /api/logout`, `POST /api/pin` | log in (also an additional account), log out (one or all), change PIN |
| `POST /api/switch` | switch to another logged-in inverter |

There is no view across all inverters. For that, analyse a copy of the DB; for connection quality use `python tools/link_report.py <copy of the DB>`.
