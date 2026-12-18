#!/usr/bin/env python3
"""Radio models: the D878UV is the reference, everything else is translated from it.

All reverse engineering, annotations/ and the mods use D878UV V4.00 addresses. The D878UVII V4.00 image is
the same program, shifted: code by a few bytes per region, RAM by +0x13C above a grown object around
0x20007C00. This module maps UV addresses onto another model's stock image, so the builders and host
tools work for it without any model-specific code of their own.

    model.py build uvii      (re)generate work/model/uvii/ (map + names.txt/globals.txt); ~10 s
    model.py tr uvii ADDR..  translate UV addresses (debugging aid)

API:
    get(name)            -> Model (uv = identity); builds/refreshes the cache when its inputs changed
    Model.tr(a)          UV address -> this model's address; raises Untranslatable when unsure
    Model.annot          folder with this model's names.txt / globals.txt
    detect(img_or_word)  model of an image (or of its initial-SP word): 'uv' | 'uvii'

How the map is made (no Ghidra; both stock images, hash-checked):
- Code: every function body range of annotations/functions.txt is found in the target by its first bytes
  with call/branch targets and pc-relative literal offsets masked; ambiguous ones are settled by call
  pairs (a BL at the same offset in two matched ranges pairs the callees) and by their neighbours.
  An address inside a range keeps its offset if the whole range matches (masked), else it must match
  in a window around it.
- RAM and flash data: from the literals the matched code loads (UV value -> target value at the same
  instruction). An address is translated by its own observations, or else by the delta of the nearest
  observed addresses below and above it, when they agree (flash data must also match by content).
Anything else raises: a build that needs it stops and names it.
"""
import bisect
import collections
import hashlib
import json
import struct
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "tools"))
import hcfg  # noqa: E402

BASE, CODE_END = hcfg.BASE, hcfg.CODE_END
VECTORS_END = 0x08004130            # vector table: same layout on every model
RAM_LO, RAM_HI = 0x20000000, 0x20018000
SP_OF = {0x20015720: "uv", 0x20015858: "uvii"}   # initial SP = end of stock ZI; tells the models apart
REF = "uv"


class Untranslatable(KeyError):
    pass


def detect(x):
    """'uv' / 'uvii' from an image (bytes) or its initial-SP word; None if unknown."""
    sp = x if isinstance(x, int) else struct.unpack_from("<I", x, 0)[0]
    return SP_OF.get(sp)


# ---------------------------------------------------------------- code normalisation

def _norm(img):
    """Copy of img with the bytes that move with the layout zeroed: BL/B.W/Bcond.W targets, B imm11,
    pc-relative ldr/adr offsets. Decoded linearly from BASE to CODE_END; data above is left as is."""
    b = bytearray(img)
    i, end = 0, min(len(b), CODE_END - BASE)
    while i + 2 <= end:
        hw = b[i] | b[i + 1] << 8
        top = hw >> 11
        if top in (0x1D, 0x1E, 0x1F) and i + 4 <= end:
            hw2 = b[i + 2] | b[i + 3] << 8
            if top == 0x1E and hw2 & 0x8000:                        # bl / b.w / bcond.w
                b[i:i + 4] = b"\0\0\0\0"
            elif hw & 0xFF7F == 0xF85F:                             # ldr.w rt,[pc,#imm12]
                b[i + 2] = 0
                b[i + 3] &= 0xF0
            i += 4
            continue
        if top == 0x09 or top == 0x14:                              # ldr rX,[pc,#imm8] / adr
            b[i] = 0
        elif top == 0x1C:                                           # b imm11
            b[i] = 0
            b[i + 1] &= 0xF8
        i += 2
    return bytes(b)


def _insns(img, lo, hi):
    """(addr, kind, value) for the BLs and pc-relative literal loads decoded in [lo, hi)."""
    out, a = [], lo
    while a + 2 <= hi:
        o = a - BASE
        hw = struct.unpack_from("<H", img, o)[0]
        top = hw >> 11
        if top in (0x1D, 0x1E, 0x1F) and a + 4 <= hi:
            hw2 = struct.unpack_from("<H", img, o + 2)[0]
            if top == 0x1E and hw2 & 0xD000 == 0xD000:              # bl
                s = (hw >> 10) & 1
                j1, j2 = (hw2 >> 13) & 1, (hw2 >> 11) & 1
                i1, i2 = 1 - (j1 ^ s), 1 - (j2 ^ s)
                off = (s << 24) | (i1 << 23) | (i2 << 22) | ((hw & 0x3FF) << 12) | ((hw2 & 0x7FF) << 1)
                if s:
                    off -= 1 << 25
                out.append((a, "bl", a + 4 + off))
            elif hw & 0xFF7F == 0xF85F:
                la = ((a + 4) & ~3) + (hw2 & 0xFFF) * (1 if hw & 0x80 else -1)
                if BASE <= la <= BASE + len(img) - 4:
                    out.append((a, "lit", struct.unpack_from("<I", img, la - BASE)[0]))
            a += 4
            continue
        if top == 0x09:
            la = ((a + 4) & ~3) + (hw & 0xFF) * 4
            if la <= BASE + len(img) - 4:
                out.append((a, "lit", struct.unpack_from("<I", img, la - BASE)[0]))
        a += 2
    return out


