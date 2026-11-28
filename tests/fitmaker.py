"""Write small FIT files for tests (the opposite of keystone/fit.py).

    make([(local, global_num, [(field_num, base_type, value), ...]), ...])
Each message gets its own definition record. Value None writes the field's
"invalid" marker. ("compressed", local, offset, values) items write a
compressed-time record for an already-defined local message.
"""
import struct

_CODES = {0x00: "B", 0x02: "B", 0x84: "H", 0x86: "I", 0x07: "s", 0x88: "f"}
_INVALID = {0x00: 0xFF, 0x02: 0xFF, 0x84: 0xFFFF, 0x86: 0xFFFFFFFF, 0x88: float("nan")}


def make(records) -> bytes:
    body = b""
    defined = {}
    for rec in records:
        if rec[0] == "compressed":                    # ("compressed", local, offset, values)
            _, local, offset, values = rec
            body += bytes([0x80 | (local << 5) | offset]) + _pack(defined[local], values)
            continue
        local, gnum, fields = rec
        layout = [(num, base) for num, base, _ in fields]
        if defined.get(local) != layout:
            body += bytes([0x40 | local, 0, 0]) + struct.pack("<HB", gnum, len(fields))
            for num, base in layout:
                size = struct.calcsize(_CODES[base]) if base != 0x07 else 8
                body += bytes([num, size, base])
            defined[local] = layout
        body += bytes([local]) + _pack(layout, [v for _, _, v in fields])
    header = struct.pack("<BBHI4s", 12, 0x20, 2132, len(body), b".FIT")
    return header + body + b"\0\0"                    # CRC not checked by the reader


def _pack(layout, values):
    out = b""
    for (num, base), v in zip(layout, values):
        if base == 0x07:
            out += (v or "").encode()[:8].ljust(8, b"\0")
        else:
            out += struct.pack("<" + _CODES[base], _INVALID[base] if v is None else v)
    return out


def ts(iso: str) -> int:
    """'2026-11-20T06:30:00' (UTC) -> FIT timestamp."""
    import datetime as dt
    t = dt.datetime.fromisoformat(iso).replace(tzinfo=dt.timezone.utc).timestamp()
    return int(t) - 631065600


def samples() -> dict[str, bytes]:
    """The sample files in tests/data/health/ (run this file to rewrite them)."""
    t = ts
    monitor = make([
        (0, 0, [(0, 0x00, 32)]),                                          # file_id: monitoring_b
        (1, 103, [(253, 0x86, t("2026-11-20T00:00:00")),                  # monitoring_info:
                  (0, 0x86, t("2026-11-20T01:00:00"))]),                  #   local time = UTC+1
        (2, 211, [(253, 0x86, t("2026-11-19T23:00:00")), (0, 0x02, 54), (1, 0x02, 51)]),
        (3, 55, [(253, 0x86, t("2026-11-20T09:00:00")), (5, 0x00, 6), (3, 0x86, 3000)]),
        (3, 55, [(253, 0x86, t("2026-11-20T18:00:00")), (5, 0x00, 6), (3, 0x86, 7000)]),
        (3, 55, [(253, 0x86, t("2026-11-20T19:00:00")), (5, 0x00, 1), (3, 0x86, 1500)]),
        (3, 55, [(253, 0x86, t("2026-11-20T20:00:00")), (5, 0x00, 2), (3, 0x86, 9999)]),  # cycling: not steps
        (3, 55, [(253, 0x86, t("2026-11-20T23:30:00")), (5, 0x00, 6), (3, 0x86, 200)]),   # 00:30 local, next day
    ])
    sleep = make([
        (0, 0, [(0, 0x00, 49)]),
        (1, 275, [(253, 0x86, t("2026-11-20T22:00:00")), (0, 0x00, 2)]),  # light
        (1, 275, [(253, 0x86, t("2026-11-21T01:00:00")), (0, 0x00, 3)]),  # deep
        (1, 275, [(253, 0x86, t("2026-11-21T03:00:00")), (0, 0x00, 1)]),  # awake
        (1, 275, [(253, 0x86, t("2026-11-21T03:29:50")), (0, 0x00, 1)]),  # still awake
        ("compressed", 1, t("2026-11-21T03:30:00") & 0x1F, [None, 4]),    # rem, 10 s later (compressed time)
        (1, 275, [(253, 0x86, t("2026-11-21T05:30:00")), (0, 0x00, 1)]),  # awake: woke up
    ])
    return {"monitor_20261120.fit": monitor, "sleep_20261121.fit": sleep}


if __name__ == "__main__":
    import os
    here = os.path.join(os.path.dirname(__file__), "data", "health")
    for name, data in samples().items():
        open(os.path.join(here, name), "wb").write(data)
