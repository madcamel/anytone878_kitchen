#!/usr/bin/env python3
"""Small ZSP400 (G1) interpreter: enough integer ops to run the SCT3258 boot code (tools/sct_fwunpack.py
uses it to cross-check the descrambler) and the integer/fixed-point library routines of main and the
vocoder. No Viterbi, no dmac, no circular buffers (%c18-%c21), no timing. Unknown opcodes raise.

Semantics worked out from the boot loader's own code:
- call displacement counts double (pc + 2*disp); br and the conditional branches count single.
- %c16 = pc (writing it returns), %c17 = return pc, %c5/%c6/%c1/%c2 = loop counters of agn0/1/2/3
  (body runs count+1 times). addsi/cmp/mov immediates are signed 4-bit; shifts and bit numbers unsigned.
- stu-1 / stddu-2 post-decrement; a pair store with -2 writes [p-1],[p];
  the pair load reads the same two words. ldx/stx index with r13.
- carry after cmp/sub = no borrow. revb r,n reverses the low n+1 bits.
- .e = 32-bit pair op. %c0 (fmode) bit 2 = saturate MAC, 4 = saturate add/shla/round, 5 = fractional (x2) MAC."""
sx = lambda v, n: v - (1 << n) if v >> (n - 1) & 1 else v
AGN = {12: 1, 13: 2, 14: 5, 15: 6}
UPD = {8: 2, 9: 1, 10: 2, 11: -2, 14: -2, 15: -1}


