#!/usr/bin/env python3
"""hftest.py : stock scan vs fastscan against HackRF ground truth (correctness + speed).

    hftest.py [--band 2m|70cm] [--secs 20] [--gain 40] [--trials A,B,C,D]

One HackRF burst carries several CW carriers at once (one IQ file, all within a 10 MHz span), on known
carrier-squelch channels of a RAM scan list: "above" carriers well over the squelch threshold, "below"
ones under it (levels from sqsweep.py: squelch opens at ~+9 dB over the probe floor, shut at +7). Each
trial runs the stock scan (fastscan disabled) and then fastscan from list index 0:
  - below-only: neither may stop; laps per run = speed;
  - one above carrier among below ones: both must stop on exactly that channel; time-to-stop = speed;
  - marginal (~+9 dB): reported, not judged.
TRANSMITS (HackRF CW, amp off) on ham channels: only with the owner's go-ahead. RAM only on the radio.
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

FS = 10_000_000
SEL_IN_LIST = 0x20000CCB                          # stock: the selected channel is a list member (no 0x32 slot)
RX_FREQ_A = 0x200003C4
FREQ_POS = {}
# BANDS: carrier-squelch channels (codeplug: analog, no RX decode, carrier squelch) >= 100 kHz apart and
# all within the HackRF span, from "bands" in work/fastscan.json (this radio's channels: kept local).
# Leave out channels near the radio's selected channel and live repeaters (real traffic stops both modes).
# "shift" (dB) lowers a band's levels where the same HackRF setting arrives stronger than at the 2 m
# calibration (HackRF/antenna path; check with sqsweep.py: the threshold over the floor is the same).
BANDS = {}
# digital attenuation (dB below full scale per tone) at --gain 40; single-tone calibration on 2 m:
# 0 -> +36 dB over floor, 27 -> +10 (open), 29 -> +9 (open), 30 -> +7 (shut), 33 -> +6, 38 -> +3
ABOVE, MARGINAL, BELOW, FAR_BELOW = 16, 28, 34, 38
BELOW_POS = [1, 4, 7, 10]                         # list positions that carry a below-threshold carrier
TRIALS = {
    "A": ("below only", {}),
    "B": ("above at pos 11", {11: ABOVE}),
    "C": ("above at pos 2", {2: ABOVE}),
    "D": ("marginal at pos 8", {8: MARGINAL}),
}


def iq_file(path, tones, lo):
    n = FS // 100                                 # 10 ms (whole cycles of every tone on a 100 Hz grid)
    t = np.arange(n) / FS
    z = np.zeros(n, complex)
    for mhz, att in tones:
        z += 127 * 10 ** (-att / 20) * np.exp(2j * np.pi * (mhz * 1e6 - lo) * t)
    peak = np.abs(z).max()
    assert peak <= 127, "tones sum over full scale (%.0f)" % peak
    iq = np.empty(2 * n, np.int8)
    iq[0::2] = np.round(z.real).astype(np.int8)
    iq[1::2] = np.round(z.imag).astype(np.int8)
    iq.tofile(path)


def run_mode(r, fs, key, chans, enabled, secs, tx_on):
    """fresh scan from index 0 on the test list, carriers switched on only then (the scan key starts on
    the radio's real list, which may hold a test channel); until the squelch holds open or secs pass"""
    T.set_scan(r, key, True)
    r.poke(fs + T.O_ENABLED, bytes([enabled]))
    r.poke(T.SCAN_LIST, struct.pack("<50H", *(chans + [0xFFFF] * (50 - len(chans)))))
    r.poke(T.SCAN_COUNT, bytes([len(chans)]))
    r.poke(T.SCAN_IDX, b"\0")
    r.poke(SEL_IN_LIST, b"\1")                    # no selected-channel slot: the radio's own channel (a live
                                                  # repeater) is never visited, so only test carriers can stop it
    tx = tx_on()                                  # t0 includes the HackRF start-up: the same in both modes
    t0, lastl, wraps, held, stop, held_f = time.time(), None, 0, 0, None, 0
    while time.time() - t0 < secs:
        idx = r.peek(T.SCAN_IDX, 1)[0]
        sq = r.peek(T.ANA_SQ_OPEN, 1)[0]
        if idx != 0x32:
            if lastl is not None and idx < lastl:
                wraps += 1
            lastl = idx
        f = struct.unpack("<I", r.peek(RX_FREQ_A, 4))[0]
        held = held + 1 if sq and f == held_f else (1 if sq else 0)
        held_f = f
        if held >= 10:                            # ~0.5 s of open squelch on one frequency: a stop
            stop = (FREQ_POS.get(f, -1), time.time() - t0 - 0.5, f)
            break
        time.sleep(0.05)
    el = time.time() - t0
    tx.terminate(); tx.wait()
    T.set_scan(r, key, False)
    time.sleep(1.0)
    return stop, wraps, el


def main():
    ap = argparse.ArgumentParser()
    BANDS.update(T.local("bands"))
    ap.add_argument("--band", default="2m", choices=BANDS)
    ap.add_argument("--secs", type=float, default=20)
    ap.add_argument("--gain", type=int, default=40)
    ap.add_argument("--trials", default="A,B,C,D")
    ap.add_argument("--tmp", default=os.path.expanduser("~/.tmp/claude"))
    a = ap.parse_args()
    B = BANDS[a.band]
    chans = [c for c, _ in B["chans"]]
    FREQ_POS.update({int(round(m * 1e5)): p for p, (_, m) in enumerate(B["chans"])})
    os.makedirs(a.tmp, mode=0o700, exist_ok=True)
    iq = os.path.join(a.tmp, "hftest_%d.iq" % os.getpid())
    r = Radio()
    fs = r.mods()["fastscan"]["ram"]
    key = T.scan_key(r)
    cur, fails = [None], 0
    try:
        for name in a.trials.split(","):
            desc, extra = TRIALS[name]
            lv = {p: (BELOW if k % 2 == 0 else FAR_BELOW) for k, p in enumerate(BELOW_POS)}
            lv.update(extra)
            tones = [(B["chans"][p][1], att + B.get("shift", 0)) for p, att in lv.items()]
            iq_file(iq, tones, B["lo"])

            def tx_on():
                cur[0] = subprocess.Popen(["hackrf_transfer", "-t", iq, "-f", str(B["lo"]), "-s", str(FS),
                                           "-x", str(a.gain), "-a", "0", "-R"],
                                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return cur[0]
            want = [p for p, att in lv.items() if att <= ABOVE]
            res = {}
            for mode, en in (("stock", 0), ("fast", 1)):
                st0 = struct.unpack("<7I", r.peek(fs + T.O_STATS, 28))
                stop, wraps, el = run_mode(r, fs, key, chans, en, a.secs, tx_on)
                cur[0] = None
                st1 = struct.unpack("<7I", r.peek(fs + T.O_STATS, 28))
                d = dict(zip(T.STATS, (x - y for x, y in zip(st1, st0))))
                res[mode] = (stop, wraps, el, d)
                where = "none" if not stop else ("ch %s (pos %d) after %.1f s" % (
                    chans[stop[0]], stop[0], stop[1]) if stop[0] >= 0 else "%.4f MHz (not a test channel)" % (stop[2] / 1e5))
                print("%s %-18s %-5s stop: %-28s laps %2d in %4.1f s   %s" % (
                    name, desc, mode, where, wraps, el,
                    "hot %d skipped %d" % (d["hot"], d["skipped"]) if en else ""), flush=True)
            if name != "D":
                for mode in ("stock", "fast"):
                    stop = res[mode][0]
                    got = [stop[0]] if stop else []
                    if got != want:
                        fails += 1
                        print("   FAIL %s: stopped at %s, ground truth %s" % (mode, got, want))
    finally:
        if cur[0]:
            cur[0].terminate(); cur[0].wait()
        if os.path.exists(iq):
            os.remove(iq)
        r.poke(fs + T.O_ENABLED, b"\1")
        if r.peek(T.SCAN_MODE, 1)[0]:
            T.set_scan(r, key, False)
    print("FAILURES: %d" % fails if fails else "all judged trials match ground truth")


if __name__ == "__main__":
    main()
