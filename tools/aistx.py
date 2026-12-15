#!/usr/bin/env python3
"""aistx.py : AIS test transmitter for a HackRF, on an amateur frequency.

  aistx.py --call N0CALL --center LAT,LON            write out/aistx/ais.iq and check it (no RF)
  aistx.py --call N0CALL --center LAT,LON --send     ... then TRANSMIT it once

Made-up ships around --center send position and name reports (types 1, 5, 18, 24), far more often
than real ships would. Station ID: the callsign is in every name/callsign report and the run ends
with it in Morse. The real AIS channels are refused. HackRF at minimum gain, amp off, by default.
"""
import argparse
import math
import os
import random
import subprocess
import sys
from pathlib import Path

import ais

FS = 2000000                    # HackRF minimum
LO_OFFSET = 100000              # tune this far below, to keep the LO leakage off the channel
DEV = 2400                      # GMSK, modulation index 0.5
ENV_FS = 96000                  # rate the frequency waveform is computed at
AMP = 100
OUT = Path(__file__).resolve().parent.parent / "out" / "aistx"
MORSE = {c: m for c, m in zip(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789/",
    ".- -... -.-. -.. . ..-. --. .... .. .--- -.- .-.. -- -. --- .--. --.- .-. ... - ..- ...- .-- -..- "
    "-.-- --.. ----- .---- ..--- ...-- ....- ..... -.... --... ---.. ----. -..-.".split())}
SIN = [round(AMP * math.sin(2 * math.pi * i / 4096)) & 0xFF for i in range(4096)]


def fm(freqs, hold, offset):
    """Frequencies (Hz, each lasting `hold` output samples, fractional) -> int8 IQ bytes."""
    out = bytearray(2 * int(len(freqs) * hold))
    k = 4096 / FS
    phase = 0.0
    n = 0
    for i, f in enumerate(freqs):
        step = (offset + f) * k
        end = int((i + 1) * hold)
        while n < end:
            j = int(phase) & 4095
            out[2 * n] = SIN[(j + 1024) & 4095]
            out[2 * n + 1] = SIN[j]
            phase += step
            n += 1
    return out


def burst(payload, offset):
    return fm([DEV * v for v in ais.shape(ais.line_symbols(payload), ENV_FS)], FS / ENV_FS, offset)


def morse(msg, offset, wpm=20):
    """FM tone-keyed Morse (carrier stays on)."""
    dit = int(1.2 / wpm * 8000)
    keys = [0] * dit * 3
    for ch in msg.upper():
        if ch == " ":
            keys += [0] * dit * 4
            continue
        for e in MORSE[ch]:
            keys += [1] * dit * (3 if e == "-" else 1) + [0] * dit
        keys += [0] * dit * 2
    return fm([3000 * k * math.sin(2 * math.pi * 700 * i / 8000) for i, k in enumerate(keys)], FS / 8000, offset)


class Ship:
    def __init__(self, mmsi, name, cls, rng_km, brg, cog, sog):
        self.mmsi, self.name, self.cls, self.cog, self.sog = mmsi, name, cls, cog, sog
        self.n_km = rng_km * math.cos(math.radians(brg))
        self.e_km = rng_km * math.sin(math.radians(brg))

    def position(self, t, lat0, lon0):
        d = self.sog * 1.852 * t / 3600
        lat = lat0 + (self.n_km + d * math.cos(math.radians(self.cog))) / 111.2
        lon = lon0 + (self.e_km + d * math.sin(math.radians(self.cog))) / (111.2 * math.cos(math.radians(lat0)))
        f = ais.msg_position_a if self.cls == "A" else ais.msg_position_b
        return f(self.mmsi, lat, lon, self.sog, self.cog, round(self.cog), int(t) % 60)


def scenario(call, lat, lon, seconds, every):
    """[(time, message bytes)] sorted by time."""
    ships = [Ship(100000001, "%s ONE" % call, "A", 3.0, 45, 270, 12.3),
             Ship(100000002, "EVERGREEN TEST ACE", "A", 8.0, 180, 0, 22.0),
             Ship(100000003, "ANCHORED TEST", "A", 1.2, 300, 0, 0.0),
             Ship(100000004, "SMALL BOAT", "B", 0.5, 100, 135, 5.5)]
    out = []
    for i, s in enumerate(ships):
        t = 0.3 + i * every / len(ships)
        k = 0
        while t < seconds:
            out.append((t, s.position(t, lat, lon)))
            if k % 5 == 2:                                  # name report now and then
                if s.cls == "A":
                    out.append((t + 0.2, ais.msg_static_a(s.mmsi, s.name, call)))
                else:
                    out.append((t + 0.2, ais.msg_static_b_name(s.mmsi, s.name)))
                    out.append((t + 0.3, ais.msg_static_b_info(s.mmsi, call)))
            t += every
            k += 1
    return sorted(out)


