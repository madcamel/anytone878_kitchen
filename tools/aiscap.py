#!/usr/bin/env python3
"""aiscap.py : record the radio's RX audio (PC0) at 38.4 kHz over the debug channel, no flashing.

  aiscap.py --expect 145.650 [--seconds 70] [--narrow]

TIM1 (unused by the firmware) paces DMA1 ch5 to copy the ADC's PC0 sample into RAM, one ~99 ms
snapshot at a time; each is read back, saved as WAV under out/aiscap/ and run through tools/ais.py.
The AT1846S audio filters are bypassed (reg 0x58 = 0x80E5, as the stock DMR profile does) unless
--narrow. Dual watch and power save are paused (RAM only); everything is restored on exit.
Receive only. The buffer is the scope mod's RAM: refuses if the scope has been opened since boot.
"""
import argparse
import struct
import sys
import time
import wave
from pathlib import Path

import ais
from radio import Radio

RATE = 38400
TIM1, DMA1_CH5, RCC_APB2ENR = 0x40012C00, 0x40020058, 0x40021018
PC0 = 0x20001048                            # adc_pc0_rx_audio
SETTINGS = 0x20007FF8                       # radio_settings: +0x0B power save, +0x2D dual watch
RX_FREQ, RX_FREQ_A = 0x200003C0, 0x200003C4
SCREEN_ID, RF_TX_ACTIVE = 0x20000951, 0x200001B1
BUS_SEM, PRIO_TBL = 0x20000C10, 0x20013930
SCOPE_PRIO = 15
FREE_RAM = (0x20016160, 7600)               # used when the image has no scope mod
RAM_END = 0x20017F00


def buffer_for(mods):
    """(address, bytes) of scratch RAM no mod of the running image owns (or the unopened scope's)."""
    if "scope" in mods:
        return mods["scope"]["ram"], mods["scope"]["ram_len"]
    lo = max([FREE_RAM[0]] + [(m["ram"] + m["ram_len"] + 7) & ~7 for m in mods.values() if m["ram_len"] > 64])
    return lo, min(FREE_RAM[1], (RAM_END - lo) & ~1)
OUT = Path(__file__).resolve().parent.parent / "out" / "aiscap"


def names():
    path = Path(__file__).resolve().parent.parent / "annotations" / "names.txt"
    return {n: int(a, 16) for a, n in (line.split()[:2] for line in path.read_text().splitlines() if line.strip())}


