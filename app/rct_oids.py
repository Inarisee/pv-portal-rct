"""
OIDs relevant to the dashboard with their own key, unit and data type.

Only these values are decoded and stored in `latest` (and, depending on the kind, in `samples`);
all other responses of the inverter are discarded. Only what the dashboard uses is included
(values in the 300 s package are only read if they are listed here: Driver._batch_oids).

Signs as delivered by the inverter (e.g. feed-in negative), no conversion.
"""
import math
import struct

# OID -> (key, unit, kind)
#   power | energy | soc: current value (latest) and one-minute values (samples, balance or daily energy)
#   latest | int32 | uint32: current value only, no one-minute values; uint32 = bit field | text
DASHBOARD = {
    # power [W] (low-pass filtered, as subscribed by the portal)
    "DB11855B": ("pv_a_power", "W", "power"),        # dc_conv.dc_conv_struct[0].p_dc_lp
    "0CB5D21B": ("pv_b_power", "W", "power"),        # dc_conv.dc_conv_struct[1].p_dc_lp
    "91617C58": ("grid_power", "W", "power"),        # g_sync.p_ac_grid_sum_lp
    "1AC87AA0": ("load_power", "W", "latest"),       # g_sync.p_ac_load_sum_lp (energy flow; the balance calculates it itself)
    "400F015B": ("battery_power", "W", "power"),     # g_sync.p_acc_lp
    # battery
    "959930BF": ("soc", "", "soc"),                  # battery.soc (0..1)
    # energy counters [Wh]: day
    "2AE703F2": ("pv_a_day", "Wh", "energy"),
    "FBF3CE97": ("pv_b_day", "Wh", "energy"),
    "2F3C1D7D": ("load_day", "Wh", "energy"),
    "3C87C4F5": ("grid_feed_day", "Wh", "energy"),
    "867DEF7D": ("grid_load_day", "Wh", "energy"),
    "B9A026F9": ("ext_day", "Wh", "energy"),
    # month/year: current value only (yearly/monthly counters of the statistics)
    "81AE960B": ("pv_a_month", "Wh", "latest"),
    "7AB9B045": ("pv_b_month", "Wh", "latest"),
    "F0BE6429": ("load_month", "Wh", "latest"),
    "65B624AB": ("grid_feed_month", "Wh", "latest"),
    "126ABC86": ("grid_load_month", "Wh", "latest"),
    "AF64D0FE": ("pv_a_year", "Wh", "latest"),
    "BD55D796": ("pv_b_year", "Wh", "latest"),
    "C7D3B479": ("load_year", "Wh", "latest"),
    "26EFFC2F": ("grid_feed_year", "Wh", "latest"),
    "DE17F021": ("grid_load_year", "Wh", "latest"),
    # total
    "FC724A9E": ("pv_a_total", "Wh", "energy"),
    "68EEFD3D": ("pv_b_total", "Wh", "energy"),
    "EFF4B537": ("load_total", "Wh", "energy"),
    "44D4C533": ("grid_feed_total", "Wh", "energy"),
    "62FBE7DC": ("grid_load_total", "Wh", "energy"),
    "A59C8428": ("ext_total", "Wh", "energy"),
    # state (the inverter sends these by itself because they are in the subscription profile; no own request)
    "C0DF2978": ("battery_cycles", "", "int32"),     # battery.cycles
    "381B8BF9": ("battery_soh", "", "latest"),       # battery.soh (0..1)
    "5570401B": ("battery_stored", "Wh", "latest"),  # battery.stored_energy  total charged (efficiency)
    "A9033880": ("battery_used", "Wh", "latest"),    # battery.used_energy  total discharged
    "37F9D5CA": ("fault_0", "", "uint32"),           # fault[0].flt  fault bit field 1
    "234B4736": ("fault_1", "", "uint32"),           # fault[1].flt  fault bit field 2
    "3B7FCD47": ("fault_2", "", "uint32"),           # fault[2].flt  fault bit field 3
    "7F813D73": ("fault_3", "", "uint32"),           # fault[3].flt  fault bit field 4
    "F79D41D9": ("temp_heatsink", "°C", "latest"),   # db.temp1  heat sink (subscribed)
    "4F735D10": ("temp_bat_stage", "°C", "latest"),  # db.temp2  heat sink of the battery power stage (subscribed)
    # via READ in the 60 s package (subscription.json, minute.oids)
    "C24E85D0": ("temp_core", "°C", "latest"),       # db.core_temp
    "03A39CA2": ("load_l1", "W", "latest"),          # g_sync.p_ac_load[0]  house consumption phase 1
    "2788928C": ("load_l2", "W", "latest"),          # g_sync.p_ac_load[1]
    "F0B436DD": ("load_l3", "W", "latest"),          # g_sync.p_ac_load[2]
    # via READ in the 300 s package (subscription.json, batch.extra)
    "B6623608": ("bat_next_calib", "", "uint32"),    # power_mng.bat_next_calib_date (Unix time)
    "93C0C2E2": ("bat_calib_interval", "d", "uint32"),  # power_mng.bat_calib_reqularity (days)
    # texts
    "7924ABD9": ("serial", "", "text"),              # inverter_sn  -> key for all data
    "EBC62737": ("description", "", "text"),         # android_description (name in the app)
    "DDD1C2D0": ("firmware", "", "text"),            # svnversion
}

