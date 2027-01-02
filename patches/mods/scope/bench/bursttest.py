"""bursttest.py : does the scope catch short transmissions? HackRF bursts of known length, counted by the signal list.

    bursttest.py FREQ_MHZ RANGE ZOOMS LENGTHS SECONDS [--gain 20] [--period 3.1]
    bursttest.py 147.5 VHF 1 0.2,0.5,1.0 22

TRANSMITS (HackRF, amp off): only on a clear ham frequency and with the owner's go-ahead. It listens first and
refuses a busy one. Prints bursts caught (the signal's "heard" count), how far off the listed frequency was, and
what a pass takes. A period that is a multiple of the pass time would always hit or always miss: change it then."""
import argparse
import os
import struct
import tempfile
import time

import numpy as np

import scopeview as V
from kit import hackrf

FS = 2_000_000


class Bursts:
    """one burst of `length` s every `period` s, carrier 300 kHz above the HackRF's own leakage"""
    def __init__(self, mhz, length, period, gain):
        n, m = int(period * FS), int(length * FS)
        q = np.zeros(2 * n, np.int8); z = 120 * np.exp(2j * np.pi * 300e3 * np.arange(m) / FS)
        q[0:2 * m:2], q[1:2 * m:2] = z.real, z.imag
        fd, self.path = tempfile.mkstemp(suffix=".iq", dir=os.path.expanduser("~/.tmp/claude") if os.path.isdir(os.path.expanduser("~/.tmp/claude")) else None)
        os.close(fd); q.tofile(self.path)
        self.mhz, self.gain = mhz, gain

    def __enter__(self):
        self.p = hackrf.tx(self.path, self.mhz * 1e6 - 300e3, self.gain, [self.mhz * 1e6], FS, loop=True)
        time.sleep(1.0)
        assert self.p.poll() is None, "hackrf_transfer stopped"

    def __exit__(self, *a):
        self.p.terminate(); self.p.wait(); os.remove(self.path)


def main():
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("freq", type=float); a.add_argument("range"); a.add_argument("zooms", type=int)
    a.add_argument("lengths"); a.add_argument("seconds", type=float)
    a.add_argument("--gain", type=int, default=20); a.add_argument("--period", type=float, default=3.1)
    a = a.parse_args()
    v = V.View(); f10 = round(a.freq * 1e5)
    near = lambda: [h for h in v.hits() if abs(h["f"] - f10) <= 800]
    v.open()
    try:
        v.range(a.range); v.r.poke(v.S + V.M.O_CURSOR, struct.pack("<I", f10)); time.sleep(.2)
        for _ in range(a.zooms): v.r.key(V.M.P2); time.sleep(.3)
        time.sleep(1); ms, sec = v.rate(4)
        time.sleep(max(0, 2 * sec - 4))
        old = near(); assert not any(h["on"] or h["cnt"] > 1 for h in old), "frequency busy: %s" % old
        print("%s, %d zooms: %.2f ms per step, %.2f s per pass" % (a.range, a.zooms, ms, sec), flush=True)
        for L in map(float, a.lengths.split(",")):
            n0 = sum(h["cnt"] for h in near()); t0 = time.time()
            with Bursts(a.freq, L, a.period, a.gain):
                time.sleep(a.seconds)
            t = time.time() - t0 - 1.0 + .3; time.sleep(max(1, sec)); h = near()
            print("burst %.1f s: heard %d of about %.0f; listed at %s" % (L, sum(x["cnt"] for x in h) - n0, t / a.period,
                  ", ".join("%.4f +%d" % (x["f"] / 1e5, x["peak"]) for x in h) or "-"), flush=True)
    finally:
        v.close()


if __name__ == "__main__":
    main()