def _bl(pc, target):
    off = target - (pc + 4)
    assert -(1 << 24) <= off < (1 << 24) and not off & 1, "bl out of range"
    s = (off >> 24) & 1
    i1, i2 = (off >> 23) & 1, (off >> 22) & 1
    j1, j2 = (1 - i1) ^ s, (1 - i2) ^ s
    hw = 0xF000 | (s << 10) | ((off >> 12) & 0x3FF)
    hw2 = 0xD000 | (j1 << 13) | (j2 << 11) | ((off >> 1) & 0x7FF)
    return struct.pack("<HH", hw, hw2)


# ---------------------------------------------------------------- the map

def _ranges():
    """[(lo, hi)] body ranges of annotations/functions.txt (UV), sorted."""
    r = []
    for line in (hcfg.ANNOT / "functions.txt").read_text().splitlines():
        if line.startswith("#") or not line.strip():
            continue
        for rng in line.split()[1].split(","):
            lo, hi = rng.split("-")
            r.append((int(lo, 16), int(hi, 16) + 1))
    return sorted(set(r))


def build_map(uv, tg, log=print):
    nu, nt = _norm(uv), _norm(tg)
    ranges = _ranges()
    found = {}                                       # UV range start -> target start
    amb = {}
    shift = 0
    for lo, hi in ranges:
        n = min(hi - lo, 32)
        if n < 8 or hi > BASE + len(uv):
            continue
        sig = nu[lo - BASE:lo - BASE + n]
        exp = lo + shift - BASE
        w0 = max(0, exp - 0x600)
        hits, p = [], nt.find(sig, w0, exp + 0x600 + n)
        while p >= 0:
            hits.append(p + BASE)
            p = nt.find(sig, p + 2, exp + 0x600 + n)
        hits = [h for h in hits if h & 1 == 0]
        if len(hits) == 1 or (hits and lo + shift in hits):
            t = hits[0] if len(hits) == 1 else lo + shift
            found[lo] = t
            shift = t - lo
        elif hits:
            amb[lo] = hits
    # settle ambiguous/unfound ranges: call pairs, then agreeing neighbours
    starts = [lo for lo, _ in ranges]
    rng_of = dict(ranges)
    for _ in range(4):
        new = 0
        for lo, t in list(found.items()):
            hi = rng_of[lo]
            if nu[lo - BASE:hi - BASE] != nt[t - BASE:t - BASE + hi - lo]:
                continue
            ui = {a - lo: v for a, k, v in _insns(uv, lo, hi) if k == "bl"}
            ti = {a - t: v for a, k, v in _insns(tg, t, t + hi - lo) if k == "bl"}
            for off, cu in ui.items():
                ct = ti.get(off)
                if ct is not None and cu in rng_of and cu not in found:
                    n = min(rng_of[cu] - cu, 32)
                    if nu[cu - BASE:cu - BASE + n] == nt[ct - BASE:ct - BASE + n]:
                        found[cu] = ct
                        new += 1
        mapped = sorted(found)
        for lo in starts:
            if lo in found:
                continue
            j = bisect.bisect_left(mapped, lo)
            if not 0 < j < len(mapped):
                continue
            a, b = mapped[j - 1], mapped[j]
            if found[a] - a == found[b] - b:
                t = lo + found[a] - a
                n = min(rng_of[lo] - lo, 32)
                if nu[lo - BASE:lo - BASE + n] == nt[t - BASE:t - BASE + n]:
                    found[lo] = t
                    new += 1
        if not new:
            break
    # literal observations (RAM, flash data, code pointers) from ranges that match whole
    obs = collections.defaultdict(collections.Counter)
    exact = set()
    for lo, t in found.items():
        hi = rng_of[lo]
        if nu[lo - BASE:hi - BASE] != nt[t - BASE:t - BASE + hi - lo]:
            continue
        exact.add(lo)
        ti = {a - t: v for a, k, v in _insns(tg, t, t + hi - lo) if k == "lit"}
        for a, k, v in _insns(uv, lo, hi):
            if k == "lit" and a - lo in ti:
                obs[v][ti[a - lo] - v] += 1
    # consistency: every call pair and every code pointer must agree with the range map
    los = sorted(found)
    def via_map(x):
        j = bisect.bisect_right(los, x) - 1
        return found[los[j]] + x - los[j] if j >= 0 and x < rng_of[los[j]] else None
    bad = 0
    for lo in exact:
        t = found[lo]
        hi = rng_of[lo]
        ti = {a - t: v for a, k, v in _insns(tg, t, t + hi - lo) if k == "bl"}
        for a, k, v in _insns(uv, lo, hi):
            if k == "bl" and via_map(v) is not None and via_map(v) != ti.get(a - lo):
                bad += 1; log("  call %#x -> %#x: map %#x, target calls %s" % (a, v, via_map(v), ti.get(a - lo) and hex(ti.get(a - lo))))
    for v, c in obs.items():
        d = c.most_common(1)[0][0]
        if d and v & 1 and (v & ~1) in rng_of and via_map(v & ~1) is not None and via_map(v & ~1) != (v & ~1) + d:
            bad += 1; log("  pointer %#x: map %#x, literal %#x" % (v, via_map(v & ~1), v + d))
    if bad:
        raise SystemExit("model map inconsistent: %d call/pointer pairs disagree with the range map" % bad)
    log("code ranges: %d of %d matched (%d whole), %d left ambiguous; literal observations: %d addresses;"
        " all call pairs and code pointers consistent" % (len(found), len(ranges), len(exact),
                                                           len([a for a in amb if a not in found]), len(obs)))
    return dict(ranges=[[lo, hi, found.get(lo), lo in exact] for lo, hi in ranges],
                obs={"%08x" % v: c.most_common(1)[0][0] for v, c in obs.items()
                     if c.most_common(1)[0][1] * 2 > sum(c.values())})


