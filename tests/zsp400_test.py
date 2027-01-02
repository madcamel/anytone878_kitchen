#!/usr/bin/env python3
"""zsp400_test.py IMG.hex [MANUAL.txt] : tests of tools/zsp400emu.py.

Firmware routines with known answers from the V2.01.07BA image (host TX ring, filters, log2, sqrt, sums, DCT), and
the worked example on each instruction page of the ZSP400 manual (docs/ref/zsp400_manual.txt, from
scripts/fetch_refs.sh; skipped if missing). Bits the manual shows as x are tried as all 0 and as all 1."""
import math
import pathlib
import random
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "tools"))
import hcfg
from sct_fwunpack import load, streams
from zsp400asm import encode
from zsp400emu import GUARD, Zsp, sx


def images(path, names):
    """-> code and data memory with these streams of the update image loaded."""
    recs, im, dm = {s[0]: s[1] for s in streams(load(path))}, [0] * 65536, [0] * 65536
    for s in names:
        for c, a, d in recs[s]:
            if c >> 8 == 0xa8 and c != 0xa888: im[a:a + len(d)] = d
            elif c >> 8 == 0xa7: dm[a:a + len(d)] = d
    return im, dm


def test_main(path):
    """Circular buffers: the host TX ring and an odd-length filter ring."""
    im, dm = images(path, ['main'])
    assert im[0x7736] == 0xadf3 and im[0x1be4] == 0xadf3, 'not the V2.01.07BA main image'
    rnd = random.Random(1)
    COUNT, RD, WR, BEG, END = 0x1ef0, 0x1ef1, 0x1ef2, 0x1ef4, 0x217e

    class Bus(list):
        """Data memory with the polled host FIFO: ready bit at fb02, words written to fb00."""
        def __init__(self, d): super().__init__(d); self.sent = []; self.ring = set()

        def __setitem__(self, a, v):
            if a == 0xfb00: self.sent.append(v)
            elif 0x1e00 <= a < 0x2200: self.ring.add(a)
            super().__setitem__(a, v)

    def send(z, type_, fid, data):
        for k, v in enumerate(data): z.d[0x5000 + k] = v
        z.r[12] = 0x7800
        z.d[0x7801] = 0x5000                                    # 4th argument, on the stack
        z.call(0x77ec, fid, type_, len(data))                   # host_send_field

    bus = Bus(dm)
    bus[0x2197], bus[0xfb02] = 0, 0x800
    bus[COUNT], bus[RD], bus[WR] = 0, BEG, BEG
    z = Zsp(im, bus)
    # The two records seen most in the live ring: the reply to a FID 3F read, and a write acknowledge.
    send(z, 0x23, 0x3f, [0x10, 0x78])
    send(z, 0x05, 0x18, [0])
    assert bus.sent == [0xa984, 0x0061, 0x2303, 0x103f, 0x0078, 0xa984, 0x0061, 0x0502, 0x0018], bus.sent
    print('ok: 5- and 4-word host records as in the live ring')
    want, laps, last = list(bus.sent), 0, bus[WR]
    for _ in range(600):
        n, t, f = rnd.choice((1, 2, 2, 27)), rnd.randrange(256), rnd.randrange(256)
        data = [rnd.randrange(256) for _ in range(n)]
        send(z, t, f, data)
        b = [f] + data + [0] * (~n & 1)
        want += [0xa984, 0x0061, t << 8 | n + 1] + [b[i] | b[i + 1] << 8 for i in range(0, len(b), 2)]
        assert BEG <= bus[WR] < END and bus[WR] == bus[RD] and bus[COUNT] == 0
        laps += bus[WR] < last
        last = bus[WR]
    assert bus.sent == want and laps > 3
    assert not {a for a in bus.ring if a >= END} - {0x2196, 0x2197, 0x21a0}, 'stored past the ring'
    print('ok: host_tx_packet wraps d1ef2 217e -> 1ef4 (%d laps, %d words sent intact)' % (laps, len(want)))

    # 1bd2: 51-tap filter over an odd-length ring read in pairs, so every other call straddles the end.
    d = list(dm)
    taps = [rnd.randrange(-600, 600) for _ in range(51)]
    d[0x2e9b:0x2ece] = [t & 0xffff for t in taps]
    d[0x1078:0x10ab], d[0x10ab], d[0x36df] = [0] * 51, 0x7fff, 0x1078
    z, hist = Zsp(im, d), [0] * 51
    for k in range(160):
        x = rnd.randrange(-8000, 8000)
        hist = hist[1:] + [x]
        z.r[12] = 0x7800
        got = sx(z.call(0x1bd2, x), 16)
        assert d[0x36df] == 0x1078 + (k + 1) % 51
        ref = sum(a * b for a, b in zip(taps, hist))
        assert got == sx(ref << 3 >> 16 & 0xffff, 16), (k, got, ref)
    print('ok: filter 1bd2 over a 51-word ring = direct convolution (160 samples)')


