"""
Analysis of the connection statistics (table link_stats, see docs/polling.md).

  python tools/link_report.py <copy of rct.sqlite> [--days 7] [--serial SN]

Never open the live DB over a network share, copy it first. Prints per inverter: daily values, loss per kind of
request, loss per hour (local time) and the mean push interval per subscribed OID.
"""
import argparse
import datetime as dt
import json
import os
import sqlite3
from collections import defaultdict
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
try:
    TZ = ZoneInfo("Europe/Berlin")
except Exception:  # Windows without tzdata: local time of the computer
    TZ = None


def oid_names():
    with open(os.path.join(HERE, "..", "app", "subscription.json"), encoding="utf-8") as f:
        p = json.load(f)
    names = {}
    for sec in p.values():
        if isinstance(sec, dict):
            for o in sec.get("oids", []) + sec.get("rotate", []) + sec.get("extra", {}).get("oids", []):
                names[o["oid"].upper()] = o.get("name") or o["oid"]
    return names


def pct(part, whole):
    return f"{100 * part / whole:5.1f} %" if whole else "    -  "


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("db")
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--serial")
    a = ap.parse_args()
    con = sqlite3.connect(f"file:{a.db}?mode=ro", uri=True)
    since = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=a.days)).isoformat()
    rows = con.execute(
        "SELECT serial, ts, seconds, sent, answered, lost, late, overlap, lat_avg, lat_p95, pushes, crc, broken, "
        "rx_bytes, detail FROM link_stats WHERE ts >= ? AND (? IS NULL OR serial = ?) ORDER BY serial, ts",
        (since, a.serial, a.serial)).fetchall()
    if not rows:
        print(f"No statistics in the last {a.days} days.")
        return
    names = oid_names()
    by_serial = defaultdict(list)
    for r in rows:
        by_serial[r[0]].append(r)

    for serial, rs in by_serial.items():
        print(f"\n=== {serial}: {len(rs)} statistics rows in {a.days} days")
        sessions = defaultdict(int)
        for (started,) in con.execute("SELECT started FROM sessions WHERE serial=? AND started >= ?", (serial, since)):
            sessions[dt.datetime.fromisoformat(started).astimezone(TZ).date()] += 1

        print("\nDay         Conn.  Requests  lost            late       CRC  trunc.   Pushes/min  KB/h   Latency")
        days = defaultdict(lambda: [0.0] * 9)
        for _, ts, sec, sent, ans, lost, late, ovl, lavg, lp95, push, crc, broken, rx, _d in rs:
            d = days[dt.datetime.fromisoformat(ts).astimezone(TZ).date()]
            for i, v in enumerate((sec, sent, lost, late, crc, broken, push, rx)):
                d[i] += v or 0
            if lavg is not None:
                d[8] = max(d[8], lp95 or 0)
        for day, (sec, sent, lost, late, crc, broken, push, rx, p95) in sorted(days.items()):
            print(f"{day}  {sessions.get(day, 0):5d}  {sent:8.0f}  {lost:6.0f} {pct(lost, sent)}  {late:9.0f}  "
                  f"{crc:3.0f}  {broken:7.0f}  {push / max(sec, 1) * 60:10.1f}  {rx / 1024 / max(sec, 1) * 3600:5.0f}"
                  f"   max p95 {p95 * 1000:.0f} ms")

        kinds = defaultdict(lambda: [0] * 5)
        hours = defaultdict(lambda: [0, 0])
        pushes, seconds = defaultdict(int), 0.0
        for _, ts, sec, sent, *_x, detail in rs:
            det = json.loads(detail)
            seconds += sec or 0
            h = dt.datetime.fromisoformat(ts).astimezone(TZ).hour
            for k, v in det["kinds"].items():
                kinds[k] = [x + y for x, y in zip(kinds[k], v)]
                hours[h][0] += v[0]
                hours[h][1] += v[2]
            for oid, n in det["pushes"].items():
                pushes[oid] += n

        print("\nKind            sent     answered  lost            late       overlap")
        for k, (sent, ans, lost, late, ovl) in sorted(kinds.items()):
            print(f"{k:10s}  {sent:8d}  {ans:11d}  {lost:6d} {pct(lost, sent)}  {late:9d}  {ovl:7d}")

        print("\nHour    Requests  lost")
        for h in range(24):
            sent, lost = hours.get(h, (0, 0))
            if sent:
                print(f"  {h:02d}    {sent:7d}  {lost:6d} {pct(lost, sent)}")

        print("\nPushes (without request), mean interval")
        for oid, n in sorted(pushes.items(), key=lambda x: -x[1]):
            print(f"  {oid}  {names.get(oid, '?'):45s} {n:7d}  every {seconds / n:6.1f} s")


if __name__ == "__main__":
    main()
