#!/usr/bin/env python3
"""aissweep.py : score AT1846S register settings by AIS bit errors off the air. TRANSMITS (HackRF).

  aissweep.py --call N0CALL sweep              all 512 combinations of the 0x58 filter bits
  aissweep.py --call N0CALL top FILE.json      re-test the sweep's best against 80e5, many bursts
  aissweep.py --call N0CALL set 58=bcfd 58=80e5,15=1f00 ...   chosen register sets, many bursts

Needs numpy and pyserial. The HackRF sends one known packet every 40 ms on 145.650, in runs of about
two minutes that each end with the callsign in Morse. Every setting is applied on top of aisprobe's
"dmragc" set and in 25 kHz. Score = bit errors after a 33-tap equaliser trained on half the bursts and tested on
the other half (and the reverse). Raw snapshots and results: out/aissweep/.
"""
import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

import numpy as np

import ais
import aiscap
import aisprobe
import aistx
from radio import Radio

FREQ, ERROR = 145.650, -750
OUT = Path(__file__).resolve().parent.parent / "out" / "aissweep"
MSG = aisprobe.MSG_N
REF = np.array(ais.shape(ais.line_symbols(MSG), aiscap.RATE))
BITS = (13, 12, 11, 7, 6, 5, 4, 3, 0)          # documented 0x58 switches
NAMES = {13: "rssi_lp", 12: "vox_lp", 11: "vox_hp", 7: "deemph", 6: "voice_hp", 5: "voice_lp",
         4: "ctcss_lp", 3: "ctcss_hp", 0: "ctcss_bw250"}
T = 16


def bursts(snaps):
    """[(signal, reference, offset into reference)] for every whole burst found."""
    tpl = REF[60:900] - REF[60:900].mean()
    n, out = len(tpl), []
    for x in snaps:
        num = np.correlate(x, tpl, "valid")
        c1 = np.concatenate([[0], np.cumsum(x)])
        c2 = np.concatenate([[0], np.cumsum(x * x)])
        var = np.maximum(c2[n:] - c2[:-n] - (c1[n:] - c1[:-n]) ** 2 / n, 1e-9)
        c = num / np.sqrt(var) / np.linalg.norm(tpl)
        x = x - np.convolve(x, np.ones(96) / 96, "same")
        free = np.abs(c)
        while free.max() > 0.3:
            i = int(np.argmax(free))
            start = i - 60
            free[max(0, i - 900):i + 900] = 0
            if start >= 0 and start + len(REF) <= len(x):
                out.append((x[start:start + len(REF)], REF * np.sign(c[i])))
    return out


def design(y):
    p = np.pad(y, T)
    return np.stack([p[j:j + len(y)] for j in range(2 * T + 1)] + [np.ones(len(y))], 1)


def score(snaps):
    """(bit error %, bursts, raw error %)"""
    b = bursts(snaps)
    if len(b) < 4:
        return 50.0, len(b), 50.0
    k = np.arange(2, len(REF), 4)
    k = k[np.abs(REF[k]) > 0.3]
    X = [design(y) for y, _ in b]
    err = n = raw = 0
    for half in (0, 1):
        A = np.vstack([X[i][20:] for i in range(len(b)) if i % 2 == half])
        t = np.concatenate([b[i][1][20:] for i in range(len(b)) if i % 2 == half])
        w = np.linalg.solve(A.T @ A + 0.05 * np.eye(A.shape[1]), A.T @ t)
        for i in range(len(b)):
            if i % 2 != half:
                err += (((X[i] @ w)[k] > 0) != (b[i][1][k] > 0)).sum()
                n += len(k)
    for y, ref in b:
        raw += ((y[k] > 0) != (ref[k] > 0)).sum()
    return 100 * err / n, len(b), 100 * raw / n