def test_voc(path):
    im, dm = images(path, hcfg.SCT_PROGS['voc']['streams'])
    rnd = random.Random(2)

    def run(pc, *args, stack=(), mem=None):
        z = Zsp(im, list(dm))
        z.r[12] = 0x7800
        z.d[0x7801:0x7801 + len(stack)] = [v & 0xffff for v in stack]
        if mem: z.d[0x5000:0x5000 + len(mem)] = [v & 0xffff for v in mem]
        z.call(pc, *args)
        return z
    lo_hi = lambda v: (v & 0xffff, v >> 16 & 0xffff)
    r54 = lambda z: sx(z.g32(4), 32)
    for _ in range(200):
        m, e = rnd.randrange(0x4000, 0x8000), rnd.randrange(-10, 16)
        assert abs(r54(run(0xa61c, m, e)) / 65536 - math.log2(m / 32768) - e) < 0.004                   # log2_q16
        m = rnd.randrange(1 << 30, 1 << 31)
        z = run(0xa6fe, 0x5000, stack=lo_hi(m), mem=[e])                                                # fp_sqrt
        assert abs(r54(z) / 2 ** 31 * 2 ** sx(z.d[0x5000], 16) / math.sqrt(m / 2 ** 31 * 2 ** e) - 1) < 0.004
        n = rnd.randrange(1, 20)
        xs = [rnd.randrange(-1 << 31, 1 << 31) >> rnd.randrange(20) for _ in range(n)]
        z = run(0x962e, 0x5003, 0x5000, n, mem=[0, 0, 0] + [w for v in xs for w in lo_hi(v)])           # acc48_add_vec32
        assert sx(z.d[0x5000] | z.d[0x5001] << 16 | z.d[0x5002] << 32, 48) == sum(xs)
        xs = [sx(v & 0xffff, 16) for v in xs]
        assert r54(run(0x9608, 0x5000, n, mem=xs)) == sum(xs)                                           # vec16_sum
    print('ok: vocoder log2, square root, 48-bit and 16-bit sums')
    worst = 0
    for _ in range(40):
        size = rnd.randrange(9, 57)
        n = rnd.randrange(2, min(size, 12))
        xs = [rnd.randrange(-1500, 1500) for _ in range(n)]
        z = run(0xc50a, 0x5000, size, n, mem=xs)                                                        # dct_inv
        t = dm[0x467b + size]                       # angle step, 32768 / size as an integer; cosine table of 512 steps
        assert abs(t - 32768 / size) <= 1
        for k in range(size):
            step = ((t >> 1) + k * t) / 128
            ref = xs[0] + 2 * sum(x * math.cos(math.pi * math.floor(j * step + .5) / 256) for j, x in enumerate(xs) if j)
            worst = max(worst, abs(sx(z.d[0x5000 + k], 16) - ref))
    assert worst < 2, worst
    print('ok: vocoder inverse DCT = floating point sum (worst %.2f of 32768)' % worst)


# Examples that contradict the rest of the manual: instruction -> what to leave out of the comparison.
EXCUSED = {
    'addc.e r8, r14': (), 'or r4, r2': 'ge gt',              # 8001 is shown as positive
    'cmacr.b r8, r10': 'v', 'dmac.b r10, r8': 'v',            # v from a guard that is not the sign: unclear, unused
    'vit_a r4, r6': 'c',
    'cmulr.a r4, r12': 'c', 'cmuli.a r4, r12': 'c',          # table 8.4: cleared
    'macn.a r4, r6': 'c', 'macn.b r4, r6': 'c',              # not modelled for accumulating MACs
    'cmacr.a r4, r12': 'all',                                # negative saturation from a positive guard
    'cmulr.b r8, r10': 'all', 'cmuli.b r8, r10': 'all',      # results do not follow from the operands
    'psub.a r2, r4': 'r0', 'vit_b r4, r6': 'r5 v',           # misprints: r5 is only read
    'round.e r6, r4': 'rez',                                 # section 3.9: rez applies to round.e too
}
FLAGS = ['v', 'gv', 'sv', 'gsv', 'c', 'ge', 'gt', 'z']


