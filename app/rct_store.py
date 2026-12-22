#!/usr/bin/env python3
"""
Retention and aggregation of the data (per inverter serial number).

  Detailed data  samples (one-minute values), history (5-minute history of the inverter), finished sessions
                 -> kept for DETAIL_DAYS days (default 500), then deleted. Shorter: energy counters in samples
                 COUNTER_DAYS (35; unused after aggregation), link_stats LINK_DAYS (90; diagnostics). One-minute
                 values the logger no longer records are deleted immediately.
  Aggregated     energy: energy per day, week (from Monday), month and year in kWh, permanent.
                 Days are aggregated as soon as they are complete (not only when deleting),
                 so that nothing is missing after the details are deleted.
  Battery        battery_days: state of health (SoH) and cycles, one value per day, permanent (battery ageing).
                 soc_days: lowest and highest SoC per day and phase from the charging peak, from the 5-minute
                 history, permanent (battery usage).
                 battery_energy_days: total charged/discharged counters, one value per day, permanent (battery usage: kWh).

Daily value of a counter = last value of the day minus last value of the previous day. If recording starts on a
day (no previous day), the inverter's daily counter applies (*_day; also if the total counter is missing), otherwise
the range within the day (partial = 1).
Archive precedence: for aggregated days that the inverter's energy archive contains as complete, its value applies
(exact, even if one-minute values were missing); week/month/year are then summed up again.
"""
import csv
import datetime as dt
import io
import logging
import sqlite3
import time
import zipfile

from rct_inverter import BACKFILL_DAYS, COUNTER_DAYS, DETAIL_DAYS, LINK_DAYS, LOCAL_TZ
from rct_oids import DASHBOARD, SAMPLED_KINDS

log = logging.getLogger("rct.store")

# Deletion happens in batches with a short pause, so that the logger (own connection) never has to wait long for the
# write lock: it writes synchronously in the main loop; while it waits, all inverter connections stall
# (otherwise "database is locked" and lost values). One day per measurement is ~1440 rows; large batches only occur
# when clearing old data (e.g. measurements no longer recorded).
DELETE_BATCH = 5000
DELETE_PAUSE = 0.05  # s between the batches

# total counters in `samples` (Wh). The inverter counts feed-in negatively, hence always the magnitude.
COUNTERS = ("pv_a_total", "pv_b_total", "load_total", "grid_feed_total", "grid_load_total", "ext_total")
SUMS = {"pv_total": ("pv_a_total", "pv_b_total")}  # derived series
ENERGY_KEYS = (*COUNTERS, *SUMS)
DAY_SETTLE = dt.timedelta(minutes=10)  # this long after midnight the previous day does not count as complete yet: the
                                       # last values may still be in the logger's memory for up to FLUSH_INTERVAL
DAY_COUNTER_SETTLE = dt.time(0, 10)  # attribute daily counters to the day only from this local time
PERIODS = ("week", "month", "year")

SCHEMA = """
CREATE TABLE IF NOT EXISTS energy(
  serial TEXT, period TEXT, start TEXT, key TEXT, value REAL, days INT, partial INT,
  PRIMARY KEY(serial, period, start, key));
-- battery ageing: last value per local day; soh 0..1 as from the inverter, cycles NULL = not received that day
CREATE TABLE IF NOT EXISTS battery_days(
  serial TEXT, day TEXT, soh REAL, cycles INT, PRIMARY KEY(serial, day));
-- battery usage: lowest/highest SoC (0..1) per local day of the inverter from history; n = number of 5-minute values
-- (full = 288). Phase from the day's charging peak (peak, time peak_ts = ts_local) to the next charging peak (end_ts =
-- its peak_ts): trough = lowest SoC in it, wh = delivered by the battery, cover = share of available 5-minute values
-- (0..1); cover NULL = phase still open (rct_store.record_soc_phases)
CREATE TABLE IF NOT EXISTS soc_days(
  serial TEXT, day TEXT, soc_min REAL, soc_max REAL, n INT, peak REAL, trough REAL, wh REAL, cover REAL, peak_ts TEXT,
  end_ts TEXT, PRIMARY KEY(serial, day));
-- battery counters: last value per local day of battery.stored_energy/used_energy (Wh total charged/discharged), NULL = not received
CREATE TABLE IF NOT EXISTS battery_energy_days(
  serial TEXT, day TEXT, stored REAL, used REAL, PRIMARY KEY(serial, day));
"""


def ensure_schema(con):
    con.executescript(SCHEMA)
    have = {r[1] for r in con.execute("PRAGMA table_info(soc_days)")}
    for col in ("peak", "trough", "wh", "cover"):  # phases of the battery usage, added to existing databases
        if col not in have:
            con.execute(f"ALTER TABLE soc_days ADD COLUMN {col} REAL")
    added = [col for col in ("peak_ts", "end_ts") if col not in have]
    for col in added:  # added later: times filled once from the history still available
        con.execute(f"ALTER TABLE soc_days ADD COLUMN {col} TEXT")
    if added:
        _fill_phase_ts(con)


def _fill_phase_ts(con):
    """Fill in peak_ts and end_ts for days with a phase (peak) from history, end_ts only for a completed phase;
    without history they stay empty."""
    if not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='history'").fetchone():
        return
    days = {}  # inverter -> local day -> [(ts_local, SoC)] ascending
    for serial, ts, value in con.execute(
            "SELECT serial, ts_local, value FROM history WHERE key='soc' AND value IS NOT NULL "
            "AND serial IN (SELECT serial FROM soc_days WHERE peak IS NOT NULL) ORDER BY serial, ts_local"):
        days.setdefault(serial, {}).setdefault(ts[:10], []).append((ts, value))
    rows = []
    for serial, by_day in days.items():
        peaks = {day: _charge_peak(values) for day, values in by_day.items()}
        for day, (t0, _, _) in peaks.items():
            end = _phase_end(day, peaks)
            rows.append((t0, end and peaks[end][0], serial, day))
    con.executemany("UPDATE soc_days SET peak_ts=?, end_ts=CASE WHEN cover > 0 THEN ? END "
                    "WHERE serial=? AND day=? AND peak IS NOT NULL", rows)


