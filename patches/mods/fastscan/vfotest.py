#!/usr/bin/env python3
"""vfotest.py : stock VFO scan vs fastscan against HackRF ground truth (correctness + speed).

    vfotest.py [--lo 144.500 --hi 145.100] [--secs 30] [--gain 40] [--trials A,B,C,D]

Like hftest.py, for the VFO scan: the main side goes to VFO mode (the key with the VFO/MR function, which
stock saves to the settings like any V/M press; switched back at the end), the scan runs over a RAM scan
range in 12.5 kHz steps (radio_settings[8] and the range poked in RAM, restored after), and one HackRF
burst carries CW carriers on that grid, above and below the squelch threshold (levels from sqsweep.py).
  - below-only: neither may stop; passes over the range per run = speed;
  - one above carrier among below ones: both must stop on exactly it; time-to-stop = speed;
  - marginal (~+9 dB): reported, not judged.
TRANSMITS (HackRF CW, amp off) on 2 m ham frequencies: only with the owner's go-ahead.
"""
import argparse
import os
import struct
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "../../../tools"))
import hftest as H  # noqa: E402
import scantest as T  # noqa: E402
from radio import Radio  # noqa: E402

FN_VFO_MR = 8
LONG_KEYS = {0x41: 0x1B, 0x42: 0x1C, 0x43: 0x1D}  # PF1..PF3 long press: settings offset -> key code
STEP_IDX, STEP = 5, 1250                          # radio_settings[8]: 12.5 kHz (10 Hz units)
RANGE_ON, RANGE_HI, RANGE_LO = 0x20000C9E, 0x20000CCC, 0x20000CD0
VFO_A = T.RS + 0x15                               # radio_settings[0x15]: side A in VFO mode
# carrier positions as fractions of the range; below-threshold ones alternate BELOW / FAR_BELOW
BELOW_AT = [0.1, 0.3, 0.5, 0.7, 0.9]
TRIALS = {
    "A": ("below only", {}),
    "B": ("above at 80 %", {0.8: H.ABOVE}),
    "C": ("above at 15 %", {0.15: H.ABOVE}),
    "D": ("marginal at 60 %", {0.6: H.MARGINAL}),
}


def vm_key(r):
    k = r.peek(T.RS + 0x10, 5)
    for off, code in T.KEYS.items():
        if k[off - 0x10] == FN_VFO_MR:
            return code
    k = r.peek(T.RS + 0x41, 3)
    for off, code in LONG_KEYS.items():
        if k[off - 0x41] == FN_VFO_MR:
            return code
    raise SystemExit("no key has the VFO/MR function: assign one (short or long press) in the key settings")


def set_vfo(r, key, on):
    for _ in range(4):
        if bool(r.peek(VFO_A, 1)[0]) == on:
            return
        r.key(key)                                # the first key after idle only wakes the backlight
        time.sleep(0.8)
    raise SystemExit("VFO mode did not switch %s" % ("on" if on else "off"))


def set_scan(r, key, on):
    for _ in range(4):
        if (r.peek(T.SCAN_MODE, 1)[0] != 0) == on:
            return
        r.key(key)
        time.sleep(0.8)
    raise SystemExit("scan did not %s" % ("start" if on else "stop"))