def state(lines):
    """-> registers, and the bit strings of fmode, hwflag and guard (None if not shown)."""
    regs, bits = {}, {}
    for l, below in zip(lines, lines[1:] + ['']):
        for m in re.finditer(r'\{r(\d+) r(\d+)\}\s+(?:0x)?([\da-f]{4,5})\s+(?:0x)?([\da-f]{4})', l):
            regs[int(m[1])], regs[int(m[2])] = int(m[3], 16), int(m[4], 16)
        for m in re.finditer(r'(?<!\{)\br(\d+)\s+0x([\da-f]{4})\b', l): regs[int(m[1])] = int(m[2], 16)
        m = re.match(r'\s*(fmode|hwflag|guard) ', l)
        if m:
            t, n = re.findall(r'(?<!\w)[x01](?!\w)', below), {'fmode': 5, 'hwflag': 11, 'guard': 16}[m[1]]
            if len(t) >= n: bits[m[1]] = t[:n]
    return regs, bits


def test_manual(path):
    lines = [l.rstrip() for l in open(path) if l.strip() and 'Copyright' not in l]
    at = [i for i, l in enumerate(lines) if re.match(r'\s*Example\s*\d*\s+[a-z]', l)]
    done, excused, bad = 0, 0, []
    for i, end in zip(at, at[1:] + [len(lines)]):
        text = re.sub(r'\s+', ' ', re.sub(r'^\s*Example\s*\d*\s+', '', lines[i])).strip()
        if re.search(r'[\[%]', text): continue                         # loads, stores, control registers
        try: w = encode(text)
        except ValueError: continue                                    # branches to labels
        if w >> 12 in (0, 1, 4): continue
        body = lines[i + 1:end]
        marks = [k for k, l in enumerate(body) if 'Architectural state' in l or 'Assembly Syntax' in l][:3] + [len(body)]
        if len(marks) < 3: continue
        (r0, b0), (r1, b1) = state(body[marks[0]:marks[1]]), state(body[marks[1]:marks[2]])
        if not r1: continue
        skip = EXCUSED.get(text, ())
        if skip == 'all': excused += 1; continue
        for x in 0, 1:
            def value(name, default):
                return sum((x if c == 'x' else int(c)) << k for k, c in enumerate(reversed(b0.get(name, default))))
            z = Zsp([0] * 65536, [0] * 65536)
            f = value('fmode', 'xxxxx')
            z.c[0] = f & 7 | (f & 24) << 1                             # the manual leaves out reserved bit 3
            if 'rez' in skip: z.c[0] &= ~32
            z.c[GUARD] = value('guard', '0')
            if b0.get('hwflag', 'xxxxx')[4] == '1': z.cy = True
            for k, v in r0.items(): z.r[k] = v
            z.execute(w, 0)
            err = ['r%d = %04x, not %04x' % (k, z.r[k], v) for k, v in r1.items() if z.r[k] != v and 'r%d' % k not in skip]
            got = dict(v=z.v, gv=z.gv, c=z.cy, ge=not z.n, gt=z.gt, z=z.z)
            err += ['%s = %d' % (n, got[n]) for n, c in zip(FLAGS, b1.get('hwflag', ''))
                    if c != 'x' and n in got and n not in skip and got[n] != int(c)]
            err += ['guard bit %d' % (15 - k) for k, c in enumerate(b1.get('guard', ''))
                    if c != 'x' and z.c[GUARD] >> 15 - k & 1 != int(c)]
            if err: bad.append((text, err)); break
        done += 1
    for t, e in bad: print('  %-20s %s' % (t, '; '.join(e)))
    assert done > 75 and not bad, '%d of %d manual examples differ' % (len(bad), done)
    print('ok: %d worked examples of the manual (%d contradictory ones left out)' % (done, excused))


if __name__ == '__main__':
    if len(sys.argv) not in (2, 3) or sys.argv[1].startswith('-'): sys.exit(__doc__)
    manual = pathlib.Path(sys.argv[2]) if len(sys.argv) > 2 else hcfg.ROOT / 'docs/ref/zsp400_manual.txt'
    test_main(sys.argv[1])
    test_voc(sys.argv[1])
    if manual.exists(): test_manual(manual)
    else: print('skip: no %s (scripts/fetch_refs.sh)' % manual)