class Model:
    def __init__(self, name):
        self.name = name
        self.ident = name == REF
        self._depth = 0
        self.annot = hcfg.ANNOT if self.ident else hcfg.WORK / "model" / name
        self.image = hcfg.load_fw(name)
        self.sp = struct.unpack_from("<I", self.image, 0)[0]
        if not self.ident:
            self.ref = hcfg.load_fw(REF)
            m = json.loads((self.annot / "map.json").read_text())
            self.rlo = [r[0] for r in m["ranges"]]
            self.rng = m["ranges"]
            ob = sorted((int(k, 16), d) for k, d in m["obs"].items() if BASE <= int(k, 16) < RAM_HI)
            self.obs_a = [a for a, _ in ob]
            self.obs = dict(ob)
            self.nu, self.nt = _norm(self.ref), _norm(self.image)

    def tr(self, a):
        """UV address -> this model's address (Thumb bit kept)."""
        if self.ident:
            return a
        thumb, a = a & 1 if BASE <= a < CODE_END else 0, a & ~1 if BASE <= a < CODE_END else a
        return self._tr(a) | thumb

    def _tr(self, a):
        if a < BASE or BASE + len(self.ref) <= a < RAM_LO or a >= 0x40000000:
            return a                                 # bootloader, mod area / beyond, peripherals, SCS
        if a < VECTORS_END:
            return a
        if BASE <= a < CODE_END:
            i = bisect.bisect_right(self.rlo, a) - 1
            if i >= 0:
                lo, hi, t, whole = self.rng[i]
                if lo <= a < hi and t is not None:
                    c = t + (a - lo)
                    if whole or self._same(a, c):
                        return c
                    for d in sorted(range(-0x80, 0x82, 2), key=abs):
                        if self._same(a, c + d):
                            return c + d
            if a in self.obs:
                return a + self.obs[a]
            raise Untranslatable("%s: code address %#x not in a matched function" % (self.name, a))
        if a in self.obs:
            return a + self.obs[a]
        side = a >= RAM_LO
        i = bisect.bisect_right(self.obs_a, a)
        lo_a = self.obs_a[i - 1] if i > 0 else None
        hi_a = self.obs_a[i] if i < len(self.obs_a) else None
        if side and (hi_a is None or hi_a >= RAM_HI):
            # above every observed stock RAM object: stock RAM ends at the initial SP on both models
            ref_sp = struct.unpack_from("<I", self.ref, 0)[0]
            if a >= ref_sp:
                return a                             # not stock RAM (the mod pool): no translation
            if lo_a is not None and lo_a >= RAM_LO and self.obs[lo_a] == self.sp - ref_sp:
                return a + self.obs[lo_a]
        if lo_a is not None and hi_a is not None and (lo_a >= RAM_LO) == side == (hi_a >= RAM_LO) \
                and self.obs[lo_a] == self.obs[hi_a]:
            d = self.obs[lo_a]
            if not side and not self._data_same(a, a + d):
                raise Untranslatable("%s: flash data %#x differs at %#x" % (self.name, a, a + d))
            return a + d
        raise Untranslatable("%s: %#x: no observation, and its neighbours disagree" % (self.name, a))

    def port(self, a, orig):
        """UV code bytes `orig` at UV address a -> (address, the bytes expected there in this model's stock
        image): calls (BL) re-encoded to their translated targets. Raises if they aren't there."""
        t = self.tr(a)
        if self.ident:
            return t, bytes(orig)
        out = bytearray(orig)
        for x, k, v in _insns(bytes(orig).rjust(a - BASE + len(orig), b"\0"), a, a + len(orig)):
            if k == "bl":
                out[x - a:x - a + 4] = _bl(t + x - a, self.tr(v))
            elif k == "lit":
                raise Untranslatable("%s: %#x: pc-relative load in a ported span" % (self.name, x))
        if self.image[t - BASE:t - BASE + len(out)] != out:
            raise Untranslatable("%s: %#x -> %#x: expected %s, image has %s" % (
                self.name, a, t, out.hex(), self.image[t - BASE:t - BASE + len(out)].hex()))
        return t, bytes(out)

    def _data_same(self, a, c):
        """Flash data at a (UV) and c (model) agree: equal bytes, or a pointer that translates to the other."""
        u, t = self.ref[a - BASE:a - BASE + 4], self.image[c - BASE:c - BASE + 4]
        if u == t:
            return True
        w, w2 = struct.unpack("<I", u)[0], struct.unpack("<I", t)[0]
        if not (BASE <= w < BASE + len(self.ref)) or self._depth:
            return False
        self._depth = 1
        try:
            return self.tr(w) == w2
        except Untranslatable:
            return False
        finally:
            self._depth = 0

    def _same(self, a, c, n=8):
        return self.nu[a - BASE:a - BASE + n] == self.nt[c - BASE:c - BASE + n]


