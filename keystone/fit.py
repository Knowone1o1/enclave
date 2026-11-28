"""A tiny reader for Garmin FIT files (standard library only).

FIT is Garmin's binary format. A file is: a 12/14-byte header (".FIT" at byte 8),
then records, then a 2-byte CRC. Each record starts with one header byte:
  * definition record  -> says which fields (number, size, type) a "local" message has
  * data record        -> the values, laid out like its definition
  * compressed-time    -> a data record with a 5-bit time offset in the header byte
We only decode single-number fields (that is all the health import needs);
strings and arrays come back as None. The CRC is not checked: a broken file
simply raises ValueError and stays in the inbox.

Only the daily-health bits are pulled out, see `daily_health`:
  * monitoring_hr_data (211)  resting heart rate of the day
  * monitoring (55)           steps, cumulative per day and activity type
  * sleep_level (275)         sleep stages over the night
Activity files (runs, rides) are skipped right after their first message.
"""
from __future__ import annotations

import datetime as dt
import struct

FIT_EPOCH = 631065600            # 1989-12-31 00:00 UTC as a Unix time
TIMESTAMP = 253                  # field number used by every message for its time

# base type (low 5 bits) -> (struct code, invalid value). "z" types use 0 as invalid.
_BASE = {
    0x00: ("B", 0xFF), 0x01: ("b", 0x7F), 0x02: ("B", 0xFF), 0x03: ("h", 0x7FFF),
    0x04: ("H", 0xFFFF), 0x05: ("i", 0x7FFFFFFF), 0x06: ("I", 0xFFFFFFFF),
    0x08: ("f", None), 0x09: ("d", None), 0x0A: ("B", 0), 0x0B: ("H", 0), 0x0C: ("I", 0),
    0x0D: ("B", 0xFF), 0x0E: ("q", 0x7FFFFFFFFFFFFFFF), 0x0F: ("Q", 0xFFFFFFFFFFFFFFFF),
    0x10: ("Q", 0),
}


def messages(data: bytes):
    """Yield (global message number, {field number: value}) for every data record.
    Raises ValueError for anything that isn't a whole FIT file."""
    try:
        yield from _messages(data)
    except (struct.error, IndexError, TypeError) as e:
        raise ValueError(f"FIT file is cut off or broken ({e})") from None


def _messages(data: bytes):
    if len(data) < 12 or data[8:12] != b".FIT":
        raise ValueError("not a FIT file")
    hsize = data[0]
    end = min(len(data), hsize + struct.unpack_from("<I", data, 4)[0])
    pos, defs, last_ts = hsize, {}, 0
    while pos < end:
        h = data[pos]
        pos += 1
        if h & 0x80:                                  # compressed timestamp header
            local, offset = (h >> 5) & 0x03, h & 0x1F
            last_ts += (offset - last_ts) & 0x1F
            extra_ts = last_ts
        else:
            local, extra_ts = h & 0x0F, None
            if h & 0x40:                              # definition record
                arch, gnum, nfields = data[pos + 1], data[pos + 2:pos + 4], data[pos + 4]
                endian = ">" if arch == 1 else "<"
                gnum = struct.unpack(endian + "H", gnum)[0]
                pos += 5
                fields = [tuple(data[pos + 3 * i:pos + 3 * i + 3]) for i in range(nfields)]
                pos += 3 * nfields
                dev_size = 0
                if h & 0x20:                          # developer fields: sizes only, values skipped
                    ndev = data[pos]
                    dev_size = sum(data[pos + 1 + 3 * i + 1] for i in range(ndev))
                    pos += 1 + 3 * ndev
                defs[local] = (gnum, endian, fields, dev_size)
                continue
        if local not in defs:
            raise ValueError("data record without a definition")
        gnum, endian, fields, dev_size = defs[local]
        if pos + sum(f[1] for f in fields) + dev_size > end:
            raise ValueError("FIT file is cut off")
        values = {}
        for num, size, base in fields:
            values[num] = _value(data, pos, size, base, endian)
            pos += size
        pos += dev_size
        if not _is_time(values.get(TIMESTAMP)):
            values.pop(TIMESTAMP, None)               # a broken file can give it a float type
        if TIMESTAMP in values:
            last_ts = values[TIMESTAMP]
        elif extra_ts is not None:
            values[TIMESTAMP] = extra_ts
        yield gnum, values


def _is_time(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _value(data, pos, size, base, endian):
    code, invalid = _BASE.get(base & 0x1F, (None, None))
    if code is None or struct.calcsize(code) != size:
        return None                                   # string / array / unknown: not needed
    v = struct.unpack_from(endian + code, data, pos)[0]
    return None if v == invalid else v


# ---------------- daily health
_ACTIVITY_FILE = 4               # file_id.type for runs, rides, ...
_STEP_TYPES = (1, 6)             # activity_type running, walking: their "cycles" are steps
_ASLEEP = (2, 3, 4)              # sleep_level light, deep, rem (0 unmeasurable, 1 awake)
_MAX_OFFSET = 14 * 3600          # real time zones are within +-14 h of UTC
_EPOCH = dt.datetime(1989, 12, 31, tzinfo=dt.timezone.utc)


def daily_health(data: bytes) -> dict[str, dict]:
    """{date: {"resting_hr"/"steps"/"sleep_hours": value}} from one FIT file.
    Dates are local days when the file says its UTC offset (monitoring_info), else UTC."""
    offset = 0
    rhr, steps, levels = {}, {}, []                   # steps: {(utc_ts, type): cycles}
    for gnum, f in messages(data):
        ts = f.get(TIMESTAMP)                         # always an int or None (see _messages)
        if gnum == 0 and f.get(0) == _ACTIVITY_FILE:
            return {}                                 # a workout file: daily totals come from monitoring
        elif gnum == 103 and ts is not None and _is_time(f.get(0)):
            if abs(f[0] - ts) <= _MAX_OFFSET:         # local_timestamp - timestamp; nonsense ignored
                offset = f[0] - ts
        elif gnum == 211 and ts is not None:
            value = f.get(1) or f.get(0)              # today's resting HR, else the 7-day one
            if value:
                rhr[ts] = value
        elif gnum == 55 and ts is not None and f.get(5) in _STEP_TYPES and f.get(3) is not None:
            steps[(ts, f[5])] = f[3]
        elif gnum == 275 and ts is not None and f.get(0) is not None:
            levels.append((ts, f[0]))

    def day(ts):
        try:                                          # plain date maths: no OS call, so no
            return (_EPOCH + dt.timedelta(seconds=ts + offset)).date().isoformat()  # Windows OSError
        except (OverflowError, ValueError) as e:
            raise ValueError(f"FIT time out of range ({e})") from None

    days: dict[str, dict] = {}
    for ts, value in rhr.items():
        days.setdefault(day(ts), {})["resting_hr"] = value
    best: dict[tuple, int] = {}                       # steps count up during the day: keep the highest
    for (ts, kind), n in steps.items():
        key = (day(ts), kind)
        best[key] = max(best.get(key, 0), n)
    for (d, _kind), n in best.items():
        days.setdefault(d, {})
        days[d]["steps"] = days[d].get("steps", 0) + n
    levels.sort()
    asleep = sum(b[0] - a[0] for a, b in zip(levels, levels[1:]) if a[1] in _ASLEEP)
    if asleep > 0:                                    # the night belongs to the day you wake up
        days.setdefault(day(levels[-1][0]), {})["sleep_hours"] = asleep / 3600
    return days