def _utc(day):
    """Local midnight of day as UTC ISO text (for comparison with the ts columns)."""
    return dt.datetime.combine(day, dt.time(), LOCAL_TZ).astimezone(dt.timezone.utc).isoformat(timespec="seconds")


def period_start(period, day):
    if period == "week":
        return day - dt.timedelta(days=day.weekday())
    if period == "month":
        return day.replace(day=1)
    if period == "year":
        return day.replace(month=1, day=1)
    return day


def _utc_at(day, at):
    """Local time `at` on day `day` as UTC ISO text (for comparison with the ts columns)."""
    return dt.datetime.combine(day, at, LOCAL_TZ).astimezone(dt.timezone.utc).isoformat(timespec="seconds")


# first or last value (ts or value) of a key in the time window: pure lookup in the primary key of samples
_EDGE_SQL = ("SELECT {col} FROM samples WHERE serial=? AND key=? AND ts >= ? AND ts < ? AND value IS NOT NULL "
             "ORDER BY ts {order} LIMIT 1")


def _edge(con, serial, key, lo, hi, col, order):
    row = con.execute(_EDGE_SQL.format(col=col, order=order), (serial, key, lo, hi)).fetchone()
    return row[0] if row else None


def daily_from_samples(con, serial, first, last):
    """Energy per local day from the one-minute values: {key: {day: (kWh, partial)}} for first..last.

    Per counter and day only the first and last value, via index lookup (instead of reading all one-minute values)."""
    day_keys = {k: k[:-len("_total")] + "_day" for k in COUNTERS}
    keys = (*COUNTERS, *day_keys.values())
    lo_all, hi_all = _utc(first - dt.timedelta(days=1)), _utc(last + dt.timedelta(days=1))
    span = {}  # (key, day) -> [first, last] value in Wh
    for key in keys:
        oldest = _edge(con, serial, key, lo_all, hi_all, "ts", "ASC")
        if oldest is None:
            continue
        newest = _edge(con, serial, key, lo_all, hi_all, "ts", "DESC")
        day = dt.datetime.fromisoformat(oldest).astimezone(LOCAL_TZ).date()
        end = dt.datetime.fromisoformat(newest).astimezone(LOCAL_TZ).date()
        # daily counters shortly after midnight may still show the previous day (reset by the inverter clock)
        start_at = DAY_COUNTER_SETTLE if key.endswith("_day") else dt.time()
        while day <= end:
            lo, hi = max(lo_all, _utc_at(day, start_at)), min(hi_all, _utc(day + dt.timedelta(days=1)))
            a = _edge(con, serial, key, lo, hi, "value", "ASC")
            if a is not None:
                span[(key, day)] = [abs(a), abs(_edge(con, serial, key, lo, hi, "value", "DESC"))]
            day += dt.timedelta(days=1)
    out = {}
    for key in COUNTERS:
        days, d = {}, first
        while d <= last:
            cur = span.get((key, d))
            if cur:
                prev = span.get((key, d - dt.timedelta(days=1)))
                change, partial = cur[1] - (prev[1] if prev else cur[0]), prev is None
                day_counter = span.get((day_keys[key], d))
                if partial and day_counter and day_counter[1] >= change:
                    change, partial = day_counter[1], False
                days[d] = (max(0.0, change) / 1000, partial)
            elif (day_keys[key], d) in span:  # total counter missing (e.g. broken, rct_oids.PLAUSIBLE_MAX)
                days[d] = (span[(day_keys[key], d)][1] / 1000, False)
            d += dt.timedelta(days=1)
        out[key] = days
    for name, parts in SUMS.items():
        common = set.intersection(*(set(out[p]) for p in parts))
        out[name] = {d: (sum(out[p][d][0] for p in parts), any(out[p][d][1] for p in parts)) for d in common}
    return out


def _merge_days(target, part):
    for key, days in part.items():
        target.setdefault(key, {}).update(days)


def energy_days(con, serial, first, last):
    """Daily values for the API: aggregated days from `energy`, missing ones (e.g. today) from `samples`.

    Result: {key: [{"start": "YYYY-MM-DDT00:00:00", "change": kWh, "partial": bool}]}, plus the same days from
    the inverter archive under 'wr:<key>' (the comparison card gives the archive precedence where they overlap).
    """
    stored = {}
    rows = con.execute(
        "SELECT start, key, value, partial FROM energy WHERE serial=? AND period='day' AND start BETWEEN ? AND ?",
        (serial, first.isoformat(), last.isoformat())).fetchall()
    for start, key, value, partial in rows:
        stored.setdefault(key, {})[dt.date.fromisoformat(start)] = (value, bool(partial))
    stored_days = set().union(*(set(v) for v in stored.values())) if stored else set()
    missing = [first + dt.timedelta(days=i) for i in range((last - first).days + 1)
               if first + dt.timedelta(days=i) not in stored_days]
    # calculate per contiguous gap, not over everything in between (up to DETAIL_DAYS aggregated days)
    live, run = {}, []
    for d in missing:
        if run and d - run[-1] > dt.timedelta(days=1):
            _merge_days(live, daily_from_samples(con, serial, run[0], run[-1]))
            run = []
        run.append(d)
    if run:
        _merge_days(live, daily_from_samples(con, serial, run[0], run[-1]))
    result = archive_days(con, serial, first, last)  # daily values from the inverter archive ('wr:...')
    for key in ENERGY_KEYS:
        merged = {**{d: v for d, v in live.get(key, {}).items() if d in missing}, **stored.get(key, {})}
        # start as local midnight without time zone: the browser reads it as local time
        result[key] = [{"start": f"{d.isoformat()}T00:00:00", "change": round(v[0], 4), "partial": v[1]}
                       for d, v in sorted(merged.items())]
    return result


# --------------------------------------------------------------------------
# Energy archive of the inverter (table archive, raw from the inverter; see Driver._archive)
# --------------------------------------------------------------------------
# An entry carries the end of its period as inverter local time (day: YYYY-MM-DD 23:59:59), value = Wh of the
# period (verified: yearly sums of the days = yearly counter). ts_raw − 1 s always falls into the period.
# Entries before the first day with energy are placeholders of the inverter (e.g. 2000-01-01) and are ignored.
# Older archive rows for inverter AC/external (read until 2026-12-13) stay in the DB but are not evaluated.
ARCHIVE_TO_ENERGY = {"pv_a": "pv_a_total", "pv_b": "pv_b_total", "load": "load_total",
                     "grid_feed": "grid_feed_total", "grid_load": "grid_load_total"}