def _inputs_key(name):
    h = hashlib.sha256()
    for p in (hcfg.ANNOT / "functions.txt", hcfg.ANNOT / "names.txt", hcfg.ANNOT / "globals.txt", Path(__file__)):
        h.update(p.read_bytes())
    h.update(hcfg.MODELS[name]["sha256"]["CDD"].encode())
    return h.hexdigest()


def build(name, log=print):
    d = hcfg.WORK / "model" / name
    d.mkdir(parents=True, exist_ok=True)
    uv, tg = hcfg.load_fw(REF), hcfg.load_fw(name)
    (d / "map.json").write_text(json.dumps(build_map(uv, tg, log)))
    m = Model(name)
    lost = []
    with open(d / "names.txt", "w") as f:
        for line in (hcfg.ANNOT / "names.txt").read_text().splitlines():
            p = line.split()
            if len(p) != 2:
                continue
            try:
                f.write("%08x %s\n" % (m.tr(int(p[0], 16)), p[1]))
            except Untranslatable:
                lost.append(p[1])
    nglob = 0
    with open(d / "globals.txt", "w") as f:
        for line in (hcfg.ANNOT / "globals.txt").read_text().splitlines():
            p = line.split("#")[0].split()
            if len(p) < 2:
                continue
            try:
                a = m.tr(int(p[0], 16))
            except Untranslatable:
                lost.append(p[1])
                continue
            f.write("%08X %s\n" % (a, line.split(None, 1)[1]))
            nglob += 1
    (d / "lost.txt").write_text("\n".join(lost) + "\n")
    (d / "key").write_text(_inputs_key(name))
    log("%s: wrote %s (%d names/globals not translatable: %s)" % (name, d, len(lost), d / "lost.txt"))


_cache = {}


def get(name="uv"):
    if name not in hcfg.MODELS:
        raise SystemExit("unknown model %r (have: %s)" % (name, ", ".join(hcfg.MODELS)))
    if name not in _cache:
        if name != REF:
            k = hcfg.WORK / "model" / name / "key"
            if not k.exists() or k.read_text() != _inputs_key(name):
                build(name, log=lambda s: print("model: " + s, file=sys.stderr))
        _cache[name] = Model(name)
    return _cache[name]


def main():
    a = sys.argv[1:]
    if len(a) == 2 and a[0] == "build":
        build(a[1])
    elif len(a) >= 3 and a[0] == "tr":
        m = get(a[1])
        for x in a[2:]:
            try:
                print("%s -> %#010x" % (x, m.tr(int(x, 16))))
            except Untranslatable as e:
                print("%s -> %s" % (x, e))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