class Zsp:
    def __init__(self, imem, dmem, hooks=None):
        self.i, self.d, self.hooks = imem, dmem, hooks or {}
        self.r, self.c = [0] * 16, [0] * 32
        self.z = self.n = self.cy = False
        self.steps = self.fmode = 0

    def flags(self, v):
        self.z, self.n = v & 0xffff == 0, bool(v & 0x8000)

    def sub(self, a, b):
        s = sx(a, 16) - sx(b, 16)
        self.z, self.n, self.cy = s == 0, s < 0, a >= b
        return (a - b) & 0xffff

    def alu(self, op, a, b):
        if op == 0:
            v = a + b; self.cy = v > 0xffff
        elif op == 1:
            self.sub(a, b); return a
        elif op in (2, 4): v = a << b if b < 16 else 0
        elif op == 3: v = a >> b if b < 16 else 0
        elif op == 5: v = sx(a, 16) >> min(b, 15)
        elif op == 6: return self.sub(a, b)
        elif op == 8: v = a & b
        elif op == 9: v = a | b
        elif op == 10: v = a ^ b
        elif op == 11: v = ~b
        elif op == 15: v = -b
        else: raise NotImplementedError('alu %d' % op)
        self.flags(v)
        return v & 0xffff

    def g32(self, a): return self.r[a & 14] | self.r[a | 1] << 16

    def s32(self, a, v):
        v &= 0xffffffff
        self.r[a & 14], self.r[a | 1] = v & 0xffff, v >> 16
        self.z, self.n = v == 0, v >> 31 == 1

    def wide(self, w, pc):
        """32-bit pair ops, MAC and min/max/abs. False if w is none of them."""
        hi, a, b = w >> 8, w >> 4 & 15, w & 15
        sat = lambda v, on: max(-1 << 31, min((1 << 31) - 1, v)) if on else v
        satadd = self.fmode & 16
        if hi in (0x8c, 0x8d, 0x8e):
            x, y = sx(self.r[a], 16), sx(self.r[b], 16)
            v = min(abs(y), 0x7fff) if hi == 0x8c else min(x, y) if hi == 0x8d else max(x, y)
            self.r[a] = v & 0xffff; self.flags(v)
        elif hi in (0xe4, 0xec): self.s32(0 if hi == 0xe4 else 2, sx(self.r[a], 16) * sx(self.r[b], 16))
        elif hi in (0x50, 0x52, 0x54, 0x58, 0x5a, 0x5c):      # mac mul mac2, accumulator r1r0 / r3r2
            d = 2 if hi & 8 else 0
            v = sx(self.r[a], 16) * sx(self.r[b], 16)
            if hi & 7 == 4: v += sx(self.r[a | 1], 16) * sx(self.r[b | 1], 16)
            if self.fmode & 32: v *= 2
            if hi & 7 != 2: v += sx(self.g32(d), 32)
            self.s32(d, sat(v, self.fmode & 4))
        elif hi >> 4 == 9 or 0xb0 <= hi <= 0xb5:
            o, imm = hi & 15, hi >> 4 == 11
            x = self.g32(a); X = sx(x, 32)
            if imm and o == 0: self.s32(a, sat(sx(self.g32(b), 32) + 0x8000, satadd)); return True
            if o in (2, 3, 4, 5):
                n = b if imm else sx(self.r[b], 16)
                if n < 0: raise NotImplementedError('negative shift at %04x' % pc)
                v = (x << n if o == 2 else x >> n if o == 3 else sat(X << n, satadd) if o == 4 else X >> n)
                self.s32(a, v); return True
            y = sx(b, 4) & 0xffffffff if imm else self.g32(b); Y = sx(y, 32)
            if o == 1: self.z, self.n, self.cy = x == y, X < Y, x >= y; return True
            if o == 7: self.r[a] = 31 - (Y if Y >= 0 else ~Y).bit_length(); self.flags(self.r[a]); return True
            if o == 0: self.cy = x + y > 0xffffffff
            if o == 6: self.cy = x >= y
            self.s32(a, {0: sat(X + Y, satadd), 6: X - Y, 8: x & y, 9: x | y, 10: x ^ y, 11: ~y,
                         12: abs(Y), 13: min(X, Y), 14: max(X, Y), 15: -Y}[o])
        else: return False
        return True

    def call(self, pc, *args, limit=20_000_000):
        """Run the function at pc with r4.. = args until it returns; result r4."""
        r, c, END = self.r, self.c, 0x1ffff
        for k, a in enumerate(args): r[4 + k] = a & 0xffff
        c[17] = END
        while pc != END:
            if pc in self.hooks:
                self.hooks[pc](self); pc = c[17]; continue
            self.steps += 1
            if self.steps > limit: raise RuntimeError('step limit at %04x' % pc)
            w = self.i[pc]; nx = pc + 1
            h, o, a, b, lo = w >> 12, w >> 8 & 15, w >> 4 & 15, w & 15, w & 255
            if self.wide(w, pc): pass
            elif h == 0: nx = (pc + sx(w & 0xfff, 12)) & 0xffff
            elif h == 1: c[17] = nx; nx = (pc + 2 * sx(w & 0xfff, 12)) & 0xffff
            elif h == 2: r[o] = r[o] & 0xff00 | lo
            elif h == 3: r[o] = r[o] & 0xff | lo << 8
            elif h == 4:
                if o in AGN:
                    k = AGN[o]; t = c[k] != 0; c[k] = (c[k] - 1) & 0xffff
                else:
                    t = {0: self.z, 1: not self.z, 2: not self.n, 3: self.n, 4: not (self.n or self.z),
                         5: self.n or self.z, 8: self.cy, 9: not self.cy}[o]
                if t: nx = (pc + sx(lo, 8)) & 0xffff
            elif h in (6, 7):
                p = r[b]; pair = o in (8, 11)
                ea = p + (sx(o, 3) if o < 8 else r[13] if o in (12, 13) else -1 if o == 11 else 0) & 0xffff
                if h == 6:
                    if pair:
                        self.d[ea], self.d[ea + 1 & 0xffff] = r[a & 14], r[a | 1]
                    else: self.d[ea] = r[a]
                if o in UPD: r[b] = p + UPD[o] & 0xffff
                elif o == 13: r[b] = ea
                if h == 7:
                    if pair: r[a & 14], r[a | 1] = self.d[ea], self.d[ea + 1 & 0xffff]
                    else: r[a] = self.d[ea]
            elif h == 8: r[a] = self.alu(o, r[a], r[b])
            elif h == 10:
                if o == 0: r[a] = self.alu(0, r[a], sx(b, 4) & 0xffff)
                elif o == 1: self.sub(r[a], sx(b, 4) & 0xffff)
                elif o in (2, 3, 4, 5): r[a] = self.alu(o, r[a], b)
                elif o == 6: r[a] = sx(b, 4) & 0xffff
                elif o == 7: c[17] = nx; nx = r[a]
                elif o == 8: r[a] &= ~(1 << b)
                elif o == 9: r[a] |= 1 << b
                elif o == 10: r[a] ^= 1 << b
                elif o == 11: self.z = not r[a] >> b & 1
                elif o in (12, 13) and a == 0:
                    self.fmode = self.fmode & ~(1 << b) | (o & 1) << b
                elif o >= 12: pass          # control/mode bits (interrupts, memory space)
            elif w >> 9 == 0x5c: r[b] = c[w >> 4 & 31]
            elif w >> 9 == 0x5d:
                k = w >> 4 & 31
                if k == 16: nx = r[b]
                else: c[k] = r[b]
            elif w >> 8 == 0xbc: r[a] = r[b]
            elif w == 0xbf01: nx = c[17]
            elif h == 12 and o == 0:
                r[a] = int(format(r[a] & (2 << b) - 1, '0%db' % (b + 1))[::-1], 2)
            elif h == 12 and o == 15: pass
            elif h == 13:
                k = o & 7; c[k] = c[k] & 0xff | lo << 8 if o & 8 else c[k] & 0xff00 | lo
            else: raise NotImplementedError('%04x at %04x' % (w, pc))
            pc = nx
        return r[4]
