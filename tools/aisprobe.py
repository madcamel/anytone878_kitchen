#!/usr/bin/env python3
"""aisprobe.py : which AT1846S settings let 9600 GMSK through to PC0? (HackRF + radio, TRANSMITS)

  aisprobe.py --call N0CALL [--gain 30] [--only base,agc] [--snaps 20]

The HackRF alternates two known packets on 145.650: N (normal AIS burst) and L (same, after a 20 ms
lead-in that real ships don't send). For each register set the radio records --snaps snapshots
(aiscap: PC0 at 38.4 kHz) and the decodes of N and L are counted, so "L decodes, N doesn't" means the
start of the burst is what is lost. Registers are restored after each set; the run ends with the
callsign in Morse. Recordings: out/aisprobe/<time>/<set>-NN.wav.
"""
import argparse
import struct
import subprocess
import time
import wave
from pathlib import Path

import ais
import aiscap
import aistx
from radio import Radio

FREQ = 145.650
OUT = Path(__file__).resolve().parent.parent / "out" / "aisprobe"
MSG_N = ais.msg_position_a(100000001, 0.50, 0.50, 12.3, 87.0, 90)
MSG_L = ais.msg_position_a(100000002, 0.52, 0.53, 8.0, 180.0, 180)

FLAT = {0x58: 0x80E5}
WIDE = {0x30: 0x7026, 0x0A: 0x43A0, 0x15: 0x1F00}   # 25 kHz channel filter (stock is 12.5: 4026/4380/1100)
AGC = {0x32: 0x44D5, 0x33: 0x44DD, 0x34: 0x2392}
DMR = dict(AGC)
DMR.update({0x0A: 0x4381, 0x15: 0x1100, 0x35: 0x50A9, 0x36: 0x50A9, 0x3C: 0x1A32, 0x41: 0x4006, 0x3A: 0x40C3,
            0x3F: 0x28D0, 0x48: 0x203E, 0x50: 0x010B, 0x56: 0x0B02, 0x60: 0x101E})


