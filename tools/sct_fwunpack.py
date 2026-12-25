#!/usr/bin/env python3
"""Decrypt an SCT3258 baseband firmware update (SCT3258TD_UpdateFlash_*.hex) and build memory images.
Static analysis only: never talks to a chip. Format and ciphers: docs/sct3258/README.md. The images are
vendor-copyrighted; output goes to git-ignored work/sct/.

  sct_fwunpack.py list IMG.hex            records of every stream
  sct_fwunpack.py build IMG.hex [OUTDIR]  <stream>.{imem,dmem}.bin (64K LE words), <stream>.json (records),
                                          default OUTDIR work/sct/img/<version>
  sct_fwunpack.py selftest IMG.hex        ciphers vs the vendor's own code in tools/zsp400emu.py"""
import collections
import json
import pathlib
import random
import sys
import warnings

warnings.filterwarnings('ignore')
from cryptography.hazmat.primitives.ciphers import Cipher, modes
try:
    from cryptography.hazmat.decrepit.ciphers.algorithms import TripleDES
except ImportError:
    from cryptography.hazmat.primitives.ciphers.algorithms import TripleDES

ROOT = pathlib.Path(__file__).resolve().parent.parent
LOADER_VA, LOADER_XOR = 0x080DDC8A - 0x08004000, 0x04F2      # in the D878UV image
LOADER_PLAIN = 0x1c                                           # f800-f81b: stub that XORs f81c-fbff in place
LFSR_A, XOR_A = 0x5072, 0x2808                                # class 88/89
LFSR_B, XOR_B = 0x6872, 0x5070                                # class 8A-8D
_DES = Cipher(TripleDES(bytes.fromhex('6872507050722808') * 3), modes.ECB())
FP = [7 - i // 8 + 32 * (i % 2 == 1) + 8 * (i % 8 // 2) for i in range(64)]   # DES final permutation

# Streams by hex address. The chip's flash bank n is hex 0xFC0000 - n*0x10000 (loader variant 0 boots bank 0
# offset 0x0100 = main, variant 3 boots bank 6 offset 0x8000 = alt). A stream that reaches the end of its 64 KB
# bank continues at the start of the next chip bank, i.e. 0x10000 *lower* in the hex file.
STREAMS = {'main': 0xfc0100, 'alt': 0xf68000, 'ovl_f71000': 0xf71000, 'ovl_f80000': 0xf80000,
           'ovl_fac000': 0xfac000, 'ovl_fb8000': 0xfb8000}


def load(path):
    """-> {hex byte address: word}"""
    up, m = 0, {}
    for line in open(path):
        if not line.startswith(':'):
            continue
        d = bytes.fromhex(line.strip()[1:])
        if sum(d) & 255:
            raise ValueError('bad hex checksum: ' + line)
        if d[3] == 4: up = int.from_bytes(d[4:6], 'big') << 16
        elif d[3] == 2: up = int.from_bytes(d[4:6], 'big') << 4
        elif d[3] == 0:
            for i in range(d[0]): m[up + (d[1] << 8 | d[2]) + i] = d[4 + i]
    return {a: v | m[a + 1] << 8 for a, v in m.items() if not a & 1}


def stitch(m, a):
    w = []
    while a in m:
        w.append(m[a])
        a += 2
        if not a & 0xffff: a -= 0x20000
    return w


def keystream(n, r):
    out = []
    for _ in range(n):
        for _ in range(16):
            r = (r << 1 & 0xffff) | (r >> 15 ^ r >> 4 ^ r >> 3 ^ r >> 2) & 1
        out.append(r)
    return out


def des(w):
    y = _DES.decryptor().update(b''.join(x.to_bytes(2, 'big') for x in w))
    return [y[i] << 8 | y[i + 1] for i in range(0, len(y), 2)]


def permute(w):
    o = []
    for i in range(0, len(w), 4):
        v = w[i] << 48 | w[i + 1] << 32 | w[i + 2] << 16 | w[i + 3]
        q = 0
        for t in FP: q = q << 1 | v >> 63 - t & 1
        o += [q >> 48, q >> 32 & 0xffff, q >> 16 & 0xffff, q & 0xffff]
    return o


def decrypt(cls, w):
    """The loader ignores bit 0 (code/data) here. Whole 4-word blocks only; a tail stays as stored."""
    k = cls & 0xfe
    if k == 0x80: return list(w)
    if k == 0x88: return [a ^ b ^ XOR_A for a, b in zip(w, keystream(len(w), LFSR_A))]
    n = len(w) & ~3
    p = {0x8c: des, 0x8a: permute}[k](w[:n])
    return [a ^ b ^ XOR_B for a, b in zip(p, keystream(n, LFSR_B))] + list(w[n:])


def parse(w):
    """-> ([(cls, addr, payload)], entry or None, words used). Stops at the start record / trailer."""
    i, recs = 0, []
    while i + 3 <= len(w) and w[i] >> 8 in (0xa7, 0xa8) and w[i] & 0xf0 == 0x80:
        c, a, n = w[i:i + 3]
        if i + 3 + n > len(w): raise ValueError('record %04x@%04x+%x runs off the stream' % (c, a, n))
        recs.append((c, a, decrypt(c, w[i + 3:i + 3 + n])))
        i += 3 + n
    return recs, w[i + 1] if w[i:i + 1] == [0xa382] else None, i


def streams(m):
    for name, base in STREAMS.items():
        if base in m:
            w = stitch(m, base)
            yield (name,) + parse(w) + (len(w),)


def undefined(w):
    """Share of words that no ZSP400 opcode uses: ~0 in code, ~0.2 in badly decrypted words."""
    bad = [x for x in w if x >> 12 == 15 or x >> 9 == 0x5e and x >> 8 != 0xbc or x >> 8 == 0xbf and x not in (0xbf01, 0xbf02)
           or x >> 12 == 12 and x >> 8 & 15 not in (0, 15) or x >> 12 == 9 and x & 0x11]
    return len(bad) / len(w)


def loader_words(fw):
    b = open(fw, 'rb').read()[LOADER_VA:LOADER_VA + 0x800]
    w = [b[i] | b[i + 1] << 8 for i in range(0, 0x800, 2)]
    return w[:LOADER_PLAIN] + [x ^ LOADER_XOR for x in w[LOADER_PLAIN:]]


def selftest(path, fw):
    from zsp400emu import Zsp
    used = 0
    m = load(path)
    for name, recs, _, n, total in streams(m):
        used += total
        assert n == total - 2, '%s: %d stray words' % (name, total - n)
        for c, a, d in recs:
            for i in range(0, len(d) if c >> 8 == 0xa8 else 0, 256):
                b = d[i:i + 256]
                assert len(b) < 128 or undefined(b) < 0.12, '%s: %04x is not code' % (name, a + i)
    assert used == len(m), 'words outside every stream: %d' % (len(m) - used)
    print('ok: every word of the image is in a stream; every code page decodes')
    b = open(fw, 'rb').read()[LOADER_VA:LOADER_VA + 0x800]
    mem = [0] * 0xf800 + [b[i] | b[i + 1] << 8 for i in range(0, 0x800, 2)] + [0] * 0x400
    # Shared code/data list = the stub's code-space stores; from f805, past its one store to MMIO f809.
    Zsp(mem, mem, {0xfa00: lambda z: None}).call(0xf805)
    assert mem[0xf800:0xfc00] == loader_words(fw), 'loader differs from what its own stub unpacks'
    print('ok: loader = output of its own descrambler stub')
    recs = {(c, a): d for c, a, d in next(streams(m))[1]}
    im, dm = [0] * 65536, [0] * 65536
    im[0xf800:0xfc00] = loader_words(fw)
    for c, a in ((0xa888, 0xfb88), (0xa888, 0xfb9c), (0xa888, 0xfc00)):
        im[a:a + len(recs[c, a])] = recs[c, a]
    rnd = random.Random(1)
    for mode, cls in ((3, 0xa88c), (2, 0xa88a)):
        src = [rnd.getrandbits(16) for _ in range(48)]
        want = decrypt(cls, src)

        def copy(z, wr):
            for k in range(z.r[6]):
                if wr: src[z.r[4] + k - 0x1000] = z.d[z.r[5] + k]
                else: z.d[z.r[5] + k] = src[z.r[4] + k - 0x1000]
        dm[:] = [0] * 65536
        dm[0x7e00:0x8000] = recs[0xa789, 0x7e00]
        z = Zsp(im, dm, {0xfb32: lambda z: copy(z, 0), 0xfb1c: lambda z: copy(z, 1)})
        z.r[12] = 0x7000
        dm[0x7001], dm[0x7002] = mode, 1
        z.call(0xfb9c, 0x1000, 48, 0)
        assert src == want, 'class %04x differs from the vendor code' % cls
        print('ok: class %04x = vendor code (48 words)' % cls)


if __name__ == '__main__':
    cmd, path = sys.argv[1:3]
    if cmd == 'selftest':
        import hcfg
        selftest(path, sys.argv[3] if len(sys.argv) > 3 else next((ROOT / 'firmware').glob('D878UV_*.CDD')))
        sys.exit()
    out = pathlib.Path(sys.argv[3]) if len(sys.argv) > 3 else ROOT / 'work/sct/img' / path[-8:-4]
    for name, recs, entry, used, total in streams(load(path)):
        print('%-11s %3d records, %05x of %05x words, entry %s' % (
            name, len(recs), used, total, '%04x' % entry if entry is not None else '-'))
        if cmd == 'list':
            for c, a, d in recs: print('   %04x %s %04x-%04x' % (c, 'code' if c >> 8 == 0xa8 else 'data', a, a + len(d) - 1))
        elif cmd == 'build':
            out.mkdir(parents=True, exist_ok=True)
            mem = {0xa8: [0] * 65536, 0xa7: [0] * 65536}
            for c, a, d in recs: mem[c >> 8][a:a + len(d)] = d
            for k, ext in ((0xa8, 'imem'), (0xa7, 'dmem')):
                (out / f'{name}.{ext}.bin').write_bytes(b''.join(x.to_bytes(2, 'little') for x in mem[k][:65536]))
            json.dump(dict(entry=entry, records=[[c, a, len(d)] for c, a, d in recs]),
                      open(out / f'{name}.json', 'w'))
