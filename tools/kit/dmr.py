"""kit.dmr : a DMR voice call as HackRF samples, from the air interface standard (ETSI TS 102 361-1): voice LC header, superframes of
AMBE+2 silence with embedded LC, terminator. kind "ms" = a handheld on simplex (every other 30 ms), "bs" = a repeater (continuous, both
slots with CACH, the other slot idle). The source ID identifies the station. Transmit with kit.hackrf.tx;
examples: patches/mods/scope/bench/dmrhack.py. Decoding off the air: tools/dmrsniff.py."""
import numpy as np
FS, SPS = 2400000, 500
SYNC = {("bs", "voice"): 0x755FD7DF75F7, ("bs", "data"): 0xDFF57D75DF5D, ("ms", "voice"): 0x7F7D5DD57DFD, ("ms", "data"): 0xD5D7F77FD757}
SILENCE = bytes.fromhex("B9E881526173002A6B")
IDLE = bytes.fromhex("FF83DF1732094ED1E7CD8A91")
bits = lambda v, n: [v >> (n - 1 - i) & 1 for i in range(n)]
bb = lambda b: [x for c in b for x in bits(c, 8)]
xor = lambda d, *i: sum(d[k] for k in i) & 1


def cyclic(v, k, n, g):                                   # systematic cyclic code plus an even parity bit
    r = v << n
    for i in range(k + n - 1, n - 1, -1):
        if r >> i & 1: r ^= g << (i - n)
    w = v << n | r
    return w << 1 | bin(w).count("1") & 1


golay = lambda v: cyclic(v, 8, 11, 0xC75)                 # (20,8)
qr = lambda v: cyclic(v, 7, 8, 0x139)                     # (16,7)
h15 = lambda d: d + [xor(d, 0, 1, 2, 3, 5, 7, 8), xor(d, 1, 2, 3, 4, 6, 8, 9), xor(d, 2, 3, 4, 5, 7, 9, 10), xor(d, 0, 1, 2, 4, 6, 7, 10)]
h16 = lambda d: h15(d) + [xor(d, 0, 2, 5, 6, 8, 9, 10)]
h13 = lambda d: d + [xor(d, 0, 1, 3, 5, 6), xor(d, 0, 1, 2, 4, 6, 7), xor(d, 0, 1, 2, 3, 5, 7, 8), xor(d, 0, 2, 4, 5, 8)]


def rs(lc, mask):                                         # RS(12,9) over GF(256), x^3 + 14x^2 + 56x + 64
    def mul(a, b):
        r = 0
        while b:
            if b & 1: r ^= a
            a = a << 1 ^ (0x11D if a & 0x80 else 0); b >>= 1
        return r
    p = [0, 0, 0]
    for c in lc:
        f = c ^ p[0]; p = [p[1] ^ mul(f, 14), p[2] ^ mul(f, 56), mul(f, 64)]
    return bytes(lc) + bytes(x ^ mask for x in p)


def bptc(b96):
    d = [0, 0, 0] + b96; rows = [h15(d[11 * r:11 * r + 11]) for r in range(9)]
    cols = [h13([rows[r][c] for r in range(9)]) for c in range(15)]
    m = [0] + [cols[c][r] for r in range(13) for c in range(15)]
    out = [0] * 196
    for a in range(196): out[a * 181 % 196] = m[a]
    return out


def embedded(lc):                                         # 4 fragments of 32 bits
    b, cs = bb(lc), bits(sum(lc) % 31, 5); rows, k = [], 0
    for r in range(7):
        n = 11 if r < 2 else 10
        rows.append(h16(b[k:k + n] + ([] if r < 2 else [cs[r - 2]]))); k += n
    rows.append([sum(x[c] for x in rows) & 1 for c in range(16)])
    s = [rows[r][c] for c in range(16) for r in range(8)]
    return [s[i:i + 32] for i in range(0, 128, 32)]


def data_burst(kind, cc, dt, b96):
    i, t = bptc(b96), bits(golay(cc << 4 | dt), 20)
    return i[:98] + t[:10] + bits(SYNC[kind, "data"], 48) + t[10:] + i[98:]