def sets(base):
    """name -> {reg: value} on top of the stock profile; some are derived from the current values."""
    r30, r44 = base[0x30], base[0x44]
    s = {"base": {}, "agc33": {0x33: 0x44DD}, "agcdmr": AGC, "dmr": DMR,
         "dmragc": {k: v for k, v in DMR.items() if k not in (0x0A, 0x15)},
         "nomute": {0x30: r30 & ~0x0080}, "nosq": {0x30: r30 & ~0x0888},
         "vol-": {0x44: (r44 & ~0x000F) | ((r44 & 0x000F) // 2)},
         "dac-": {0x44: (r44 & ~0x00F0) | (((r44 >> 4 & 0xF) // 2) << 4)},
         "dmr+vol": dict(DMR, **{}), "dmr+nosq": dict(DMR)}
    s["dmr+vol"][0x44] = s["vol-"][0x44]
    s["dmr+nosq"][0x30] = s["nosq"][0x30]
    s["dmragc+all"] = dict(s["dmragc"], **{}) | {0x58: 0xBCFD}      # every filter bypass bit
    return {k: FLAT | v for k, v in s.items()}


def make_iq(path, seconds, call, error=0):
    """150 ms cycle: N at 0, L at 60 ms; then the Morse ID. error: deliberate frequency error, Hz."""
    off = aistx.LO_OFFSET + error
    lead = [1, 1, -1, -1] * 48                               # 20 ms of training pattern
    n = aistx.burst(MSG_N, off)
    freqs = [aistx.DEV * v for v in ais.shape(lead + ais.line_symbols(MSG_L), aistx.ENV_FS)]
    long = aistx.fm(freqs, aistx.FS / aistx.ENV_FS, off)
    cycle = bytearray(2 * int(0.15 * aistx.FS))
    cycle[0:len(n)] = n
    at = 2 * int(0.06 * aistx.FS)
    cycle[at:at + len(long)] = long
    with open(path, "wb") as f:
        for _ in range(int(seconds / 0.15)):
            f.write(cycle)
        f.write(aistx.morse("DE " + call, off))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--call", required=True)
    ap.add_argument("--gain", type=int, default=30)
    ap.add_argument("--only", help="comma-separated set names")
    ap.add_argument("--snaps", type=int, default=20)
    ap.add_argument("--error", type=int, default=0, help="deliberate TX frequency error, Hz")
    a = ap.parse_args()
    if not 0 <= a.gain <= 40:
        ap.error("--gain 0..40")
    r = Radio()
    c = aiscap.Cap(r)
    want = round(FREQ * 1e5)
    assert not r.peek(aiscap.SCREEN_ID, 1)[0] and not r.peek(aiscap.RF_TX_ACTIVE, 1)[0], "radio not idle"
    assert c.u32(aiscap.RX_FREQ_A) == want, "main side isn't on %.3f" % FREQ
    assert not c.u32(aiscap.PRIO_TBL + 4 * aiscap.SCOPE_PRIO), "scope was opened: restart the radio"
    m = r.mods()
    buf, length = (m["scope"]["ram"], m["scope"]["ram_len"]) if "scope" in m else aiscap.FREE_RAM
    n = length // 2
    out = OUT / time.strftime("%Y%m%d-%H%M%S")
    out.mkdir(parents=True)
    saved_apb2 = c.u32(aiscap.RCC_APB2ENR)
    saved = {o: r.peek(aiscap.SETTINGS + o, 1) for o in (0x0B, 0x2D)}
    tx = None
    try:
        for o in saved:
            r.poke(aiscap.SETTINGS + o, b"\0", any_addr=True)
        c.retune()
        assert c.u32(aiscap.RX_FREQ) == want, "retune went elsewhere"
        regs = (0x0A, 0x15, 0x30, 0x32, 0x33, 0x34, 0x35, 0x36, 0x3A, 0x3C, 0x3F, 0x41, 0x44, 0x48, 0x50, 0x56,
                0x58, 0x60)
        base = {k: c.chip("at1846_read_reg", k) for k in regs}
        print("stock: " + " ".join("%02x=%04x" % kv for kv in base.items()), flush=True)
        todo = sets(base)
        if a.only:
            todo = {k: todo[k] for k in a.only.split(",")}
        seconds = int(len(todo) * (a.snaps * 0.2 + 1.5)) + 5
        assert seconds <= 120, "%d s is too long for one transmission: fewer --snaps or sets" % seconds
        iq = OUT / "probe.iq"
        make_iq(iq, seconds, a.call.upper(), a.error)
        c.w32(aiscap.RCC_APB2ENR, saved_apb2 | (1 << 11))
        tx = subprocess.Popen(["hackrf_transfer", "-t", str(iq), "-f", str(round(FREQ * 1e6) - aistx.LO_OFFSET),
                               "-s", str(aistx.FS), "-a", "0", "-x", str(a.gain)],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        print("TRANSMITTING on %.3f MHz, about %d s, gain %d" % (FREQ, seconds, a.gain), flush=True)
        time.sleep(1.5)
        for name, vals in todo.items():
            for k, v in vals.items():
                c.chip("at1846_write_reg", k, v)
            time.sleep(0.2)
            got = {MSG_N: 0, MSG_L: 0}
            levels, rssi = [], []
            for i in range(a.snaps):
                s = c.snapshot(buf, n)
                rssi.append(c.chip("at1846_read_reg", 0x1B) >> 8)
                with wave.open(str(out / ("%s-%02d.wav" % (name, i))), "wb") as w:
                    w.setnchannels(1)
                    w.setsampwidth(2)
                    w.setframerate(aiscap.RATE)
                    w.writeframes(struct.pack("<%dh" % n, *((v - 2048) * 16 for v in s)))
                for f in ais.demodulate([(v - 2048) / 2048 for v in s], aiscap.RATE):
                    if f in got:
                        got[f] += 1
                levels.append(sum(v in (0, 4095) for v in s) / n)
            kept = all(c.chip("at1846_read_reg", k) == v for k, v in vals.items() if k != 0x30)
            print("%-9s N %2d  L %2d  (of %d)  rssi max %d  clipped %.1f%%%s" %
                  (name, got[MSG_N], got[MSG_L], a.snaps, max(rssi), 100 * sum(levels) / len(levels),
                   "" if kept else "  (registers were overwritten)"), flush=True)
            for k in vals:
                c.chip("at1846_write_reg", k, base[k])
        tx.wait(timeout=seconds + 30)
    finally:
        if tx and tx.poll() is None:
            print("waiting for the transmission to finish (Morse ID)", flush=True)
            tx.wait()
        c.w32(aiscap.TIM1, 0)
        c.w32(aiscap.TIM1 + 0x0C, 0)
        c.w32(aiscap.DMA1_CH5, 0)
        c.w32(aiscap.RCC_APB2ENR, saved_apb2)
        for o, v in saved.items():
            r.poke(aiscap.SETTINGS + o, v, any_addr=True)
        c.retune()
        print("radio restored; recordings in %s" % out)


if __name__ == "__main__":
    main()