PERIOD_LABEL = {"day": "%Y-%m-%d", "month": "%Y-%m", "year": "%Y"}


# archive_values per (DB file, serial number): (state of the table, result). The archive changes at most once a
# day; preparing it costs ~0.1 s per request. Only read the result, do not modify it.
_ARCHIVE_CACHE = {}


def archive_values(con, serial):
    """{period: {label: {archive key: Wh (magnitude)}}} without placeholders before the first real day.
    Cached as long as the inverter's archive rows do not change (count, latest rowid, sum)."""
    db = next((r[2] for r in con.execute("PRAGMA database_list") if r[1] == "main"), "")
    state = con.execute("SELECT count(*), max(rowid), total(value), total(ts_raw) FROM archive WHERE serial=?",
                        (serial,)).fetchone()
    hit = _ARCHIVE_CACHE.get((db, serial))
    if hit and hit[0] == state:
        return hit[1]
    out = _archive_values(con, serial)
    _ARCHIVE_CACHE[(db, serial)] = (state, out)
    return out


def _archive_values(con, serial):
    rows = con.execute("SELECT period, key, ts_raw, value FROM archive WHERE serial=?", (serial,)).fetchall()
    # start = first day with real PV or consumption energy (placeholders sometimes contain tiny values)
    first = min((t for p, k, t, v in rows if p == "day" and k in ("pv_a", "pv_b", "load") and v and abs(v) >= 1),
                default=None)
    out = {}
    for period, key, ts_raw, value in rows:
        if first is None or value is None or period not in PERIOD_LABEL or (period == "day" and ts_raw < first):
            continue
        label = dt.datetime.fromtimestamp(ts_raw - 1, dt.timezone.utc).strftime(PERIOD_LABEL[period])
        if period != "day" and label < dt.datetime.fromtimestamp(first, dt.timezone.utc).strftime(PERIOD_LABEL[period]):
            continue
        out.setdefault(period, {}).setdefault(label, {})[key] = abs(value)
    # month/year = maximum of own entry and sum of the smaller periods. Reason: in the year of commissioning the
    # monthly/yearly memories only started later (count too little, never too much); also the inverter does not
    # answer logger.year_ea/eb_log_ts (firmware 2.3.5689) -> PV years only from months.
    for small, big, width in (("day", "month", 7), ("month", "year", 4)):
        sums = {}
        for label, v in out.get(small, {}).items():
            for key, wh in v.items():
                sums.setdefault(label[:width], {}).setdefault(key, 0.0)
                sums[label[:width]][key] += wh
        for label, v in sums.items():
            target = out.setdefault(big, {}).setdefault(label, {})
            for key, wh in v.items():
                target[key] = max(target.get(key, 0.0), wh)
    return out


def _summary(v):
    """Archive values (Wh) of a period -> dashboard series (kWh); None if something is missing."""
    need = ("pv_a", "pv_b", "load", "grid_feed", "grid_load")
    if not all(k in v for k in need):
        return None
    kwh = {k: v[k] / 1000 for k in need}
    return {"pv": round(kwh["pv_a"] + kwh["pv_b"], 3), "consumption": round(kwh["load"], 3),
            "export": round(kwh["grid_feed"], 3), "import": round(kwh["grid_load"], 3),
            "self_consumption": round(max(0.0, kwh["load"] - kwh["grid_load"]), 3)}


def archive_overview(con, serial):
    """Monthly/yearly values and string split in the format of the comparison card (formerly a portal file)."""
    arch = archive_values(con, serial)
    out = {"years": {}, "months": {}, "string_years": {}, "string_months": {}, "string_days": {}}
    for period, name in (("year", "years"), ("month", "months")):
        for label, v in sorted(arch.get(period, {}).items()):
            s = _summary(v)
            if s:
                out[name][label] = s
            if "pv_a" in v and "pv_b" in v:
                out["string_" + name][label] = {"a": round(v["pv_a"] / 1000, 3), "b": round(v["pv_b"] / 1000, 3)}
    for label, v in sorted(arch.get("day", {}).items()):
        if "pv_a" in v and "pv_b" in v:
            out["string_days"][label] = {"a": round(v["pv_a"] / 1000, 3), "b": round(v["pv_b"] / 1000, 3)}
    return {"portal_years": out["years"], "portal_months": out["months"], "portal_string_years": out["string_years"],
            "portal_string_months": out["string_months"], "portal_string_days": out["string_days"]}


def archive_days(con, serial, first, last):
    """Daily values from the inverter archive as {'wr:<total counter>': [{start, change, partial}]} (kWh)."""
    days = archive_values(con, serial).get("day", {})
    lo, hi = first.isoformat(), last.isoformat()
    out = {f"wr:{k}": [] for k in (*ENERGY_KEYS, "self_consumption")}
    for label in sorted(d for d in days if lo <= d <= hi):
        v, start = days[label], f"{label}T00:00:00"
        for akey, ekey in ARCHIVE_TO_ENERGY.items():
            if akey in v:
                out[f"wr:{ekey}"].append({"start": start, "change": round(v[akey] / 1000, 4), "partial": False})
        if "pv_a" in v and "pv_b" in v:
            out["wr:pv_total"].append({"start": start, "change": round((v["pv_a"] + v["pv_b"]) / 1000, 4), "partial": False})
        if "load" in v and "grid_load" in v:
            out["wr:self_consumption"].append(
                {"start": start, "change": round(max(0.0, v["load"] - v["grid_load"]) / 1000, 4), "partial": False})
    return out


