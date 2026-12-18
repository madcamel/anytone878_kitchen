#!/usr/bin/env python3
"""sqsweep.py : where does the radio's squelch open, in fastscan probe units (dB over the floor)?

    sqsweep.py [--chan N --mhz F --quiet a,b,...] [--secs 8] [--gain 0] [--steps 0,3,6,...]
    (chan/mhz/quiet default to "sqsweep" in work/fastscan.json: this radio's channels, kept local)

Scans a RAM list of CHAN + quiet channels with fastscan at margin 1 (every reading counts as hot, so
the stock squelch check runs on CHAN every lap), while a HackRF sends an unmodulated carrier on CHAN's
frequency, stepping down in level. Per level: the probe's readings of CHAN (watch_idx) and the floor,
and whether the stock squelch opened on it. TRANSMITS (HackRF, low level, CW): only on a frequency the
owner has cleared. RAM only on the radio; restores margin 6 / watch off and stops the scan at the end.
"""
import argparse
import os
import struct
import subprocess
import sys
import time

import numpy as np

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../../../tools"))
import scantest as T  # noqa: E402
from radio import Radio  # noqa: E402

FS = 2_000_000
OFFS = 200_000                                    # tone above the LO: the LO leak stays off-channel
O_MARGIN, O_LAST_FLOOR, O_WATCH_IDX, O_WATCH_DB = 5, 45, 46, 47


def iq_file(path, atten_db):
    n = FS // 10                                  # 100 ms, looped by hackrf_transfer -R
    a = 127 * 10 ** (-atten_db / 20)
    t = np.arange(n)
    z = a * np.exp(2j * np.pi * OFFS * t / FS)
    iq = np.empty(2 * n, np.int8)
    iq[0::2] = np.round(z.real).astype(np.int8)
    iq[1::2] = np.round(z.imag).astype(np.int8)
    iq.tofile(path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--chan", type=int, help="carrier-squelch channel to send on")
    ap.add_argument("--mhz", type=float, help="its RX frequency")
    ap.add_argument("--quiet", help="quiet channels of the same band, for the floor")
    ap.add_argument("--secs", type=float, default=8)
    ap.add_argument("--gain", type=int, default=0, help="hackrf_transfer -x (TX VGA, 0-47 dB)")
    ap.add_argument("--steps", default=",".join(str(x) for x in range(0, 43, 3)), help="digital attenuation, dB")
    ap.add_argument("--gap", type=float, default=1.0, help="s off between levels (squelch must close: hysteresis)")
    ap.add_argument("--tmp", default=os.path.expanduser("~/.tmp/claude"))
    a = ap.parse_args()
    if a.chan is None or a.mhz is None or a.quiet is None:
        L = T.local("sqsweep")
        a.chan = L["chan"] if a.chan is None else a.chan
        a.mhz = L["mhz"] if a.mhz is None else a.mhz
        a.quiet = ",".join(map(str, L["quiet"])) if a.quiet is None else a.quiet
    chans = [a.chan] + [int(x) for x in a.quiet.split(",")]
    os.makedirs(a.tmp, mode=0o700, exist_ok=True)
    iq = os.path.join(a.tmp, "sqsweep_%d.iq" % os.getpid())
    r = Radio()
    fs = r.mods()["fastscan"]["ram"]
    key = T.scan_key(r)
    lo = int(round(a.mhz * 1e6)) - OFFS
    rows, cur = [], [None]
    try:
        T.set_scan(r, key, True)
        r.poke(fs + T.O_ENABLED, b"\1")
        r.poke(fs + O_MARGIN, b"\1")
        r.poke(T.SCAN_LIST, struct.pack("<50H", *(chans + [0xFFFF] * (50 - len(chans)))))
        r.poke(T.SCAN_COUNT, bytes([len(chans)]))
        r.poke(T.SCAN_IDX, b"\0")
        r.poke(fs + O_WATCH_IDX, b"\0")
        time.sleep(3)                             # floors for the band
        for att in [None] + [int(x) for x in a.steps.split(",")] + [None]:
            tx = None
            if att is not None:
                iq_file(iq, att)
                tx = subprocess.Popen(["hackrf_transfer", "-t", iq, "-f", str(lo), "-s", str(FS), "-x", str(a.gain),
                                       "-a", "0", "-R"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                cur[0] = tx
                time.sleep(1.0)
            r.poke(fs + O_WATCH_DB, b"\0")
            dbs, fls, opened, at_chan, t0 = [], [], 0, 0, time.time()
            while time.time() - t0 < a.secs:
                idx = r.peek(T.SCAN_IDX, 1)[0]
                if idx == 0:
                    at_chan += 1
                    opened += r.peek(T.ANA_SQ_OPEN, 1)[0]
                w = r.peek(fs + O_WATCH_DB, 2)
                fl = r.peek(fs + O_LAST_FLOOR, 1)[0]
                if w[0]:
                    dbs.append(w[0]); fls.append(fl)
                    r.poke(fs + O_WATCH_DB, b"\0")
                time.sleep(0.03)
            if tx:
                tx.terminate(); tx.wait(); cur[0] = None
            fl = int(np.median(fls)) if fls else 0
            row = (("off" if att is None else "-%d dB" % att), len(dbs), int(np.median(dbs)) if dbs else 0,
                   (min(dbs) if dbs else 0), (max(dbs) if dbs else 0), fl, opened, at_chan)
            rows.append(row)
            print("%-7s probes %2d  dB med %3d min %3d max %3d  floor %3d  -> over floor %+3d   squelch open %3d/%3d samples on chan"
                  % (row[0], row[1], row[2], row[3], row[4], row[5], row[2] - row[5] if row[2] else 0, row[6], row[7]), flush=True)
            time.sleep(a.gap)
    finally:
        if cur[0]:
            cur[0].terminate(); cur[0].wait()
        if os.path.exists(iq):
            os.remove(iq)
        r.poke(fs + O_MARGIN, b"\6")
        r.poke(fs + O_WATCH_IDX, b"\xff")
        T.set_scan(r, key, False)


if __name__ == "__main__":
    main()
