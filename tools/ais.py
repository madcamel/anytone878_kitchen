#!/usr/bin/env python3
"""ais.py : reference AIS (ITU-R M.1371: 9600 baud GMSK, HDLC) codec and demodulator.

  ais.py FILE.wav...   decode FM-discriminator audio (8/16-bit WAV, >= 38.4 kHz), one line per message
  ais.py --selftest    encode, modulate (noise, DC offset, inversion, several rates) and decode

Pure Python on purpose, like afsk1200.py: the model for the MCU demodulator. Stages:
  moving average (~half a bit) -> DC estimate (IIR) slicer -> DPLL bit clock -> NRZI -> HDLC -> FCS.
On air each byte of the message goes LSB first; message fields are MSB first within those bytes.
"""
import math
import random
import struct
import sys
import wave

from afsk1200 import crc16_x25

BAUD = 9600
BT = 0.4                    # Gaussian filter of the transmitter
DC_SHIFTS = (6, 7, 8)       # DC estimate time constants (2^n samples at 48 kHz), tried in parallel


# ---------- message fields ----------
def pack(fields):
    """[(value, width)] -> message bytes, MSB first. Negative values are two's complement."""
    v = n = 0
    for val, w in fields:
        v = (v << w) | (int(val) & ((1 << w) - 1))
        n += w
    assert n % 8 == 0, n
    return v.to_bytes(n // 8, "big")


def text(s, chars):
    """6-bit AIS string field, padded with '@'."""
    s = s.upper()[:chars].ljust(chars, "@")
    return [(ord(c) & 0x3F, 6) for c in s]


def _pos(lat, lon):
    return [(round(lon * 600000), 28), (round(lat * 600000), 27)]


def msg_position_a(mmsi, lat, lon, sog, cog, hdg=511, second=0, status=0):
    return pack([(1, 6), (0, 2), (mmsi, 30), (status, 4), (-128, 8), (round(sog * 10), 10), (1, 1)] + _pos(lat, lon)
                + [(round(cog * 10) % 3600, 12), (hdg, 9), (second, 6), (0, 2), (0, 3), (0, 1), (0, 19)])


def msg_position_b(mmsi, lat, lon, sog, cog, hdg=511, second=0):
    return pack([(18, 6), (0, 2), (mmsi, 30), (0, 8), (round(sog * 10), 10), (1, 1)] + _pos(lat, lon)
                + [(round(cog * 10) % 3600, 12), (hdg, 9), (second, 6), (0, 2), (1, 1), (0, 1), (0, 1),
                   (1, 1), (0, 1), (0, 1), (0, 1), (0, 20)])


def msg_static_a(mmsi, name, callsign="", shiptype=70, dest=""):
    return pack([(5, 6), (0, 2), (mmsi, 30), (0, 2), (0, 30)] + text(callsign, 7) + text(name, 20)
                + [(shiptype, 8), (50, 9), (20, 9), (5, 6), (5, 6), (1, 4), (0, 4), (0, 5), (24, 5), (60, 6), (30, 8)]
                + text(dest, 20) + [(0, 1), (0, 1)])


def msg_static_b_name(mmsi, name):
    return pack([(24, 6), (0, 2), (mmsi, 30), (0, 2)] + text(name, 20))


def msg_static_b_info(mmsi, callsign, shiptype=36):
    return pack([(24, 6), (0, 2), (mmsi, 30), (1, 2), (shiptype, 8)] + text("", 7) + text(callsign, 7)
                + [(5, 9), (5, 9), (2, 6), (2, 6), (0, 6)])


def parse(data):
    """Message bytes -> dict (type, mmsi, and lat/lon/sog/cog or name where the type has them)."""
    bits = int.from_bytes(data, "big")
    total = len(data) * 8

    def u(at, w):
        return (bits >> (total - at - w)) & ((1 << w) - 1)

    def s(at, w):
        v = u(at, w)
        return v - (1 << w) if v >> (w - 1) else v

    def t(at, chars):
        out = "".join(chr(c + 64 if c < 32 else c) for c in (u(at + 6 * i, 6) for i in range(chars)))
        return out.split("@")[0].rstrip()

    if total < 40:
        return None
    m = dict(type=u(0, 6), mmsi=u(8, 30))
    ty = m["type"]
    at = {1: 50, 2: 50, 3: 50, 18: 46, 19: 46}.get(ty)
    if at and total >= 168:             # SOG; lon at +11, lat +39, COG +66, heading +78
        m.update(sog=u(at, 10) / 10, lon=s(at + 11, 28) / 600000, lat=s(at + 39, 27) / 600000,
                 cog=u(at + 66, 12) / 10, hdg=u(at + 78, 9))
    if ty == 19 and total >= 312:
        m["name"] = t(143, 20)
    if ty == 5 and total >= 424:
        m.update(callsign=t(70, 7), name=t(112, 20))
    if ty == 24 and total >= 160:
        if u(38, 2) == 0:
            m["name"] = t(40, 20)
        elif total >= 168:
            m["callsign"] = t(90, 7)
    return m


def show(m):
    s = "type %-2d mmsi %09d" % (m["type"], m["mmsi"])
    if "lat" in m:
        s += " %9.5f %10.5f %5.1f kn cog %5.1f" % (m["lat"], m["lon"], m["sog"], m["cog"])
    for k in ("name", "callsign"):
        if m.get(k):
            s += " %s=%r" % (k, m[k])
    return s


# ---------- line coding and modulation ----------
def line_symbols(payload):
    """Message bytes -> NRZI levels (+1/-1): training, flag, stuffed data + FCS, flag."""
    fcs = crc16_x25(payload)
    body, ones = [], 0
    for byte in payload + bytes((fcs & 0xFF, fcs >> 8)):
        for i in range(8):
            b = (byte >> i) & 1
            body.append(b)
            ones = ones + 1 if b else 0
            if ones == 5:
                body.append(0)
                ones = 0
    flag = [0, 1, 1, 1, 1, 1, 1, 0]
    level, out = 1, []
    for b in [0, 1] * 12 + flag + body + flag + [0] * 4:
        if not b:
            level = -level
        out.append(level)
    return out


def shape(symbols, fs):
    """Gaussian-filtered NRZ waveform (-1..1) at sample rate fs: what a discriminator sees."""
    k = math.pi * BT * math.sqrt(2 / math.log(2))
    spb = fs / BAUD
    out = [0.0] * int((len(symbols) + 2) * spb)
    for i, a in enumerate(symbols):
        start = (i + 1) * spb
        for n in range(max(0, int(start - spb)), min(len(out), int(start + 2 * spb) + 1)):
            x = (n - start) / spb       # in bit times from the start of this symbol
            out[n] += a * 0.5 * (math.erf(k * x) - math.erf(k * (x - 1)))
    return out


# ---------- demodulation ----------
class Hdlc:
    def __init__(self):
        self.reg = 0
        self.buf = None

    def bit(self, b):
        self.reg = ((self.reg << 1) | b) & 0xFF
        if self.reg == 0x7E:
            done = None
            if self.buf is not None and self.nbits == 7 and len(self.buf) >= 7:
                if crc16_x25(self.buf[:-2]) == self.buf[-2] | (self.buf[-1] << 8):
                    done = bytes(self.buf[:-2])
            self.buf, self.nbits, self.byte, self.ones = bytearray(), 0, 0, 0
            return done
        if self.buf is None:
            return None
        if b:
            self.ones += 1
            if self.ones > 6:
                self.buf = None
                return None
        else:
            stuffed, self.ones = self.ones == 5, 0
            if stuffed:
                return None
        self.byte |= b << self.nbits
        self.nbits += 1
        if self.nbits == 8:
            self.buf.append(self.byte)
            self.byte = self.nbits = 0
            if len(self.buf) > 130:     # longest message is 5 slots
                self.buf = None


class Slicer:
    def __init__(self, tau, step):
        self.k, self.step = 1.0 / tau, step
        self.dc = self.phase = 0.0
        self.d = self.last = 0
        self.hdlc = Hdlc()

    def sample(self, x):
        self.dc += (x - self.dc) * self.k
        d = x > self.dc
        if d != self.d:                 # transition: pull the bit clock toward mid-bit
            self.d = d
            self.phase *= 0.6
        old = self.phase
        self.phase = old + self.step
        if old < 0.5 <= self.phase:     # mid-bit
            self.phase -= 1.0
            b = int(d == self.last)
            self.last = d
            return self.hdlc.bit(b)
        return None


def demodulate(samples, fs):
    """Discriminator audio -> list of message bytes, in order."""
    step = BAUD / fs                    # phase runs -0.5..0.5 around the transitions
    n = max(1, round(fs / BAUD / 2))
    win, acc = [0.0] * n, 0.0
    slicers = [Slicer((1 << s) * fs / 48000, step) for s in DC_SHIFTS]
    out, recent = [], {}
    for i, x in enumerate(samples):
        acc += x - win[i % n]
        win[i % n] = x
        for sl in slicers:
            f = sl.sample(acc / n)
            if f is not None:
                if i - recent.get(f, -fs) > fs * 0.02:     # same frame from another slicer
                    out.append(f)
                recent[f] = i
    return out


def read_wav(path):
    with wave.open(path) as w:
        raw, fs, sw = w.readframes(w.getnframes()), w.getframerate(), w.getsampwidth()
    if sw == 1:
        return [(b - 128) / 128 for b in raw], fs
    return [v / 32768 for v, in struct.iter_unpack("<h", raw)], fs


def selftest():
    msgs = [msg_position_a(100000001, 10.5, -20.75, 12.3, 87.5, 90),
            msg_static_a(100000001, "TEST SHIP ONE", "N0CALL"),
            msg_position_b(100000002, -33.9, 151.2, 0.4, 359.9),
            msg_static_b_name(100000002, "~" * 3 + "?"), msg_static_b_info(100000002, "N0CALL"),
            msg_position_a(100000003, 0, 0, 102.2, 0), bytes([0xFF] * 21)]
    p = parse(msgs[0])
    assert (p["type"], p["mmsi"], p["sog"], p["cog"], p["hdg"]) == (1, 100000001, 12.3, 87.5, 90), p
    assert abs(p["lat"] - 10.5) < 1e-6 and abs(p["lon"] + 20.75) < 1e-6, p
    p = parse(msgs[1])
    assert (p["name"], p["callsign"]) == ("TEST SHIP ONE", "N0CALL"), p
    assert abs(parse(msgs[2])["lat"] + 33.9) < 1e-6 and parse(msgs[4])["callsign"] == "N0CALL"
    rnd = random.Random(1)
    for fs, noise, dc, sign in ((48000, 0.02, 0.0, 1), (48000, 0.2, 0.6, -1), (38400, 0.15, -0.5, 1),
                                (96000, 0.25, 0.3, 1)):
        audio = []
        for m in msgs:
            audio += [rnd.gauss(0, noise) + dc for _ in range(fs // 100)]
            audio += [sign * 0.7 * v + dc + rnd.gauss(0, noise) for v in shape(line_symbols(m), fs)]
        audio += [dc] * (fs // 100)
        got = [f for f in demodulate(audio, fs) if f in msgs]
        assert got == msgs, "fs %d noise %g dc %g: %d of %d" % (fs, noise, dc, len(got), len(msgs))
    print("ais selftest OK")


def main():
    if sys.argv[1:] == ["--selftest"]:
        return selftest()
    if not sys.argv[1:]:
        sys.exit(__doc__)
    for path in sys.argv[1:]:
        samples, fs = read_wav(path)
        for f in demodulate(samples, fs):
            m = parse(f)
            print(path, show(m) if m else f.hex())


if __name__ == "__main__":
    main()