def archive_complete_days(con, serial):
    """{day: {energy key: kWh}} from the inverter archive, only complete days: before the day of the last archive
    read (fetch_state) or, if unknown, older than the most recent entry per value (that one may still have grown
    while reading). Observed 2026-12-12: the archive does not contain the current day."""
    days = archive_values(con, serial).get("day", {})
    fetched = ""
    row = con.execute("SELECT last_ok FROM fetch_state WHERE serial=? AND task='archive'", (serial,)).fetchone()
    if row and row[0]:
        fetched = dt.datetime.fromisoformat(row[0]).astimezone(LOCAL_TZ).date().isoformat()
    newest = {}
    for label, v in days.items():
        for akey in v:
            newest[akey] = max(newest.get(akey, ""), label)
    out = {}
    for label, v in days.items():
        done = {akey: wh for akey, wh in v.items() if label < newest[akey] or label < fetched}
        vals = {ARCHIVE_TO_ENERGY[k]: wh / 1000 for k, wh in done.items() if k in ARCHIVE_TO_ENERGY}
        if "pv_a" in done and "pv_b" in done:
            vals["pv_total"] = (done["pv_a"] + done["pv_b"]) / 1000
        if vals:
            out[dt.date.fromisoformat(label)] = vals
    return out


def _archive_precedence(con, serial, last, touched):
    """Replace aggregated days (up to `last`) with complete archive values where they differ or are partial.
    Adds changed periods to `touched`; returns the number of changed values."""
    arch = archive_complete_days(con, serial)
    if not arch:
        return 0
    stored = {}
    for start, key, value, partial in con.execute(
            "SELECT start, key, value, partial FROM energy WHERE serial=? AND period='day'", (serial,)):
        stored.setdefault(start, {})[key] = (value, partial)
    n = 0
    for start, vals in stored.items():
        d = dt.date.fromisoformat(start)
        if d > last or d not in arch:
            continue
        for key, kwh in arch[d].items():
            old = vals.get(key)
            if old and not old[1] and abs(old[0] - kwh) < 0.0005:
                continue
            con.execute("INSERT OR REPLACE INTO energy VALUES(?,?,?,?,?,1,0)", (serial, "day", start, key, kwh))
            for p in PERIODS:
                touched[p].add(period_start(p, d))
            n += 1
    return n


# --------------------------------------------------------------------------
# Download (gear -> download data): ZIP with yearly, monthly and daily CSV files
# --------------------------------------------------------------------------
EXPORT_KEYS = ("pv_a_total", "pv_b_total", "load_total", "grid_feed_total", "grid_load_total")
EXPORT_HEADER = ("PV total (kWh)", "PV A (kWh)", "PV B (kWh)", "Consumption (kWh)", "Feed-in (kWh)", "Grid import (kWh)",
                 "Self-supply (kWh)", "Autarky (%)", "Self-consumption rate (%)", "Note")


def export_values(con, serial, today):
    """Energy from the first known day: {"day"|"month"|"year": {label: ({energy key: kWh}, note)}}.

    Days: complete archive days of the inverter, otherwise own values (energy/samples, e.g. today). Months and years:
    the larger of archive and sum of the smaller periods (like archive_values), so the current day counts too."""
    out = {"day": {}, "month": {}, "year": {}}
    arch, complete = archive_values(con, serial), archive_complete_days(con, serial)
    starts = [dt.date.fromisoformat(d) for d in arch.get("day", {})]
    row = con.execute("SELECT MIN(start) FROM energy WHERE serial=? AND period='day'", (serial,)).fetchone()
    if row[0]:
        starts.append(dt.date.fromisoformat(row[0]))
    if ts := _first_sample(con, serial):
        starts.append(dt.datetime.fromisoformat(ts).astimezone(LOCAL_TZ).date())
    first = min(starts, default=None)
    if first is None or first > today:
        return out
    own = {}
    for key, days in energy_days(con, serial, first, today).items():
        for d in days if key in EXPORT_KEYS else ():
            own.setdefault(d["start"][:10], {})[key] = (d["change"], d["partial"])
    bad = {"month": {}, "year": {}}  # days with missing or incomplete values (without today)
    for i in range((today - first).days + 1):
        day = first + dt.timedelta(days=i)
        label, values, partial = day.isoformat(), {}, False
        raw = {ARCHIVE_TO_ENERGY[k]: wh / 1000 for k, wh in arch.get("day", {}).get(label, {}).items()
               if k in ARCHIVE_TO_ENERGY}
        for key in EXPORT_KEYS:
            if key in complete.get(day, {}):
                values[key] = complete[day][key]
            elif key in own.get(label, {}):
                values[key], part = own[label][key]
                partial |= part
            elif key in raw:  # most recent archive day, may still have grown while reading
                values[key], partial = raw[key], True
        partial |= len(values) < len(EXPORT_KEYS)
        note = "current day" if day == today else "" if not partial else "incomplete" if values else "no data"
        out["day"][label] = (values, note)
        if partial and day != today:
            for period, width in (("month", 7), ("year", 4)):
                bad[period][label[:width]] = bad[period].get(label[:width], 0) + 1
    for small, big, width, running in (("day", "month", 7, "current month"), ("month", "year", 4, "current year")):
        sums = {}
        for label, (values, _) in out[small].items():
            total = sums.setdefault(label[:width], {})
            for key, kwh in values.items():
                total[key] = total.get(key, 0.0) + kwh
        for label, total in sums.items():
            for akey, key in ARCHIVE_TO_ENERGY.items():
                wh = arch.get(big, {}).get(label, {}).get(akey)
                if wh is not None:
                    total[key] = max(total.get(key, 0.0), wh / 1000)
            n = bad[big].get(label, 0)
            notes = [running] if today.isoformat().startswith(label) else []
            if n:
                notes.append(f"{n} {'day' if n == 1 else 'days'} incomplete or without data")
            out[big][label] = (total, ", ".join(notes))
    return out


def _export_row(label, values, note):
    pv_a, pv_b, load, feed, grid = (values.get(k) for k in EXPORT_KEYS)
    pv = pv_a + pv_b if pv_a is not None and pv_b is not None else None
    self_kwh = max(0.0, load - grid) if load is not None and grid is not None else None

    def ratio(part, total):  # like RctAutarky.ratios in the dashboard: implausible shares stay empty
        return part / total * 100 if part is not None and total and 0 <= part <= total else None
    own = pv - feed if pv is not None and feed is not None else None
    number = lambda v, digits: "" if v is None else f"{v:.{digits}f}"  # noqa: E731
    return [label, *(number(v, 3) for v in (pv, pv_a, pv_b, load, feed, grid, self_kwh)),
            number(ratio(self_kwh, load), 1), number(ratio(own, pv), 1), note]