def build(path, sched, call, seconds, offset, jitter_hz):
    rnd = random.Random(1)
    pos = 0
    sent = []
    with open(path, "wb") as f:
        for t, msg in sched:
            at = max(int(t * FS), pos)
            iq = burst(msg, offset + rnd.uniform(-jitter_hz, jitter_hz))
            f.write(bytes(2 * (at - pos)))
            f.write(iq)
            sent.append((at, len(iq) // 2, msg))
            pos = at + len(iq) // 2
        f.write(bytes(2 * max(0, int(seconds * FS) - pos)))
        f.write(morse("DE " + call, offset))


def check(path, sent, offset):
    """Demodulate the bursts from the IQ file with an independent discriminator and compare."""
    dec, rate = 40, FS / 40
    w = 2 * math.pi * offset / FS
    lo = [(math.cos(w * n), -math.sin(w * n)) for n in range(FS // 100)]    # offset is a multiple of 100 Hz
    bad = 0
    with open(path, "rb") as f:
        for at, n, msg in sent:
            f.seek(2 * at)
            raw = memoryview(f.read(2 * n)).cast("b")
            audio, prev = [], complex(1, 0)
            for i in range(0, n - dec, dec):
                acc = 0j
                for j in range(i, i + dec):
                    c, s = lo[(at + j) % len(lo)]
                    acc += complex(raw[2 * j], raw[2 * j + 1]) * complex(c, s)
                audio.append(math.atan2((acc * prev.conjugate()).imag, (acc * prev.conjugate()).real) / math.pi
                             * rate / 2 / DEV)
                prev = acc
            if ais.demodulate(audio + [0.0] * 100, rate) != [msg]:
                bad += 1
    return bad


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--call", required=True, help="your callsign (station ID)")
    ap.add_argument("--center", required=True, help="LAT,LON the ships move around")
    ap.add_argument("--freq", type=float, default=145.650, help="MHz (default %(default)s)")
    ap.add_argument("--seconds", type=int, default=60)
    ap.add_argument("--every", type=float, default=4.0, help="seconds between a ship's positions")
    ap.add_argument("--error", type=int, default=0, help="deliberate frequency error, Hz")
    ap.add_argument("--jitter", type=int, default=0, help="random per-burst frequency error, +/- Hz")
    ap.add_argument("--gain", type=int, default=0, help="HackRF TX VGA, 0-47 dB (amp stays off)")
    ap.add_argument("--send", action="store_true", help="TRANSMIT")
    a = ap.parse_args()
    if not (144.1 <= a.freq <= 147.99 or 420.1 <= a.freq <= 449.9):
        sys.exit("refused: %.3f MHz is not in the 2 m or 70 cm amateur band" % a.freq)
    if not 10 <= a.seconds <= 540:
        sys.exit("--seconds must be 10..540 (the Morse ID ends the run; ID at least every 10 min)")
    if not 0 <= a.gain <= 47:
        sys.exit("--gain must be 0..47")
    call = a.call.upper()
    lat, lon = (float(x) for x in a.center.split(","))
    offset = round((LO_OFFSET + a.error) / 100) * 100
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / "ais.iq"
    sched = scenario(call, lat, lon, a.seconds, a.every)

    rnd = random.Random(1)
    pos, sent = 0, []                       # burst positions, mirrored from build() for the check
    for t, msg in sched:
        at = max(int(t * FS), pos)
        n = int(len(ais.shape(ais.line_symbols(msg), ENV_FS)) * (FS / ENV_FS))
        sent.append((at, n, msg, rnd.uniform(-a.jitter, a.jitter)))
        pos = at + n
    build(path, sched, call, a.seconds, offset, a.jitter)
    probe = sent[::max(1, len(sent) // 8)]
    bad = check(path, [s[:3] for s in probe], offset) if not a.jitter else 0
    if bad:
        sys.exit("self-check failed: %d of %d bursts did not decode" % (bad, len(probe)))
    for t, msg in sched[:8]:
        print("%6.2f s  %s" % (t, ais.show(ais.parse(msg))))
    print("%d bursts, %.0f s + Morse ID, %s (%d MB)%s" %
          (len(sched), a.seconds, path, os.path.getsize(path) >> 20,
           "" if a.jitter else ", %d checked OK" % len(probe)))
    cmd = ["hackrf_transfer", "-t", str(path), "-f", str(round(a.freq * 1e6) - LO_OFFSET), "-s", str(FS),
           "-a", "0", "-x", str(a.gain)]
    if not a.send:
        print("not transmitted; --send would run: " + " ".join(cmd))
        return
    print("TRANSMITTING on %.3f MHz" % a.freq)
    sys.exit(subprocess.call(cmd))


if __name__ == "__main__":
    main()