class Cap:
    def __init__(self, r):
        self.r, self.f = r, names()

    def u32(self, a):
        return struct.unpack("<I", self.r.peek(a, 4))[0]

    def w32(self, a, v):
        self.r.poke(a, struct.pack("<I", v & 0xFFFFFFFF), any_addr=True)

    def call(self, name, *args):
        return self.r.call(self.f[name], *args)[0]

    def chip(self, fn, *args):
        """AT1846S access under the firmware's bus semaphore."""
        sem = self.u32(BUS_SEM)
        for _ in range(100):
            if self.call("OSSemAccept", sem):
                break
            time.sleep(0.01)
        else:
            raise IOError("AT1846S bus busy")
        try:
            return self.call(fn, *args) & 0xFFFF
        finally:
            self.call("OSSemPost", sem)

    def retune(self):
        self.call("sides_reload_freqs")
        self.call("chan_apply")
        self.call("rf_cmd_post", 1)
        time.sleep(0.5)

    def snapshot(self, buf, n):
        w = self.w32
        w(TIM1, 0)
        w(DMA1_CH5, 0)
        w(DMA1_CH5 + 8, PC0)
        w(DMA1_CH5 + 0xC, buf)
        w(DMA1_CH5 + 4, n)
        w(DMA1_CH5, 0x2581)                 # EN, periph->mem, one-shot, MINC, 16/16-bit, priority high
        w(TIM1 + 0x28, 0)
        w(TIM1 + 0x2C, 120_000_000 // RATE - 1)
        w(TIM1 + 0x30, 0)
        w(TIM1 + 0x14, 1)                   # UG
        w(TIM1 + 0x10, 0)
        w(TIM1 + 0x0C, 0x100)               # update DMA request only, no interrupt
        w(TIM1, 1)
        t0 = time.monotonic()
        while self.u32(DMA1_CH5 + 4) & 0xFFFF:
            if time.monotonic() - t0 > 1:
                raise IOError("DMA did not finish")
            time.sleep(0.005)
        w(TIM1, 0)
        raw = b"".join(self.r.peek(buf + i, min(192, 2 * n - i)) for i in range(0, 2 * n, 192))
        return struct.unpack("<%dH" % n, raw)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--expect", type=float, required=True, help="main-side RX frequency in MHz")
    ap.add_argument("--seconds", type=float, default=70)
    ap.add_argument("--narrow", action="store_true", help="leave the stock audio filters in")
    a = ap.parse_args()
    r = Radio()
    c = Cap(r)
    want = round(a.expect * 1e5)
    if r.peek(SCREEN_ID, 1)[0] or r.peek(RF_TX_ACTIVE, 1)[0]:
        sys.exit("radio isn't idle on the standby screen")
    if c.u32(RX_FREQ_A) != want:
        sys.exit("main side is on %.5f MHz, not %.5f" % (c.u32(RX_FREQ_A) / 1e5, a.expect))
    if c.u32(PRIO_TBL + 4 * SCOPE_PRIO):
        sys.exit("the scope was opened since boot (its task lives in the buffer): restart the radio")
    m = r.mods()
    buf, length = buffer_for(m)
    n = length // 2
    saved_apb2 = c.u32(RCC_APB2ENR)
    saved = {off: r.peek(SETTINGS + off, 1) for off in (0x0B, 0x2D)}
    out = OUT / time.strftime("%Y%m%d-%H%M%S")
    out.mkdir(parents=True)
    frames, count, levels = [], 0, []
    try:
        for off in saved:
            r.poke(SETTINGS + off, b"\0", any_addr=True)
        c.retune()
        if c.u32(RX_FREQ) != want:
            raise IOError("retune left the radio on %.5f MHz" % (c.u32(RX_FREQ) / 1e5))
        if not a.narrow:
            c.chip("at1846_write_reg", 0x58, 0x80E5)
        print("reg 0x58 = %04x, %d samples per snapshot, saving to %s" % (c.chip("at1846_read_reg", 0x58), n, out),
              flush=True)
        c.w32(RCC_APB2ENR, saved_apb2 | (1 << 11))
        end = time.monotonic() + a.seconds
        while time.monotonic() < end:
            s = c.snapshot(buf, n)
            rssi = c.chip("at1846_read_reg", 0x1B) >> 8
            levels.append(rssi)
            with wave.open(str(out / ("%04d.wav" % count)), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(RATE)
                w.writeframes(struct.pack("<%dh" % n, *((v - 2048) * 16 for v in s)))
            got = ais.demodulate([(v - 2048) / 2048 for v in s], RATE)
            for f in got:
                msg = ais.parse(f)
                print("%04d rssi %3d  %s" % (count, rssi, ais.show(msg) if msg else f.hex()), flush=True)
            if count % 25 == 0:
                mean = sum(s) / n
                print("%04d rssi %3d  level mean %.0f rms %.0f min %d max %d" %
                      (count, rssi, mean, (sum((v - mean) ** 2 for v in s) / n) ** 0.5, min(s), max(s)), flush=True)
            frames += got
            count += 1
    finally:
        c.w32(TIM1, 0)
        c.w32(TIM1 + 0x0C, 0)
        c.w32(DMA1_CH5, 0)
        c.w32(RCC_APB2ENR, saved_apb2)
        for off, v in saved.items():
            r.poke(SETTINGS + off, v, any_addr=True)
        c.retune()                          # reloads the stock register profile
        if levels:
            q = sorted(levels)
            print("RSSI min %d median %d max %d" % (q[0], q[len(q) // 2], q[-1]))
        print("%d snapshots, %d messages decoded (%d distinct); radio restored" %
              (count, len(frames), len(set(frames))), flush=True)


if __name__ == "__main__":
    main()