def export_zip(con, serial, today=None):
    """ZIP (bytes) with one CSV each for years, months and days: UTF-8 with BOM, comma separated, decimal point."""
    tables = export_values(con, serial, today or dt.datetime.now(LOCAL_TZ).date())
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for period, name, column in (("year", "Years", "Year"), ("month", "Months", "Month"), ("day", "Days", "Day")):
            text = io.StringIO()
            writer = csv.writer(text, lineterminator="\r\n")
            writer.writerow((column, *EXPORT_HEADER))
            writer.writerows(_export_row(label, *v) for label, v in sorted(tables[period].items()))
            z.writestr(f"{name}.csv", text.getvalue().encode("utf-8-sig"))
    return out.getvalue()


# key columns before the time column (primary key or index). With them each inverter and measurement is looked up
# directly: scanning the whole table would block the logger hourly with more than a year of detailed data.
_PREFIX = {"samples": ("serial", "key"), "history": ("serial", "key"), "link_stats": ("serial",)}


def _prefixes(con, table, fixed=()):
    """Existing combinations of the key columns (e.g. serial number + measurement), one index lookup each.

    Column by column instead of (serial, key) > (?, ?): with that SQLite would read all rows of the previous
    combination."""
    cols = _PREFIX[table]
    if len(fixed) == len(cols):
        return [fixed]
    col, found, after = cols[len(fixed)], [], ""  # "" sorts before every key
    where = "".join(f"{c}=? AND " for c in cols[:len(fixed)])
    while True:
        row = con.execute(f"SELECT {col} FROM {table} WHERE {where}{col} > ? ORDER BY {col} LIMIT 1",
                          (*fixed, after)).fetchone()
        if row is None:
            return found
        after = row[0]
        found += _prefixes(con, table, (*fixed, after))


_SAMPLED = {key: kind for key, _, kind in DASHBOARD.values() if kind in SAMPLED_KINDS}
_ALL = "9999"  # sorts after every timestamp: delete everything


def _delete_older(con, table, col, cutoff):
    """Delete rows with col < cutoff in batches; returns the count. cutoff: timestamp or function of the key columns
    (see _PREFIX), e.g. (serial, key) -> timestamp. If nothing is due, it only reads (no write lock)."""
    total = 0
    for prefix in _prefixes(con, table) if table in _PREFIX else [()]:
        where = "".join(f"{c}=? AND " for c in _PREFIX.get(table, ())) + f"{col}"
        cut = cutoff(*prefix) if callable(cutoff) else cutoff
        while True:
            # end of the batch: at most DELETE_BATCH rows (more only with identical timestamps)
            row = con.execute(f"SELECT COUNT(*), MAX({col}) FROM (SELECT {col} FROM {table} WHERE {where} < ? "
                              f"ORDER BY {col} LIMIT {DELETE_BATCH})", (*prefix, cut)).fetchone()
            if not row[0]:
                break
            total += con.execute(f"DELETE FROM {table} WHERE {where} <= ?", (*prefix, row[1])).rowcount
            time.sleep(DELETE_PAUSE)
    return total


def _first_sample(con, serial):
    """Oldest timestamp of an inverter's one-minute values (one lookup per measurement instead of all rows)."""
    firsts = [con.execute("SELECT MIN(ts) FROM samples WHERE serial=? AND key=?", p).fetchone()[0]
              for p in _prefixes(con, "samples", (serial,))]
    return min(firsts, default=None)


def record_battery(con, serial):
    """Record SoH and cycles from `latest` as the day's value; the last run of the day remains.

    The local day of reception counts, not that of the run: if the inverter is offline, a gap appears instead of a
    carried-forward value. A SoH outside 0..1 (0 = no battery or no value yet) is discarded."""
    rows = {key: (dt.datetime.fromisoformat(ts).astimezone(LOCAL_TZ).date(), value) for key, ts, value in con.execute(
        "SELECT key, ts, value FROM latest WHERE serial=? AND key IN ('battery_soh', 'battery_cycles') "
        "AND ts IS NOT NULL AND value IS NOT NULL", (serial,))}
    day, soh = rows.get("battery_soh", (None, 0))
    if not 0 < soh <= 1:
        return
    cycles_day, cycles = rows.get("battery_cycles", (None, None))
    con.execute("INSERT INTO battery_days VALUES(?,?,?,?) ON CONFLICT(serial, day) DO UPDATE SET "
                "soh=excluded.soh, cycles=COALESCE(excluded.cycles, cycles)",
                (serial, day.isoformat(), soh, int(cycles) if cycles_day == day and cycles >= 0 else None))


def record_battery_energy(con, serial):
    """Total charged/discharged counter values from `latest` as the day's value, like record_battery (local day of
    reception, the last run of the day remains). Weekly values from it in soc_weeks."""
    for key, col in (("battery_stored", "stored"), ("battery_used", "used")):
        row = con.execute("SELECT ts, value FROM latest WHERE serial=? AND key=? AND ts IS NOT NULL AND value > 0",
                          (serial, key)).fetchone()
        if row:
            day = dt.datetime.fromisoformat(row[0]).astimezone(LOCAL_TZ).date().isoformat()
            con.execute(f"INSERT INTO battery_energy_days(serial, day, {col}) VALUES(?,?,?) "
                        f"ON CONFLICT(serial, day) DO UPDATE SET {col}=excluded.{col}", (serial, day, row[1]))
    backfill_battery_energy(con, serial)


