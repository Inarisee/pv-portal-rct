# Database: tables and what they are for

SQLite file `data/rct.sqlite`, 15 tables. For each table this document explains why it exists, which code writes and reads it, and what would be missing without it.

## Overview

The measurement data lives in several tables because it differs in resolution, origin and retention:

```text
Inverter ──live values────► latest    (current state only)
         ──live values────► samples   (per minute, 500 days) ──aggregated──► energy (permanent)
         ──5-min memory───► history   (500 days, fills gaps in samples)          ▲
         ──energy archive─► archive   (permanent, since commissioning) ──priority┘
```

| Table | Contents | Retention | Missing without it |
|---|---|---|---|
| [`inverters`](#inverters) | master data per inverter | permanent | name in the dashboard, aggregation |
| [`latest`](#latest) | last value per measurement | overwritten | display right after a restart |
| [`samples`](#samples) | one-minute values | 500 days, energy counters 35 | balance, today's energy |
| [`history`](#history) | 5-minute means from the inverter | 500 days | balance for times without a connection |
| [`archive`](#archive) | daily/monthly/yearly energy from the inverter | permanent | statistics since commissioning |
| [`energy`](#energy) | aggregated energy per day/week/month/year | permanent | own energy values after 500 days |
| [`battery_days`](#battery_days) | state of health (SoH) and cycles per day | permanent | battery ageing (technical) |
| [`soc_days`](#soc_days) | SoC range and phase (peak, low, kWh) per day | permanent | battery usage (technical) after 500 days |
| [`battery_energy_days`](#battery_energy_days) | total charged/discharged counters per day | permanent | delivered kWh per week (battery usage) |
| [`fetch_state`](#fetch_state) | last successful archive read | overwritten | protection against unnecessary requests |
| [`gaps`](#gaps) | gaps caused by unanswered requests | one row per value | refetching missing history and archive values |
| [`sessions`](#sessions) | inverter connections | 500 days | diagnostics: dropped connections |
| [`link_stats`](#link_stats) | connection quality statistics | 90 days | diagnostics: losses, latency |
| [`pins`](#pins) | PINs changed in the dashboard | until reset | own PIN after a restart |
| [`logouts`](#logouts) | logged-out cookies | until expiry | logout after a restart |
| [`settings`](#settings) | fallback storage for the cookie key | normally empty | fallback |

500 days = `DETAIL_DAYS`, 35 = `COUNTER_DAYS`, 90 = `LINK_DAYS`.

The dashboard needs all of them except `sessions`, `link_stats` (diagnostics only) and `settings` (fallback).

All measurement tables start their key with `serial`: one logger can serve several inverters, and each user only sees their own.

## Measurement data

### `inverters`

One row per inverter: serial number, name (`description`), firmware, first and last contact, sender address.

- **Why:** directory of known inverters. The inverter does not send name and firmware continuously; they are read when the connection is set up.
- **Written by:** `rct_inverter.py` when it recognises the serial number; name, firmware and `last_seen` together with the measurements.
- **Read by:** `/api/me` and the login (`rct_web.py`); the aggregation iterates over all inverters through it (`rct_store.compact`).

### `latest`

Exactly one row per inverter and measurement (OID) with the most recent value.

- **Why:** energy flow and technical view only need the current state. Without `latest` it would have to be looked up in `samples`, and most technical values (battery, temperatures, faults) are not stored there at all.
- **Written by:** `rct_inverter.py`, collected every 60 s (`FLUSH_INTERVAL`).
- **Read by:** `/api/latest`. Fresher values from memory override the stored ones, so the table mostly matters after a restart and for rarely sent values.

### `samples`

One-minute values of power, state of charge and energy counters.

- **Why:** basis for the daily balance chart and the daily energy. The daily values in `energy` are derived from the total counters.
- **Written by:** `rct_inverter.py`, at most every 60 s per value (`SAMPLE_INTERVAL`).
- **Read by:** `/api/series` (balance), `/api/energy/daily` for days not aggregated yet such as today, `rct_store.compact`.
- **Layout:** by far the largest table, so (like `history`) `WITHOUT ROWID` with `PRIMARY KEY(serial, key, ts)`. The rows are stored in the order the charts read them; no extra index is needed. There is no `rowid`; code that addresses individual rows must use the primary key.

### `history`

5-minute means that the inverter stores itself: PV A/B, battery, feed-in, grid consumption, state of charge.

- **Why:** if the logger or the network is down, one-minute values are missing. The inverter still has them in its memory, at a coarser resolution. `history` closes these gaps afterwards.
- **Why not in `samples`:** different meaning (mean instead of instantaneous value), different grid, and feed-in and consumption come separately instead of as one grid power. Kept separate, it stays visible what was measured and what was fetched later.
- **Written by:** `rct_inverter.py`, after connection setup and hourly, only from the stored state on.
- **Read by:** `/api/series`, only where there is no one-minute value within 5 minutes; also the logger itself to determine the stored state.

### `archive`

Daily, monthly and yearly energy from the inverter's long-term memory, unchanged in Wh.

- **Why:** reaches back to the commissioning of the system, i.e. long before the logger was first started. The values are exact even for days when the logger was not running.
- **Written by:** `rct_inverter.py`, at most once a day. Older entries are never overwritten; only the most recent one may still grow.
- **Read by:** `/api/archive` and `/api/energy/daily` (statistics), the aggregation, and the logger for the stored state.

### `energy`

Energy in kWh per day, week, month and year. `partial` marks incomplete days, `days` counts the days included.

- **Why:** `samples` is deleted after 500 days, the energy values should stay. These are a few rows per day instead of several thousand.
- **Why next to `archive`:** `archive` is the inverter's raw version. `energy` also contains values the logger does not read from the archive (external generation), weekly sums, and days still missing in the archive. If a completed day is in both, the archive wins.
- **Written by:** `rct_store.compact`, hourly; the previous day from 0:10 a.m., when its last values are safely in the DB.
- **Read by:** `/api/energy/daily` for the daily values. Week, month and year are currently only stored; no view reads them. They can be recalculated from the daily values at any time.

### `battery_days`

Per inverter and day the last value of SoH (0..1) and charge cycles.

- **Why:** battery ageing only shows over years; `latest` only knows the current value.
- **Written by:** `rct_store.record_battery`, hourly from `latest`. The local day of reception applies: if the inverter is offline, the day is missing. `cycles` is empty if the cycles did not arrive that day.
- **Read by:** `/api/battery` (technical).

### `soc_days`

Per inverter and local day of the inverter the lowest and highest SoC (0..1) from `history`, `n` = number of 5-minute values (full = 288). Plus the phase from the day's charging peak: `peak` = charging peak, `peak_ts` = its time (`ts_local`), `end_ts` = end of the phase = `peak_ts` of the next day with charging (empty while the phase is running, without charging on the day or without an end after 14 days; both empty on days without history), `trough` = lowest SoC until the next charging peak, `wh` = energy delivered by the battery during that time (sum of the positive 5-minute battery power), `cover` = share of available 5-minute values (0..1, empty = phase still running; `trough` and `wh` are then provisional, until charging on the current day or up to the latest value).

- **Why:** battery usage (technical) should stay comparable over years; `history` is deleted after 500 days.
- **Written by:** `rct_store.record_soc_days`, hourly in `compact`, completed days; the phase by `rct_store.record_soc_phases` as soon as the next charging peak lies in a completed day. The last `BACKFILL_DAYS` (plus 14 days before for the phase ending there) and open phases are recalculated because the logger may still be fetching history there; a day or phase is only replaced by one with at least as many values. Exception: if `peak_ts` or `end_ts` moved, the new phase always applies so that the phases follow each other without gaps. Days without history get `cover` 0.
- **Charging peak:** highest SoC of the day that is at least 2 percentage points above the low before it (`SOC_PHASE_RISE`), latest time; that way the rest from the previous day at midnight does not count as a peak. A day without such a peak did not charge: `trough` = `peak` (usage 0), its discharge belongs to the phase before. If no charging peak is found after 14 days (`SOC_PHASE_DAYS`), the phase counts as incomplete.
- **Read by:** `/api/battery/usage` (technical), via `rct_store.soc_phases`; weekly values from `rct_store.soc_weeks`.

### `battery_energy_days`

Per inverter and day the last value of the counters `battery.stored_energy` (`stored`) and `battery.used_energy` (`used`) in Wh since commissioning; empty if the counter did not arrive that day.

- **Why:** the energy delivered by the battery per week from the inverter's counter is more accurate than the sum of the 5-minute power and needs only one value per day.
- **Written by:** `rct_store.record_battery_energy`, hourly from `latest`, local day of reception as with `battery_days`. The value is that of the last run before midnight, so up to one hour of discharge counts towards the following day. Days before the first value are calculated once by `rct_store.backfill_battery_energy`, backwards from the 5-minute history of the battery power (value minus the day's energy), up to the first day with incomplete history.
- **Read by:** `/api/battery/usage`: week = last value of the week minus the last value before it (`rct_store.battery_weeks_used`), only if that one is from the 7 days before the Monday. The kWh of the days, in contrast, come from the phase (`soc_days.wh`) because their discharge runs past midnight; their sum therefore differs slightly from the counter at week boundaries.

## Scheduling and diagnostics

### `fetch_state`

Per inverter and task the time of the last successful run. So far there is only the task `archive`.

- **Why:** without this marker every dropped connection and every restart would read the archive again. The inverter is easily overloaded (see [polling.md](polling.md)). The time cannot be read from `archive` itself, because a read without new entries leaves no trace there.
- **Written/read by:** `rct_inverter.py`; `rct_store.archive_complete_days` uses it to tell which archive days are complete.

### `gaps`

Per inverter and logger OID the point from which history or archive is still missing because the inverter did not respond.

- **Why:** otherwise the logger only asks back to the most recent stored value and would never notice a gap behind it.
- **Layout:** `from_raw` = something is missing backwards from here (`NULL` = done), `until_raw` = up to here (`NULL` = everything), `tries` = attempts so far. After 5 attempts (`GAP_TRIES`) the row stays but is no longer requested, even if the daily read finds the same OID without a response again. New attempts for a gap only start after the inverter has delivered values for this OID again.
- **Written/read by:** `rct_inverter.py`, after connection setup and hourly.

### `sessions`

One row per inverter connection: start, end, sender, mode.

- **Why:** shows dropped connections and how long connections last. The number also appears in the log ("session 53") and in `link_stats`.
- **Written by:** `rct_sniffer.py`, only after the serial number is approved. If the end is missing after a hard abort, the next start enters the last reception.
- **Read by:** only `tools/link_report.py`. The dashboard does not need the table.

### `link_stats`

Every 10 minutes (`LINK_REPORT`) and at the end of a connection one statistics row: requests, responses, losses, latency, CRC errors.

- **Why:** basis for tuning the polling intervals. Only a comparison over days shows whether a change overloads the inverter.
- **Written by:** `rct_inverter.py`.
- **Read by:** only `tools/link_report.py <copy of the DB>`. The dashboard does not need the table.

## Login

These three tables are created by `rct_web.py` itself and loaded into memory at startup.

### `pins`

Hash of a PIN changed in the dashboard, plus the hash of the PIN in the approval list at that time.

- **Why:** the approval list is maintained by hand, so a PIN changed in the dashboard has to live elsewhere. Via the second hash the logger recognises a new PIN in the list and then discards the self-chosen one (reset). The PIN itself is never stored.

### `logouts`

Signatures of logged-out cookies until they expire.

- **Why:** a cookie is valid for up to a year and is only checked via its signature. Without this block list a copy of the cookie would still be valid after logging out, at the latest after the next restart.
- An empty table is normal. The logger deletes expired entries itself.

### `settings`

Key/value storage, today only for `cookie_secret`.

- **Why:** fallback. The cookie key lives in the file `data/cookie_secret` so that it does not end up in the backups. Only if that file cannot be written is it stored here; otherwise everyone would be logged out after every restart. The logger also takes over the key from old databases this way.

## Cleanup and size

`rct_store.compact` runs hourly: first aggregate, then delete `samples`, `history`, `link_stats` and finished `sessions` older than `DETAIL_DAYS`. Shorter retention applies to the energy counters in `samples` (`COUNTER_DAYS`: after aggregation nobody reads them any more, and they were the largest part) and `link_stats` (`LINK_DAYS`). One-minute values the logger no longer records are deleted immediately. Deletion happens in batches so the logger does not have to wait for the write lock. Only `archive`, `energy`, `battery_days` and `soc_days` grow permanently, together by a few rows per day.

With one inverter the database file is about 27 MB, almost all of it `samples`. While running, `rct.sqlite-wal` and `rct.sqlite-shm` sit next to it. They belong to the database and must not be deleted while the container is running.

## Old databases

Older databases (`samples` from before 2026-12-19, `history` from before 2026-12-20) are converted by the logger at startup (`_migrate_rowid` in `rct_inverter.py`). Going back to an earlier version is only possible with a backup from before the conversion ([restore](../README.md#retention-and-backup)).