SERIAL_OID = "7924ABD9"
DESCRIPTION_OID = "EBC62737"

# 5-minute history: logger OID -> key (values = mean over 5 min, W or SoC 0..1).
# Only what the balance uses (rct_web.HISTORY_SERIES); not house, inverter AC and external (eload, eac, eext).
HISTORY = {
    "50B441C1": "pv_a",        # logger.minutes_ea_log_ts
    "1D49380A": "pv_b",        # logger.minutes_eb_log_ts
    "CBDAD315": "battery",     # logger.minutes_ebat_log_ts
    "A60082A9": "grid_feed",   # logger.minutes_egrid_feed_log_ts
    "9247DB99": "grid_load",   # logger.minutes_egrid_load_log_ts
    "5293B668": "soc",         # logger.minutes_soc_log_ts
}

# Energy archive of the inverter (daily/monthly/yearly values): logger OID -> (period, key).
# Only what the statistics use (rct_store); not inverter AC and external (eac, eext).
# Requested like the 5-minute history: WRITE of a point in time, response = values before that time (Wh).
ARCHIVE = {
    "FCF4E78D": ("day", "pv_a"),         # logger.day_ea_log_ts
    "0DF164DE": ("day", "pv_b"),         # logger.day_eb_log_ts
    "CA6D6472": ("day", "load"),         # logger.day_eload_log_ts
    "B20D1AD6": ("day", "grid_feed"),    # logger.day_egrid_feed_log_ts
    "05C7CFB1": ("day", "grid_load"),    # logger.day_egrid_load_log_ts
    "2F0A6B15": ("month", "pv_a"),       # logger.month_ea_log_ts
    "6B5A56C2": ("month", "pv_b"),       # logger.month_eb_log_ts
    "431509D1": ("month", "load"),       # logger.month_eload_log_ts
    "921997EE": ("month", "grid_feed"),  # logger.month_egrid_feed_log_ts
    "5D34D09D": ("month", "grid_load"),  # logger.month_egrid_load_log_ts
    "4C14CC7C": ("year", "pv_a"),        # logger.year_ea_log_ts
    "34ECA9CA": ("year", "pv_b"),        # logger.year_eb_log_ts
    "E5FBCC6F": ("year", "load"),        # logger.year_eload_log_ts
    "19B814F2": ("year", "grid_feed"),   # logger.year_egrid_feed_log_ts
    "C55EF32E": ("year", "grid_load"),   # logger.year_egrid_load_log_ts
}

# These OIDs may be written to (= a query, not a setting)
LOGGER_QUERY_OIDS = set(HISTORY) | set(ARCHIVE)

RESPONSE_CMDS = {0x05, 0x06, 0x45, 0x46}


# Largest plausible magnitude (W, Wh, °C ...): no total counter of a home system reaches 10 GWh. Broken counters of
# the inverter deliver far larger numbers (observed in ReCT, e.g. energy.e_grid_feed_total).
PLAUSIBLE_MAX = 1e10


def clean_float(v: float):
    """Denormalised tiny values (e.g. 5.6e-45 at night) are 0. NaN/Inf -> None (no measurement; cannot be
    represented as a JSON number: json.dumps would write NaN and the browser could not read the whole response),
    likewise magnitudes above PLAUSIBLE_MAX."""
    if not math.isfinite(v) or abs(v) > PLAUSIBLE_MAX:
        return None
    return 0.0 if abs(v) < 1e-30 else v


TEXT_MAX = 200  # bytes; real texts (name, firmware, serial number) are much shorter


def decode_text(data: bytes) -> str:
    return data[:TEXT_MAX].split(b"\x00", 1)[0].decode("utf-8", "replace").strip()


def decode_float(data: bytes):
    return clean_float(struct.unpack(">f", data)[0]) if len(data) == 4 else None


def decode_int(data: bytes, signed: bool):
    return int.from_bytes(data, "big", signed=signed) if len(data) == 4 else None


SAMPLED_KINDS = {"power", "energy", "soc"}  # kinds with one-minute values in `samples`


def decode_timeseries(data: bytes):
    """LONG_RESPONSE of a logger OID: 4 B query time + n x (4 B time, 4 B float).
    Returns [(unix_ts, value)]; the times are the inverter's wall-clock time (local), encoded as UTC."""
    if len(data) < 4 or (len(data) - 4) % 8:
        return None
    out = []
    for i in range(4, len(data), 8):
        ts = int.from_bytes(data[i:i + 4], "big")
        out.append((ts, clean_float(struct.unpack(">f", data[i + 4:i + 8])[0])))
    return out