def backfill_battery_energy(con, serial):
    """Calculate values before the first counter value backwards from the 5-minute history (history 'battery', W,
    + = discharging): value of the previous day = value minus the day's energy. Only once the first day is complete;
    stops at the first day with fewer than SOC_DAY_MIN values (otherwise the error would run into all earlier days).
    Afterwards nothing happens any more, because the day before the earliest value has no complete history."""
    row = con.execute("SELECT day, stored, used FROM battery_energy_days WHERE serial=? ORDER BY day LIMIT 1",
                      (serial,)).fetchone()
    if not row or row[1] is None or row[2] is None:
        return
    day, stored, used = dt.date.fromisoformat(row[0]), row[1], row[2]
    if day >= dt.datetime.now(LOCAL_TZ).date():
        return
    while True:
        lo, hi = day.isoformat(), (day + dt.timedelta(days=1)).isoformat()
        # ts_utc limits the range in the index (ts_local = inverter wall-clock time, at most ±14 h off)
        n, out, into = con.execute(
            "SELECT COUNT(*), TOTAL(MAX(value, 0)), TOTAL(MAX(-value, 0)) FROM history WHERE serial=? AND key='battery' "
            "AND ts_utc >= ? AND ts_utc < ? AND ts_local >= ? AND ts_local < ? AND value IS NOT NULL",
            (serial, (day - dt.timedelta(days=1)).isoformat(), (day + dt.timedelta(days=2)).isoformat(), lo, hi)).fetchone()
        if n < SOC_DAY_MIN:
            return
        used, stored, day = used - out * 5 / 60, stored - into * 5 / 60, day - dt.timedelta(days=1)
        con.execute("INSERT OR IGNORE INTO battery_energy_days VALUES(?,?,?,?)", (serial, day.isoformat(), stored, used))


def battery_weeks_used(con, serial):
    """kWh delivered by the battery per week: {Monday: kWh} = last counter value of the week minus the last one before
    (the current week up to now). The value before must be from the 7 days before the Monday, otherwise the energy of
    a longer gap would fall into this week; a decreasing counter (replacement) gives no value."""
    last = {}  # Monday -> (day, value) of the last value of the week
    for day, used in con.execute(
            "SELECT day, used FROM battery_energy_days WHERE serial=? AND used IS NOT NULL ORDER BY day", (serial,)):
        d = dt.date.fromisoformat(day)
        last[d - dt.timedelta(days=d.weekday())] = (d, used)
    out, prev = {}, None
    for monday, (d, used) in sorted(last.items()):
        if prev and prev[0] >= monday - dt.timedelta(days=7) and used >= prev[1]:
            out[monday.isoformat()] = round((used - prev[1]) / 1000, 2)
        prev = (d, used)
    return out


def battery_days(con, serial):
    """[["YYYY-MM-DD", SoH 0..1, cycles or None], ...] ascending, for the technical view."""
    return [list(r) for r in con.execute(
        "SELECT day, round(soh, 4), cycles FROM battery_days WHERE serial=? ORDER BY day", (serial,))]


# Battery usage (technical): share of the usable range the battery went through per phase. A phase runs from the
# charging peak of a day (_charge_peak) to the next charging peak and counts for the day of the peak, so that the
# discharge overnight belongs to that day's charge (by design). Used = peak minus low within it. Empty and full are
# fixed (by design): below or above does not count.
SOC_EMPTY, SOC_FULL = 0.07, 0.97
SOC_DAY_MIN = 230   # 5-minute values from which a day is complete (80 % of 288), for backfill_battery_energy
SOC_PHASE_COVER = 0.8  # share of available 5-minute values from which a phase counts: gaps would otherwise look like standstill
SOC_PHASE_RISE = 0.02  # the SoC must rise this far up to the daily peak for the day to count as charged
SOC_PHASE_DAYS = 14  # longest phase (days without charging in winter); after that it counts as incomplete
# Calibration charge (every ~30 days, over 1–2 days): charges beyond "full" (measured 99 %) and discharges below the
# normal discharge limit (5 %, measured down to 0 %). Such phases do not count, otherwise they would look like a full cycle.
SOC_CALIB_MAX, SOC_CALIB_MIN = 0.98, 0.03


def record_soc_days(con, serial, last_day):
    """Record the SoC range per day from the 5-minute history (complete days up to last_day), then the phases
    (record_soc_phases). The last BACKFILL_DAYS are recalculated because the logger may still be fetching history
    there; a day is only replaced by more values."""
    row = con.execute("SELECT MAX(day) FROM soc_days WHERE serial=?", (serial,)).fetchone()
    start = dt.date.fromisoformat(row[0]) - dt.timedelta(days=BACKFILL_DAYS) if row[0] else dt.date(2000, 1, 1)
    end = (last_day + dt.timedelta(days=1)).isoformat()
    # ts_utc limits the range in the index (ts_local = inverter wall-clock time, at most ±14 h off)
    con.execute(
        "INSERT INTO soc_days(serial, day, soc_min, soc_max, n) "
        "SELECT serial, substr(ts_local, 1, 10) AS d, MIN(value), MAX(value), COUNT(*) FROM history "
        "WHERE serial=? AND key='soc' AND ts_utc >= ? AND ts_utc < ? AND ts_local >= ? AND ts_local < ? "
        "AND value IS NOT NULL GROUP BY d "
        "ON CONFLICT(serial, day) DO UPDATE SET soc_min=excluded.soc_min, soc_max=excluded.soc_max, n=excluded.n "
        "WHERE excluded.n >= soc_days.n",
        (serial, (start - dt.timedelta(days=1)).isoformat(), (last_day + dt.timedelta(days=2)).isoformat(),
         start.isoformat(), end))
    record_soc_phases(con, serial, last_day)


