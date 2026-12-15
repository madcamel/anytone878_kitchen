#!/usr/bin/env python3
"""aisrx.py : continuous AIS receiver for PC0 audio, integer arithmetic: the model for the `ais` mod.

  aisrx.py FILE.wav|FILE.npz...    decode recordings (12-bit PC0 at 38.4 kHz; aiscap / aissweep output)

Per sample: DC removal (value 48 samples ago minus the mean of the last 96) -> 33-tap equaliser
(tools/ais_eq25k.json) -> sign = line level, magnitude = confidence. Sample n feeds phase n%4; each
phase runs its own HDLC deframer, so there is no bit-clock loop. A frame that fails the FCS is
repaired by flipping up to 2 of its weakest levels, if it looks like signal rather than noise.
"""
import itertools
import json
import sys
from pathlib import Path

import ais
from afsk1200 import crc16_x25

EQ = json.loads((Path(__file__).with_name("ais_eq25k.json")).read_text())["w"]
SHIFT = 12
WQ = [round(v * (1 << SHIFT)) for v in EQ[:33]]
BIAS = round(EQ[33] * (1 << SHIFT) * 2048 * 96 / 16)
NWEAK = 20
MIN_LEVELS, MAX_LEVELS = 176, 496
QUALITY = 195                       # /256: (mean |a|)^2 / mean a^2; noise ~163, bursts >= 200
FRAME_BYTES = (22, 23, 41, 55)      # message + FCS: type 24A, position reports / 24B, type 19, type 5


def unframe(levels, prev):
    """Levels between two flags (closing flag included) -> message bytes if length and FCS are right."""
    out = bytearray()
    ones = byte = nbits = 0
    for lv in levels[:-8]:
        b = int(lv == prev)
        prev = lv
        if b:
            ones += 1
            if ones > 6:
                return None
        else:
            stuffed, ones = ones == 5, 0
            if stuffed:
                continue
        byte |= b << nbits
        nbits += 1
        if nbits == 8:
            out.append(byte)
            byte = nbits = 0
    if nbits or len(out) not in FRAME_BYTES or crc16_x25(out[:-2]) != out[-2] | out[-1] << 8:
        return None
    msg = bytes(out[:-2])
    ty = msg[0] >> 2
    ok = {22: (24,), 23: (1, 2, 3, 18, 24), 41: (19,), 55: (5,)}[len(out)]
    return msg if ty in ok else None


def repair(levels, prev, weak, flips=2):
    cand = [p for _, p in weak if p < len(levels) - 8]
    for k in range(1, flips + 1):
        for combo in itertools.combinations(cand[:16], k):
            t = list(levels)
            for p in combo:
                t[p] ^= 1
            m = unframe(t, prev)
            if m:
                return m
    return None


class Phase:
    def __init__(self):
        self.reg = self.last = 0
        self.open = False

    def start(self, level):
        self.open = True
        self.levels, self.weak, self.first = [], [], level
        self.sa = self.sq = 0

    def bit(self, level, mag, stats):
        self.reg = (self.reg << 1 | (level == self.last)) & 0xFF
        self.last = level
        if self.open:
            pos = len(self.levels)
            self.levels.append(level)
            self.sa += mag
            self.sq += mag * mag
            m8 = min(mag >> 3, 255)
            if len(self.weak) < NWEAK:
                self.weak.append((m8, pos))
            else:
                worst = max(range(NWEAK), key=lambda i: self.weak[i][0])
                if m8 < self.weak[worst][0]:
                    self.weak[worst] = (m8, pos)
        got = None
        if self.reg == 0x7E:
            if (self.open and MIN_LEVELS <= len(self.levels) <= MAX_LEVELS
                    and self.sa * self.sa * 256 >= QUALITY * len(self.levels) * self.sq):
                got = unframe(self.levels, self.first)
                if got:
                    stats["plain"] += 1
                else:
                    stats["tried"] += 1
                    got = repair(self.levels, self.first, sorted(self.weak))
                    if got:
                        stats["repaired"] += 1
            self.start(level)
        elif self.open and len(self.levels) > MAX_LEVELS:
            self.open = False
        return got


class Receiver:
    def __init__(self):
        self.ring = [2048] * 96
        self.sum = 2048 * 96
        self.line = [0] * 33
        self.n = 0
        self.phases = [Phase() for _ in range(4)]
        self.recent = {}
        self.stats = dict(plain=0, tried=0, repaired=0)

    def sample(self, x):
        """One 12-bit ADC sample -> message bytes or None."""
        i = self.n % 96
        self.sum += x - self.ring[i]
        self.ring[i] = x
        v = (self.ring[(self.n - 48) % 96] * 96 - self.sum) >> 4
        self.line = self.line[1:] + [v]
        acc = BIAS + sum(w * y for w, y in zip(WQ, self.line))
        got = self.phases[self.n % 4].bit(int(acc > 0), min(abs(acc) >> 16, 2047), self.stats)
        self.n += 1
        if got:
            if self.n - self.recent.get(got, -10 ** 9) < 1600:
                return None
            self.recent[got] = self.n
        return got


def decode(samples, rx=None):
    rx = rx or Receiver()
    return [m for m in map(rx.sample, samples) if m]


def load(path):
    """-> list of sample blocks, 12-bit ints."""
    if path.endswith(".npz"):
        import numpy as np
        z = np.load(path)
        return [[int(v) for v in (z[k] * 2048 + 2048).round().ravel()] for k in z.files]
    samples, fs = ais.read_wav(path)
    assert fs == 38400, "need 38.4 kHz PC0 audio"
    return [[int(round(v * 2048)) + 2048 for v in samples]]


def main():
    if not sys.argv[1:]:
        sys.exit(__doc__)
    total = dict(plain=0, tried=0, repaired=0)
    for path in sys.argv[1:]:
        blocks, got = load(path), []
        for b in blocks:
            rx = Receiver()
            got.append(decode(b + [b[-1]] * 100, rx))
            for k in total:
                total[k] += rx.stats[k]
        msgs = [m for g in got for m in g]
        print("%s: %d blocks, %d with a frame, %d distinct" % (path, len(blocks), sum(map(bool, got)), len(set(msgs))))
        for m in sorted(set(msgs))[:20]:
            print("   x%-3d %s" % (msgs.count(m), ais.show(ais.parse(m))))
    print(total)


if __name__ == "__main__":
    main()