def voice_burst(kind, cc, n, frag):
    v = bb(SILENCE * 3)
    if n == 0: mid = bits(SYNC[kind, "voice"], 48)
    else:
        e = bits(qr(cc << 3 | (0, 1, 3, 3, 2, 0)[n]), 16)
        mid = e[:8] + (frag[n - 1] if n < 5 else [0] * 32) + e[8:]
    return v[:108] + mid + v[108:]


def call(kind, cc, slot, group, dst, src, secs):
    """the slot's bursts, one per 60 ms"""
    lc = bytes([0 if group else 3, 0, 0]) + dst.to_bytes(3, "big") + src.to_bytes(3, "big"); f = embedded(lc)
    out = [data_burst(kind, cc, 1, bb(rs(lc, 0x96)))] * 3
    for i in range(round(secs / .36)): out += [voice_burst(kind, cc, n, f) for n in range(6)]
    return out + [data_burst(kind, cc, 2, bb(rs(lc, 0x99)))] * 2


def cach(slot):                                           # TDMA channel bit = the slot that follows
    a = [0, slot - 1, 0, 0]; a += [xor(a, 0, 1, 2), xor(a, 1, 2, 3), xor(a, 0, 1, 3)]; c = [0] * 24
    for p, x in zip((0, 4, 8, 12, 14, 18, 22), a): c[p] = x
    return c


def write(path, kind, cc, slot, bursts, offset_hz, lead=0.0, amp=100):
    """samples of a call; `lead` seconds of nothing (ms) or idle bursts (bs) first"""
    sym = lambda b: [(1, 3, -1, -3)[b[i] * 2 + b[i + 1]] for i in range(0, len(b), 2)]
    idle = data_burst(kind, cc, 9, bb(IDLE)); s, on = [], []
    for b in [None] * round(lead / .06) + list(bursts):
        for ts in (1, 2):
            x = b if ts == slot else None
            if kind == "bs": s += sym(cach(ts) + (x or idle)); on += [1] * 144
            elif x: s += [0] * 6 + sym(x) + [0] * 6; on += [0] * 5 + [1] * 134 + [0] * 5
            else: s += [0] * 144; on += [0] * 144
    n = len(s); t = np.arange(-8 * SPS, 8 * SPS + 1) / SPS; a = .2                   # root raised cosine, 0.2
    with np.errstate(divide="ignore", invalid="ignore"):
        h = (np.sin(np.pi * t * (1 - a)) + 4 * a * t * np.cos(np.pi * t * (1 + a))) / (np.pi * t * (1 - (4 * a * t) ** 2))
    h[t == 0] = 1 - a + 4 * a / np.pi
    k = np.isclose(abs(4 * a * t), 1); h[k] = a / 2 ** .5 * ((1 + 2 / np.pi) * np.sin(np.pi / 4 / a) + (1 - 2 / np.pi) * np.cos(np.pi / 4 / a))
    f = np.zeros(n * SPS + len(h))
    for i, v in enumerate(s):
        if v: f[i * SPS:i * SPS + len(h)] += v * h
    f = 648 * f[8 * SPS + SPS // 2 - SPS // 2:][:n * SPS]
    ph = 2 * np.pi * np.cumsum(f + offset_hz) / FS; f = None
    g = np.repeat(np.array(on, np.float32), SPS); r = np.hanning(SPS); g = np.convolve(g, r / r.sum(), "same") * amp
    g = np.roll(g, SPS // 2 * 0)
    o = np.empty(2 * len(ph), np.int8); o[::2] = np.round(g * np.cos(ph)); o[1::2] = np.round(g * np.sin(ph)); o.tofile(path)


if __name__ == "__main__":                                # the codes' distances, as the standard has them
    for name, c, k, dist in (("Golay (20,8)", golay, 8, 8), ("QR (16,7)", qr, 7, 6)):
        assert min(bin(c(v)).count("1") for v in range(1, 1 << k)) == dist, name
    assert all(len(b) == 264 for b in call("ms", 1, 1, 1, 9, 1, .4) + call("bs", 15, 2, 0, 9, 1, .4))
    print("ok")