def record_soc_phases(con, serial, last_day):
    """Phase per day in soc_days (trough, wh, cover) as soon as it is complete up to last_day. A day on which the
    battery did not charge (peak barely above the low before it, usually the peak at midnight) starts no phase: it
    gets usage 0 (trough = peak, wh empty), and its discharge belongs to the phase before, which only ends on the next
    day with charging. Recalculated are the last BACKFILL_DAYS (plus SOC_PHASE_DAYS before, so that the phase ending
    there is recalculated too) and phases still open. A phase is only replaced by one with at least as many values,
    unless its start (peak_ts) or end (end_ts) has moved: then the new calculation always applies, so that the phases
    follow each other without gaps (end_ts = peak_ts of the next day with charging). Without an end after
    SOC_PHASE_DAYS days or without history, cover 0 applies.
    Open phases get provisional values (cover stays NULL): low and kWh up to charging on the current day (its charging
    peak so far), otherwise up to the latest value. The current day never closes a phase; it is incomplete."""
    top, todo = con.execute("SELECT MAX(day), MIN(CASE WHEN cover IS NULL AND day <= ? THEN day END) FROM soc_days "
                            "WHERE serial=?", (last_day.isoformat(), serial)).fetchone()
    if not top:
        return
    start = dt.date.fromisoformat(top) - dt.timedelta(days=BACKFILL_DAYS + SOC_PHASE_DAYS)
    if todo:
        start = min(start, dt.date.fromisoformat(todo))
    series = {"soc": {}, "battery": {}}  # key -> local day -> [(ts_local, value)] ascending
    for key, ts, value in con.execute(
            "SELECT key, ts_local, value FROM history WHERE serial=? AND key IN ('soc', 'battery') "
            "AND ts_utc >= ? AND ts_utc < ? AND ts_local >= ? AND ts_local < ? AND value IS NOT NULL ORDER BY ts_local",
            (serial, (start - dt.timedelta(days=1)).isoformat(), (last_day + dt.timedelta(days=3)).isoformat(),
             start.isoformat(), (last_day + dt.timedelta(days=2)).isoformat())):
        series[key].setdefault(ts[:10], []).append((ts, value))
    soc, bat = series["soc"], series["battery"]
    running = soc.pop((last_day + dt.timedelta(days=1)).isoformat(), [])  # current day: only for provisional values
    peaks = {day: _charge_peak(values) for day, values in soc.items()}  # day -> (time, peak, charged?)
    for day, (t0, peak, charged) in sorted(peaks.items()):
        d = dt.date.fromisoformat(day)
        if not charged:
            row = (peak, peak, None, round(min(1.0, len(soc[day]) / 288), 3), t0, None)
        else:
            span = [(d + dt.timedelta(days=i)).isoformat() for i in range(SOC_PHASE_DAYS + 1)]
            end = _phase_end(day, peaks)
            if end is None:
                if (last_day - d).days < SOC_PHASE_DAYS:  # open: no day with charging after it yet, provisional values
                    now = running[-1][0] if running else max(ts for e in span for ts, _ in soc.get(e, ()))
                    if running and _charge_peak(running)[2]:
                        now = _charge_peak(running)[0]
                    inside = [v for ts, v in [x for e in span for x in soc.get(e, ())] + running if t0 < ts <= now]
                    out = [v for e in span for ts, v in bat.get(e, ()) if t0 < ts <= now]  # span contains the current day
                    con.execute("UPDATE soc_days SET peak=?, peak_ts=?, end_ts=NULL, trough=?, wh=? WHERE serial=? "
                                "AND day=? AND cover IS NULL", (peak, t0, min([peak, *inside]), round(sum(
                                    max(v, 0) for v in out) * 5 / 60, 1) if out else None, serial, day))
                    continue
                row = (peak, None, None, 0.0, t0, None)
            else:
                t1 = peaks[end][0]
                between = span[:span.index(end) + 1]
                inside = [v for e in between for ts, v in soc.get(e, ()) if t0 < ts <= t1]
                out = [v for e in between for ts, v in bat.get(e, ()) if t0 < ts <= t1]
                steps = (dt.datetime.fromisoformat(t1) - dt.datetime.fromisoformat(t0)) / dt.timedelta(minutes=5)
                row = (peak, min([peak, *inside]), round(sum(max(v, 0) for v in out) * 5 / 60, 1) if out else None,
                       round(min(1.0, len(inside) / steps), 3), t0, t1)
        con.execute("UPDATE soc_days SET peak=?, trough=?, wh=?, cover=?, peak_ts=?, end_ts=? WHERE serial=? AND day=? "
                    "AND (cover IS NULL OR ? >= cover OR peak_ts IS NOT ? OR end_ts IS NOT ?)",
                    (*row, serial, day, row[3], row[4], row[5]))
    # days without history (already deleted) get no phase any more, otherwise every run would start at them again
    con.execute(f"UPDATE soc_days SET cover=0 WHERE serial=? AND cover IS NULL AND day <= ? "
                f"AND day NOT IN ({','.join('?' * len(peaks))})", (serial, last_day.isoformat(), *peaks))


def _phase_end(day, peaks):
    """Local day on which the phase from day ends: next day with charging within SOC_PHASE_DAYS, otherwise None (also
    if day itself did not charge). peaks: day -> (time, peak, charged?) like _charge_peak."""
    if not peaks[day][2]:
        return None
    d = dt.date.fromisoformat(day)
    return next((e for e in ((d + dt.timedelta(days=i)).isoformat() for i in range(1, SOC_PHASE_DAYS + 1))
                 if e in peaks and peaks[e][2]), None)


def _charge_peak(values):
    """Charging peak of a day: (time, peak, charged?). Peak = highest value at least SOC_PHASE_RISE above the low before
    it, so that the rest from the previous day at midnight does not count as a peak; latest time, because the phase
    only starts with discharging. Without charging: highest value of the day, charged = False."""
    low, best = values[0][1], None
    for ts, v in values:
        low = min(low, v)
        if v - low >= SOC_PHASE_RISE and (best is None or v >= best[1]):
            best = (ts, v)
    if best:
        return best[0], best[1], True
    peak = max(v for _, v in values)
    return [ts for ts, v in values if v == peak][-1], peak, False


def soc_calibration(trough, peak):
    """Phase with a calibration charge (SoC above full or below the normal discharge limit)?"""
    return peak >= SOC_CALIB_MAX or (trough is not None and trough <= SOC_CALIB_MIN)


def soc_use(trough, peak):
    """Used share 0..1: peak minus low, limited to SOC_EMPTY..SOC_FULL."""
    return max(0.0, min(peak, SOC_FULL) - max(trough, SOC_EMPTY)) / (SOC_FULL - SOC_EMPTY)


def soc_phases(con, serial):
    """[("YYYY-MM-DD", kind, usage 0..1 or None, low, peak, delivered kWh or None), ...] ascending. Kind "ok",
    "kal" (calibration charge), "teil" (partial: too few values) or "offen" (open: no charging after it yet; usage and
    kWh provisional, as far as calculated). Usage for "ok" and "offen", kWh also for "kal"."""
    out = []
    for day, peak, trough, wh, cover in con.execute(
            "SELECT day, COALESCE(peak, soc_max), trough, wh, cover FROM soc_days WHERE serial=? ORDER BY day", (serial,)):
        kwh = round(wh / 1000, 2) if wh is not None and cover is not None and cover >= SOC_PHASE_COVER else None
        if soc_calibration(trough, peak):
            out.append((day, "kal", None, trough, peak, kwh))
        elif cover is None:
            out.append((day, "offen", None if trough is None else round(soc_use(trough, peak), 4), trough, peak,
                        None if wh is None else round(wh / 1000, 2)))
        elif cover < SOC_PHASE_COVER:
            out.append((day, "teil", None, None, peak, None))
        else:
            out.append((day, "ok", round(soc_use(trough, peak), 4), trough, peak, kwh))
    return out


