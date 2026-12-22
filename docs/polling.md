# Polling the inverter

Goal: as few requests to the inverter as possible, because it drops data under load, and still complete data. Rules: read only, no new OIDs on the whitelist.

## Basic idea

1. **Inverter memory** (5-minute history, energy archive): can be fetched later and is the truth for history and energy.
2. **Counter readings:** a missed request costs no energy, only resolution.
3. **Live values:** volatile, only for display and the daily chart; gaps are allowed.

So live values are polled sparingly, and gaps are filled specifically from the inverter's memory.

## What is polled when

Intervals and OIDs: `app/subscription.json`, code: `Driver` in `app/rct_inverter.py`.

| Interval | Request |
|---|---|
| connection setup | subscribe to 83 OIDs like the portal; the inverter then sends them by itself (about 330 values/min). Plus name and firmware once |
| 5.5 s | heartbeat (serial number), plus PV A/B, grid and battery power if the inverter has not sent them itself in the last 4 s |
| 2.75 s | house consumption (the inverter sends it by itself only every 10–23 s) |
| 60 s | `net.slave_data`, core temperature, house consumption per phase, one info value in rotation |
| 300 s | energy counters, calibration etc.: only values used by the dashboard that did not arrive in the last 300 s, in batches of 8 with 0.5 s pause |
| 1 h | 5-minute history, backwards to the stored state; first 30 s after connection setup |
| 1 day | energy archive, backwards to the stored state (marker `fetch_state`, also applies after reconnects) |

That is just under 40 requests/min in theory, plus at most 44/min for the live values in the heartbeat.

- **Batches in the 300 s package:** sent as one package, the inverter discarded about 11 % of the requests; one by one only about 1 %.
- **History and archive one by one:** the next request only goes out after a response or timeout, because the inverter partly discards consecutive ones (evcc #36498).
- **Matching by OID**, not by order: the inverter pushes old responses out of its buffer later (rctclient #16).
- **Not allowed:** setting `pas.period` (interval of the values sent by itself), because that is a write access.

## Handling missing data

| Level | Rule |
|---|---|
| reception | discard and count frames with CRC errors and truncated frames; discard implausible values (NaN, infinity, magnitude above 10¹⁰, which includes broken counters), one line in `rct.log` per measurement and connection |
| history, archive | 3 attempts per request (`LOGGER_TRIES`); whatever is still missing goes into `gaps` and is refetched at most 5 times (`GAP_TRIES`, at the earliest after 50 min), afterwards only once the inverter delivers values for this OID again |
| storage | real values only, never interpolate; a gap is simply no entry |
| charts | one-minute value, otherwise the inverter's 5-minute history |
| energy today | difference of the total counters, otherwise the daily counter |
| energy of completed days | the inverter's archive takes precedence over the value from one-minute values. An archive day applies if the archive was read on a later day or a later day exists |
| display | "values outdated" if no value at all arrived for 5 min |

## Statistics (`link_stats`)

Every `LINK_REPORT` seconds and at the end of each connection one row per inverter: requests sent, answered, lost and late, latency, values sent by itself (pushes), broken frames, data volume. `overlap` counts requests sent again while one was still in flight. `detail` (JSON) contains the counters per kind (`heartbeat`, `load`, `live`, `minute`, `batch`, `history`, `backfill`, `archive`, `info`) and the pushes per OID.

Analysis: `python tools/link_report.py <copy of the DB>`.

Limits: a request counts as lost after 5 s, for history and archive after 10 s. A push can "answer" a request for the same OID; delays are therefore only detected for OIDs that are not subscribed. Whatever is open at the end of the connection does not count. In `proxy` mode all responses count as pushes.

## Open

- Mark outdated values per tile (grey with age, never as 0).
- Pause live requests while history or archive is being read; stagger connection setup (worth it with frequent reconnects).
- Shorten the subscription list to the OIDs used by the dashboard (27 of 83): the largest remaining load block, and according to the rctclient documentation the inverter accepts at most 64. Deviates from the portal's behaviour, so only test on one inverter and compare measurements.
- Discard further implausible values on reception (SoC outside 0..1, total counters running backwards).
- Unclear: does every READ count as a heartbeat? How long does the inverter keep the 5-minute history?

Rejected: a scheduler with a maximum age per OID (no benefit at this number of requests).

## Other projects

| Project | Approach |
|---|---|
| [evcc](https://github.com/evcc-io/evcc) (`meter/rct.go`, #25181, #36498) | one connection, 30 s cache, write accesses one after another |
| [rctmon](https://github.com/svalouch/rctmon) | permanent connection, counts lost and broken frames |
| [openWB](https://github.com/openWB/core) (`modules/devices/rct`) | resends open OIDs, without an upper limit |
| [rctclient](https://github.com/svalouch/python-rctclient) (#16) | protocol description (rctclient.readthedocs.io) |

None of them fills gaps from the inverter's memory, none states a limit for requests per second.