def run_mode(r, fs, key, rng, enabled, secs, tx_on, pos_of):
    set_scan(r, key, True)
    if r.peek(T.SCAN_MODE, 1)[0] != 1:
        raise SystemExit("not a VFO scan (scan_mode %d)" % r.peek(T.SCAN_MODE, 1)[0])
    r.poke(fs + T.O_ENABLED, bytes([enabled]))
    r.poke(RANGE_LO, struct.pack("<I", rng[0])); r.poke(RANGE_HI, struct.pack("<I", rng[1]))
    r.poke(RANGE_ON, b"\1")
    tx = tx_on()
    t0, lastf, wraps, held, stop, held_f = time.time(), None, 0, 0, None, 0
    while time.time() - t0 < secs:
        sq = r.peek(T.ANA_SQ_OPEN, 1)[0]
        f = struct.unpack("<I", r.peek(H.RX_FREQ_A, 4))[0]
        if rng[0] <= f <= rng[1]:
            if lastf is not None and f < lastf - (rng[1] - rng[0]) // 2:
                wraps += 1
            lastf = f
        held = held + 1 if sq and f == held_f else (1 if sq else 0)
        held_f = f
        if held >= 10:
            stop = (pos_of.get(f), time.time() - t0 - 0.5, f)
            break
        time.sleep(0.05)
    el = time.time() - t0
    tx.terminate(); tx.wait()
    set_scan(r, key, False)
    time.sleep(1.0)
    return stop, wraps, el


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--lo", type=float, default=144.500)
    ap.add_argument("--hi", type=float, default=145.100)
    ap.add_argument("--secs", type=float, default=30)
    ap.add_argument("--gain", type=int, default=40)
    ap.add_argument("--trials", default="A,B,C,D")
    ap.add_argument("--tmp", default=os.path.expanduser("~/.tmp/claude"))
    a = ap.parse_args()
    rng = (int(round(a.lo * 1e5)), int(round(a.hi * 1e5)))
    assert (rng[0] - 13600000) % STEP == 0 and (rng[1] - rng[0]) % STEP == 0, "range off the 12.5 kHz grid"
    nsteps = (rng[1] - rng[0]) // STEP

    def grid(fr):                                 # fraction of the range -> grid frequency (10 Hz)
        return rng[0] + int(round(fr * nsteps)) * STEP
    centre = (rng[0] + rng[1]) * 10 // 2
    lo_hz = centre - 5_000_000 if rng[1] - rng[0] < 800_000 else None
    assert lo_hz, "range must fit in the HackRF span (< 8 MHz)"
    os.makedirs(a.tmp, mode=0o700, exist_ok=True)
    iq = os.path.join(a.tmp, "vfotest_%d.iq" % os.getpid())
    r = Radio()
    fs = r.mods()["fastscan"]["ram"]
    skey, vkey = T.scan_key(r), vm_key(r)
    was_vfo, step0 = r.peek(VFO_A, 1)[0], r.peek(T.RS + 8, 1)[0]
    cur, fails = [None], 0
    print("range %.4f-%.4f MHz, %d steps of 12.5 kHz" % (a.lo, a.hi, nsteps + 1), flush=True)
    try:
        set_vfo(r, vkey, True)                    # (stock saves the settings here: before the step poke)
        r.poke(T.RS + 8, bytes([STEP_IDX]))
        for name in a.trials.split(","):
            desc, extra = TRIALS[name]
            lv = {fr: (H.BELOW if k % 2 == 0 else H.FAR_BELOW) for k, fr in enumerate(BELOW_AT)}
            lv.update(extra)
            pos_of = {grid(fr): fr for fr in lv}
            H.iq_file(iq, [(grid(fr) / 1e5, att) for fr, att in lv.items()], lo_hz)

            def tx_on():
                cur[0] = subprocess.Popen(["hackrf_transfer", "-t", iq, "-f", str(lo_hz), "-s", str(H.FS),
                                           "-x", str(a.gain), "-a", "0", "-R"],
                                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return cur[0]
            want = [fr for fr, att in lv.items() if att <= H.ABOVE]
            res = {}
            for mode, en in (("stock", 0), ("fast", 1)):
                st0 = struct.unpack("<7I", r.peek(fs + T.O_STATS, 28))
                stop, wraps, el = run_mode(r, fs, skey, rng, en, a.secs, tx_on, pos_of)
                cur[0] = None
                st1 = struct.unpack("<7I", r.peek(fs + T.O_STATS, 28))
                d = dict(zip(T.STATS, (x - y for x, y in zip(st1, st0))))
                res[mode] = stop
                where = "none" if not stop else "%.4f MHz%s after %.1f s" % (
                    stop[2] / 1e5, "" if stop[0] is not None else " (no test carrier)", stop[1])
                print("%s %-17s %-5s stop: %-34s passes %2d in %4.1f s   %s" % (
                    name, desc, mode, where, wraps, el,
                    "hot %d skipped %d budget %d" % (d["hot"], d["skipped"], d["budget_out"]) if en else ""),
                    flush=True)
            if name != "D":
                for mode in ("stock", "fast"):
                    got = [res[mode][0]] if res[mode] else []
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
            set_scan(r, skey, False)
        r.poke(T.RS + 8, bytes([step0]))          # before the V/M press saves the settings
        set_vfo(r, vkey, bool(was_vfo))
    print("FAILURES: %d" % fails if fails else "all judged trials match ground truth")


if __name__ == "__main__":
    main()