def soc_weeks(con, serial):
    """Battery usage per week (from Monday): [["YYYY-MM-DD" (Monday), usage 0..1 or None, mean low, mean peak,
    valid phases, calibration phases, delivered kWh or None, days], ...] ascending. A phase counts towards the week of
    its day (of the peak). Usage and means = mean of the valid phases (from one on, also in weeks in progress; an open
    one with its provisional value), None without valid ones. Delivered from the counter values (battery_weeks_used).
    Days = Mon..Sun, each [usage or None, delivered kWh of the phase or None, kind as in soc_phases or None (no SoC)]."""
    weeks, kinds = {}, {}
    for day, kind, use, trough, peak, kwh in soc_phases(con, serial):
        d = dt.date.fromisoformat(day)
        phases, calib = weeks.setdefault((d - dt.timedelta(days=d.weekday())).isoformat(), ([], [0]))
        calib[0] += kind == "kal"
        if use is not None:  # "ok" or open with a provisional value
            phases.append((use, trough, peak))
        kinds[day] = [use, kwh, kind]
    used = battery_weeks_used(con, serial)
    for start in used:
        weeks.setdefault(start, ([], [0]))
    out = []
    for start, (phases, calib) in sorted(weeks.items()):
        mean = (lambda i: round(sum(p[i] for p in phases) / len(phases), 4)) if phases else (lambda i: None)
        monday = dt.date.fromisoformat(start)
        week_days = [(monday + dt.timedelta(days=i)).isoformat() for i in range(7)]
        out.append([start, mean(0), mean(1), mean(2), len(phases), calib[0], used.get(start),
                    [kinds.get(d, [None, None, None]) for d in week_days]])
    return out


def compact(path, keep_days=DETAIL_DAYS):
    """Aggregate completed days, recalculate weeks/months/years, delete old detailed data.

    Runs in its own thread with its own connection (does not block the asyncio loop).
    """
    con = sqlite3.connect(path, timeout=30, isolation_level=None)
    try:
        ensure_schema(con)
        now = dt.datetime.now(LOCAL_TZ)
        today, yesterday = now.date(), (now - DAY_SETTLE).date() - dt.timedelta(days=1)  # last completed day
        done = from_archive = 0
        for (serial,) in con.execute("SELECT serial FROM inverters").fetchall():
            record_battery(con, serial)
            record_battery_energy(con, serial)
            row = con.execute("SELECT MAX(start) FROM energy WHERE serial=? AND period='day'", (serial,)).fetchone()
            first_ts = _first_sample(con, serial)
            days = {}
            if first_ts:
                first = dt.datetime.fromisoformat(first_ts).astimezone(LOCAL_TZ).date()
                if row[0]:
                    first = max(first, dt.date.fromisoformat(row[0]) + dt.timedelta(days=1))
                if first <= yesterday:
                    days = daily_from_samples(con, serial, first, yesterday)
            touched = {p: set() for p in PERIODS}
            # IMMEDIATE: write lock right away. Reading first and then writing would abort with "database is locked"
            # (without waiting) if the logger writes in between
            con.execute("BEGIN IMMEDIATE")
            try:
                record_soc_days(con, serial, yesterday)
                for key, values in days.items():
                    for d, (kwh, partial) in values.items():
                        con.execute("INSERT OR REPLACE INTO energy VALUES(?,?,?,?,?,1,?)",
                                    (serial, "day", d.isoformat(), key, kwh, int(partial)))
                        for p in PERIODS:
                            touched[p].add(period_start(p, d))
                        done += 1
                from_archive += _archive_precedence(con, serial, yesterday, touched)
                # sum up week/month/year again from the daily values (only affected periods)
                for p, starts in touched.items():
                    for start in starts:
                        end = {"week": start + dt.timedelta(days=7),
                               "month": (start.replace(day=28) + dt.timedelta(days=4)).replace(day=1),
                               "year": start.replace(year=start.year + 1)}[p]
                        con.execute(
                            "INSERT OR REPLACE INTO energy "
                            "SELECT serial, ?, ?, key, SUM(value), COUNT(*), MAX(partial) FROM energy "
                            "WHERE serial=? AND period='day' AND start >= ? AND start < ? GROUP BY serial, key",
                            (p, start.isoformat(), serial, start.isoformat(), end.isoformat()))
                con.execute("COMMIT")
            except Exception:
                if con.in_transaction:
                    con.execute("ROLLBACK")
                raise
        # delete detailed data and finished sessions older than keep_days (from local midnight);
        # running sessions (ended NULL) stay, even if the connection has existed for weeks. Since the boundary only
        # moves at midnight, only the first run of the day deletes anything; the others find nothing.
        detail_cut = _utc(today - dt.timedelta(days=keep_days))
        counter_cut = _utc(today - dt.timedelta(days=min(keep_days, COUNTER_DAYS)))
        link_cut = _utc(today - dt.timedelta(days=min(keep_days, LINK_DAYS)))

        def samples_cut(_serial, key):  # counters only after the aggregation above; measurements no longer recorded completely
            kind = _SAMPLED.get(key)
            return _ALL if kind is None else counter_cut if kind == "energy" else detail_cut
        deleted = {table: _delete_older(con, table, col, cut) for table, col, cut in (
            ("samples", "ts", samples_cut), ("history", "ts_utc", detail_cut), ("sessions", "ended", detail_cut),
            ("link_stats", "ts", link_cut))}
        if done or from_archive or any(deleted.values()):
            log.info("Aggregated: %d daily values, %d taken from the inverter archive; deleted (details > %d, counters > %d, "
                     "connection statistics > %d days): %s", done, from_archive, keep_days, COUNTER_DAYS, LINK_DAYS,
                     ", ".join(f"{t} {n}" for t, n in deleted.items()))
    finally:
        con.close()