def make_iq(path, seconds, call):
    off = aistx.LO_OFFSET + ERROR
    burst = aistx.burst(MSG, off)
    cycle = bytearray(2 * int(0.04 * aistx.FS))
    cycle[0:len(burst)] = burst
    with open(path, "wb") as f:
        for _ in range(int(seconds / 0.04)):
            f.write(cycle)
        f.write(aistx.morse("DE " + call, off))


class Rig:
    def __init__(self, call, gain):
        self.call, self.gain = call.upper(), gain
        self.r = Radio()
        self.c = aiscap.Cap(self.r)
        r, c = self.r, self.c
        assert not r.peek(aiscap.SCREEN_ID, 1)[0] and not r.peek(aiscap.RF_TX_ACTIVE, 1)[0], "radio not idle"
        assert c.u32(aiscap.RX_FREQ_A) == round(FREQ * 1e5), "main side isn't on %.3f" % FREQ
        assert not c.u32(aiscap.PRIO_TBL + 4 * aiscap.SCOPE_PRIO), "scope was opened: restart the radio"
        m = r.mods()
        self.buf, length = (m["scope"]["ram"], m["scope"]["ram_len"]) if "scope" in m else aiscap.FREE_RAM
        self.n = length // 2
        self.tx = None

    def __enter__(self):
        r, c = self.r, self.c
        self.apb2 = c.u32(aiscap.RCC_APB2ENR)
        self.saved = {o: r.peek(aiscap.SETTINGS + o, 1) for o in (0x0B, 0x2D)}
        for o in self.saved:
            r.poke(aiscap.SETTINGS + o, b"\0", any_addr=True)
        c.retune()
        base = {k: c.chip("at1846_read_reg", k) for k in (0x30, 0x44, 0x58)}
        self.common = aisprobe.sets(base)["dmragc"] | aisprobe.WIDE
        self.touched = {k: c.chip("at1846_read_reg", k) for k in set(self.common) | {0x0A, 0x15}}
        c.w32(aiscap.RCC_APB2ENR, self.apb2 | (1 << 11))
        return self

    def __exit__(self, *exc):
        r, c = self.r, self.c
        if self.tx and self.tx.poll() is None:
            print("waiting for the transmission to finish (Morse ID)", flush=True)
            self.tx.wait()
        c.w32(aiscap.TIM1, 0)
        c.w32(aiscap.TIM1 + 0x0C, 0)
        c.w32(aiscap.DMA1_CH5, 0)
        c.w32(aiscap.RCC_APB2ENR, self.apb2)
        for k, v in self.touched.items():
            c.chip("at1846_write_reg", k, v)
        for o, v in self.saved.items():
            r.poke(aiscap.SETTINGS + o, v, any_addr=True)
        c.retune()
        print("radio restored", flush=True)

    def apply(self, regs):
        for k, v in regs.items():
            if k == 0x30:                       # bandwidth bits take effect on an RX restart
                self.c.chip("at1846_write_reg", k, v & ~0x20)
            self.c.chip("at1846_write_reg", k, v)

    def take(self, regs, count):
        self.apply(regs)
        time.sleep(0.03)
        return [(np.array(self.c.snapshot(self.buf, self.n), float) - 2048) / 2048 for _ in range(count)]

    def transmit(self, seconds):
        if self.tx:
            self.tx.wait()
        iq = OUT / "sweep.iq"
        if getattr(self, "made", None) != seconds:
            make_iq(iq, seconds, self.call)
            self.made = seconds
        self.apply(self.common)
        self.tx = subprocess.Popen(
            ["hackrf_transfer", "-t", str(iq), "-f", str(round(FREQ * 1e6) - aistx.LO_OFFSET), "-s",
             str(aistx.FS), "-a", "0", "-x", str(self.gain)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        print("TRANSMITTING on %.3f MHz, %d s + ID, gain %d" % (FREQ, seconds, self.gain), flush=True)
        time.sleep(1.5)


def label(regs):
    v = regs.get(0x58)
    s = ",".join("%02x=%04x" % kv for kv in sorted(regs.items()))
    return s + (" (bypass: %s)" % " ".join(NAMES[b] for b in BITS if v >> b & 1) if v is not None else "")


def sweep(rig, stamp):
    fixed = 0x80E5 & ~sum(1 << b for b in BITS)
    values = [fixed | sum(1 << b for j, b in enumerate(BITS) if i >> j & 1) for i in range(512)]
    res, raw = {}, {}
    for chunk in range(0, 512, 128):
        rig.transmit(140)
        t0 = time.monotonic()
        for i, v in enumerate(values[chunk:chunk + 128]):
            if time.monotonic() - t0 > 136 or rig.tx.poll() is not None:
                rig.transmit(140)
                t0 = time.monotonic()
            snaps = rig.take({0x58: v}, 4)
            raw["%04x" % v] = np.array(snaps)
            res["%04x" % v] = score(snaps)
        best = min(res, key=lambda k: res[k][0])
        print("%d/512 done; best so far 58=%s %.1f%% (80e5: %s)" %
              (chunk + 128, best, res[best][0], "%.1f%%" % res["80e5"][0] if "80e5" in res else "not yet"), flush=True)
        (OUT / (stamp + "-sweep.json")).write_text(json.dumps(res))
        np.savez_compressed(OUT / (stamp + "-raw%d.npz" % chunk), **raw)
        raw = {}


def compare(rig, sets_, stamp, rounds=6, per=8):
    """Interleave the settings over several rounds so drift hits all of them alike."""
    snaps = [[] for _ in sets_]
    need = rounds * len(sets_) * (per * 0.2 + 0.3)
    rig.transmit(min(140, int(need) + 5))
    t0 = time.monotonic()
    for _ in range(rounds):
        for i, regs in enumerate(sets_):
            if time.monotonic() - t0 > rig.made - 4:
                rig.transmit(rig.made)
                t0 = time.monotonic()
            rig.apply(rig.common)
            rig.apply(rig.touched_only(regs))
            snaps[i] += rig.take(regs, per)
    np.savez_compressed(OUT / (stamp + "-compare.npz"), *[np.array(s) for s in snaps])
    res = sorted(((*score(s), label(regs)) for s, regs in zip(snaps, sets_)))
    for e, n, r, name in res:
        print("errors %5.2f%%  raw %5.1f%%  bursts %3d  %s" % (e, r, n, name), flush=True)
    (OUT / (stamp + "-compare.json")).write_text(json.dumps(res, indent=1))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--call", required=True)
    ap.add_argument("--gain", type=int, default=10)
    ap.add_argument("mode", choices=("sweep", "top", "set"))
    ap.add_argument("args", nargs="*")
    a = ap.parse_args()
    if not 0 <= a.gain <= 30:
        ap.error("--gain 0..30")
    OUT.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    with Rig(a.call, a.gain) as rig:
        # registers a tested set changes beyond the common ones are put back before the next set
        rig.touched_only = lambda regs: {k: v for k, v in rig.touched.items() if k not in rig.common and k not in regs}
        if a.mode == "sweep":
            sweep(rig, stamp)
        elif a.mode == "top":
            res = json.loads(Path(a.args[0]).read_text())
            best = sorted(res, key=lambda k: res[k][0])[:11]
            compare(rig, [{0x58: int(v, 16)} for v in dict.fromkeys(["80e5"] + best)], stamp)
        else:
            sets_ = [{int(k, 16): int(v, 16) for k, v in (p.split("=") for p in s.split(","))} for s in a.args]
            for s in sets_:
                for k in s:
                    rig.touched.setdefault(k, rig.c.chip("at1846_read_reg", k))
            compare(rig, sets_, stamp)
    (OUT / "sweep.iq").unlink(missing_ok=True)


if __name__ == "__main__":
    sys.exit(main())
