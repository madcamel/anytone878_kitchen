#!/usr/bin/env python3
"""scantest.py : time the stock memory scan against fastscan on the live radio. RAM only: no settings
or codeplug writes. Receive only.

    scantest.py [--secs N] [--list CH,CH,...] [--mode both|stock|fast]

Starts a memory scan with the key that has the Scan function (found in radio_settings), replaces the
scan list in RAM (scan_list, which stock loads from the codeplug at scan start) with the given channel
numbers, then samples scan_idx over USB for N seconds per mode (fastscan off = stock, then on). Reports
laps (wraps of the index) per minute, channels examined per second, and where the scan stopped with
the squelch open. Stops the scan at the end; the stock stop path re-applies the channel, and the next
scan start reloads the real list.
"""
import argparse
import os
import struct
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../../../../tools"))
from radio import Radio  # noqa: E402

RS = 0x20007FF8                                   # radio_settings
SCAN_MODE, SCAN_IDX, SCAN_LIST, SCAN_COUNT = 0x20000C9D, 0x200003A4, 0x20008A74, 0x200003EB
ANA_SQ_OPEN = 0x2000003E
KEYS = {0x10: 0x15, 0x11: 0x16, 0x12: 0x17, 0x13: 0x13, 0x14: 0x14}   # settings offset -> key code
FN_SCAN = 10
PERIOD = 0.01                                     # s between samples: polling flat out starves task_p14 (USB task p3 serves it)
# fastscan.c struct state
O_DIAG = 174                                      # ev_i, flags, ev[16]
O_ENABLED, O_STATS, STATS = 4, 16, ("steps", "probes", "skipped", "hot", "unsure", "budget_out", "probe_cyc")
LOCAL_PATH = os.path.join(os.path.dirname(__file__), "../../../../work/fastscan.json")


def local(key):
    """this radio's test channels: work/fastscan.json (git-ignored; codeplug channels stay private).
    Keys: scan_list [ch, ...]; bands {name: {lo: Hz, chans: [[ch, MHz], ...], shift: dB}};
    sqsweep {chan, mhz, quiet: [ch, ...]}."""
    import json
    try:
        return json.load(open(LOCAL_PATH))[key]
    except (OSError, KeyError):
        raise SystemExit("no '%s' in %s: describe this radio's test channels there (see scantest.local)"
                         % (key, os.path.normpath(LOCAL_PATH)))


def u8(r, a):
    return r.peek(a, 1)[0]


def scan_key(r):
    k = r.peek(RS + 0x10, 5)
    for off, code in KEYS.items():
        if k[off - 0x10] == FN_SCAN:
            return code
    raise SystemExit("no key has the Scan function (short press): assign one in the key settings")


def set_scan(r, key, on):
    for _ in range(4):
        if (u8(r, SCAN_MODE) == 2) == on:
            return
        r.key(key)                                # the first key after idle only wakes the backlight
        time.sleep(0.8)
    raise SystemExit("scan did not %s (scan_mode=%d)" % ("start" if on else "stop", u8(r, SCAN_MODE)))


def run(r, fs, enabled, chans, secs):
    r.poke(fs + O_ENABLED, bytes([enabled]))
    r.poke(fs + O_STATS, bytes(4 * len(STATS)))
    r.poke(SCAN_LIST, struct.pack("<50H", *(chans + [0xFFFF] * (50 - len(chans)))))
    r.poke(SCAN_COUNT, bytes([len(chans)]))
    r.poke(SCAN_IDX, b"\0")
    time.sleep(0.5)
    t0 = time.time()
    r.poke(fs + O_DIAG, bytes(1)); r.poke(fs + O_DIAG + 2, bytes(4 * 16))
    last, lastl, changes, wraps, samples, sq = None, None, 0, [], 0, {}
    while time.time() - t0 < secs:
        idx, = r.peek(SCAN_IDX, 1)
        open_ = u8(r, ANA_SQ_OPEN)
        samples += 1
        now = time.time() - t0
        if last is not None and idx != last:
            changes += 1
        if idx != 0x32:                           # stock visits the selected-channel slot between laps
            if lastl is not None and idx < lastl:
                wraps.append(now)
            lastl = idx
        if open_:
            sq[idx] = sq.get(idx, 0) + 1
        last = idx
        time.sleep(PERIOD)
    st = dict(zip(STATS, struct.unpack("<7I", r.peek(fs + O_STATS, 28))))
    d = r.peek(fs + O_DIAG, 2 + 4 * 16)
    ev = [v for v in struct.unpack_from("<16I", d, 2) if v]
    st["events"] = [("hot" if v >> 24 == 1 else "unsure", chans[v & 0xFF] if (v & 0xFF) < len(chans) else "sel",
                     "%d/%d dB" % (v >> 8 & 0xFF, v >> 16 & 0xFF)) for v in ev]
    laps = len(wraps) - 1
    lap_s = (wraps[-1] - wraps[0]) / laps if laps > 0 else None
    return dict(secs=secs, samples=samples, idx_changes=changes, lap_s=lap_s, wraps=len(wraps),
                sq_open={(chans[i] if i < len(chans) else "sel"): n for i, n in sorted(sq.items())}, stats=st)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--secs", type=float, default=60)
    ap.add_argument("--list", help="channel numbers (default: scan_list in work/fastscan.json)")
    ap.add_argument("--period", type=float, default=0.01)
    ap.add_argument("--mode", default="both", choices=("both", "stock", "fast"))
    a = ap.parse_args()
    global PERIOD
    PERIOD = a.period
    chans = ([int(x) for x in a.list.split(",")] if a.list else local("scan_list"))[:50]
    r = Radio()
    mods = r.mods()
    if "fastscan" not in mods:
        raise SystemExit("fastscan not in the running image")
    fs = mods["fastscan"]["ram"]
    if u8(r, 0x20000951) != 0:
        raise SystemExit("radio not on the standby screen")
    key = scan_key(r)
    modes = {"both": (0, 1), "stock": (0,), "fast": (1,)}[a.mode]
    try:
        set_scan(r, key, True)
        for en in modes:
            res = run(r, fs, en, chans, a.secs)
            st = res.pop("stats")
            print("%s: %s" % ("fastscan" if en else "stock   ", res))
            if en:
                cyc_ms = st["probe_cyc"] / 120000
                print("          stats %s; probing %.0f ms total, %.1f ms/probe" %
                      (st, cyc_ms, cyc_ms / st["probes"] if st["probes"] else 0))
    finally:
        r.poke(fs + O_ENABLED, b"\1")
        set_scan(r, key, False)
    print("scan stopped; fastscan left enabled")


if __name__ == "__main__":
    main()
