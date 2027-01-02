#!/usr/bin/env python3
"""Compare tools/zsp400emu.py with the real chip: every instruction the assembler knows, on pseudo-random registers,
flags, modes and memory (tools/sct_asm/sct_probe.s), checksum against checksum.

  sct_compare.py emulator      only the emulator side: does the tester itself run?
  sct_compare.py boot          put our code on the chip (sct_run.py), then compare; the radio power cycles at the end
  --seed N                     other random values than the usual ones
  sct_compare.py [NAME..]      compare on a chip that already runs our code; NAME = only instructions starting so"""
import multiprocessing
import sys

import hcfg
from sct_run import VERSION, Chip, Emulated, Runner, build
from zsp400asm import ALU, BIT, MAC, assemble, encode, firmware_names

ROUNDS = 100
EDGE = 0, 1, 0x7fff, 0x8000, 0xffff, 0x1234
RINGS = (8, 0), (7, 0), (13, 5), (2, 1), (17, 16)                # length, start
PAIRS = [(x, y) for x in EDGE for y in EDGE]
R16, R32, ACC = 'r4,r6', 'r5r4,r7r6', 'r4,r6'


def cases():
    """-> [(instruction, fmode bits that vary)]"""
    out = []
    for m in ALU:
        out.append(('%s %s' % (m, R16), 0x3f))
        out.append(('%s.e %s' % (m, 'r4,r7r6' if m == 'norm' else 'r5r4,r6' if m[:2] == 'sh' else R32), 0x3f))
        if m[:2] == 'sh':
            for n in 0, 1, 7, 15: out += [('%s r4,%d' % (m, n), 0x3f), ('%s.e r5r4,%d' % (m, n), 0x3f)]
        if m in ('add', 'cmp'): out += [('%s r4,%d' % (m, n), 0x3f) for n in (-8, -1, 0, 7)]
        if m == 'cmp': out += [('cmp.e r5r4,%d' % n, 0x3f) for n in (-8, 0, 7)]
    for ab in 'ab':
        out += [('%s.%s %s' % (m, ab, ACC), 0x3f) for m in MAC + ['imul', 'cmulr', 'dmul', 'cmuli']]
        out += [('%s.%s %s' % (m, ab, R32), 0x3f) for m in ('padd', 'psub')]
        out.append(('vit_%s %s' % (ab, ACC), 0x3f))
    out += [('%s.e %s' % (m, R32), 0x3f) for m in ('round', 'addc', 'subc')]
    out += [('%s r4,%d' % (m, n), 0x3f) for m in BIT for n in (0, 9, 15)]
    out += [('revb r4,%d' % n, 0x3f) for n in (0, 7, 15)]
    out += [('mov r4,r6', 0), ('mov r4,-3', 0), ('movl r4,165', 0), ('movh r4,165', 0), ('mov r4,%guard', 0), ('mov %guard,r4', 0)]
    out += [('movl %guard,90', 0), ('movh %guard,90', 0), ('nop', 0)]
    out += [(x, 0) for x in ('ld r4,[r8+3]', 'ld r4,[r8-4]', 'st r4,[r8+3]', 'st r4,[r8-4]', 'ldx r4,[r8+r9]', 'stx r4,[r8+r9]',
                             'ldxu r4,[r8]+r9', 'stxu r4,[r8]+r9')]
    out += [('%s r4,[r8]%s' % (m, p), 0) for m in ('ldu', 'stu') for p in ('+1', '+2', '-1', '-2')]
    out += [('%s r5r4,[r8]%s' % (m, p), 0) for m in ('lddu', 'stdu') for p in ('+2', '-2')]
    return out


class Side:
    def __init__(self, chip, sym):
        self.run, at = Runner(chip, sym), sym['end'] + 1 & ~1
        code, self.sym = assemble((hcfg.ROOT / 'tools/sct_asm/sct_probe.s').read_text(), at, firmware_names())
        ws = [w for _, w, _ in code]
        assert [a for a, _, _ in code] == list(range(at, at + len(ws))) and at + len(ws) <= 0x2d3, 'tester too big'
        for i in range(0, len(ws), 32): self.run.code_write(at + i, ws[i:i + 32])
        got = sum((self.run.code_read(at + i, min(32, len(ws) - i)) for i in range(0, len(ws), 32)), [])
        assert got == ws, 'the tester did not load'

    def one(self, text, mask, seed=0x1234, rounds=ROUNDS):
        self.run.code_write(self.sym['slot'], [encode(text)])
        return self.run.call(self.sym['probe'], seed, rounds, mask)

    def circular(self):
        mem = self.sym['MEM']
        out = []
        for n, start in RINGS:
            self.run.chip.poke(mem, [k * 2654 + 77 & 0xffff for k in range(24)])
            out.append([self.run.call(self.sym['circ'], n, start)[0]] + self.run.chip.peek(mem, 24))
        return out

    def branches(self, a, b): return self.run.call(self.sym['branches'], a, b)[0]


def emulate(todo, seed):
    emu = Side(Emulated(build()[0]), build()[1])
    return [emu.one(*t, seed) for t in todo], [emu.branches(*p) for p in PAIRS], emu.circular()


def main():
    a = sys.argv[1:]
    if a and a[0].startswith('-') and a[0] != '--seed': sys.exit(__doc__)
    seed = int(a.pop(a.index('--seed') + 1), 0) if '--seed' in a else 0x1234
    if '--seed' in a: a.remove('--seed')
    ldr, sym, _ = build()
    chip = None
    mode = a.pop(0) if a and a[0] in ('emulator', 'boot') else ''
    todo = [x for x in cases() if not a or any(x[0].startswith(n) for n in a)]
    n = min(4, len(todo))
    with multiprocessing.Pool(n) as pool: parts = pool.starmap(emulate, [(todo[i::n], seed) for i in range(n)])
    want, branches = {t: v for i in range(n) for t, v in zip(todo[i::n], parts[i][0])}, parts[0][1]
    if mode != 'emulator':
        c = Chip(guard=mode == 'boot')
        if mode == 'boot': c.boot(ldr)
        c.need_version()
        chip = Side(c, sym)
    bad = []
    try:
        for text, mask in todo:
            e = want[text, mask]
            if chip and (h := chip.one(text, mask, seed)) != e: bad.append(text); print('DIFFERS %-18s chip %04x %04x, emulator %04x %04x' % (text, *h, *e), flush=True)
        for (x, y), e in zip(PAIRS, branches):
            if chip and (h := chip.branches(x, y)) != e: bad.append('branches'); print('DIFFERS branches after cmp %04x,%04x: chip %03x, emulator %03x' % (x, y, h, e))
        for ring, e, h in zip(RINGS, parts[0][2], chip.circular() if chip else parts[0][2]):
            if e != h: bad.append('ring'); print('DIFFERS ring of %d from %d:' % ring, *('%04x' % x for x in h), '\n  emulator', *('%04x' % x for x in e))
    finally:
        if chip: c.close()
    print('%d instructions x %d rounds (seed %#x), 36 branch cases, %d rings: %s' % (len(todo), ROUNDS, seed, len(RINGS), 'emulator only' if not chip else '%d differ' % len(bad) if bad else 'all the same'))
    sys.exit(1 if bad else 0)


if __name__ == '__main__':
    main()
