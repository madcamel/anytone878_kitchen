#!/usr/bin/env python3
"""zsp400asm.py FILE.s [ORG]     assemble ZSP400 code, print address, word and source line
zsp400asm.py selftest            known words, error checks, tools/sct_asm/zsp_crc16.s in the emulator, and, if the baseband
                                 Ghidra service runs, every instruction of the firmware reassembled from its listing

Syntax = the Ghidra listing (scripts/sct ... ), one instruction per line, plus
  label:              ; or # start a comment
  .org X   .word X,Y   .equ NAME,X
  li rX,X             movl + movh (2 words)
  callp X             call with a nop before or after it, so that the distance is even (2 words)
Numbers may be expressions of numbers, labels, + - * << >> & | and lo(x) hi(x). A 32-bit operand is r5r4 or r4.
Names from annotations/sct3258/main (functions, globals) are known, in lower priority than the file's own.

Limits that bite: br +-2047 words, conditional branches and agn -128..127, call +-4094 and only an even distance
(else: callp, or li r13,target / call r13). add, cmp and mov immediates are -8..7, ld/st offsets -4..3. The index of ldx/stx is
always the register after the base (r12: r13). agn runs the loop body count + 1 times. `shra` rounds if %fmode bit 1
is set, and stores and loads follow %smode, so code called from the firmware must not assume either."""
import ast
import operator
import pathlib
import re
import sys

import hcfg

BRANCH = {m: i for i, m in enumerate('bz bnz bge blt bgt ble bov bnov bc bnc'.split())}
BRANCH.update(agn2=12, agn3=13, agn0=14, agn1=15)
MAC = 'mac macn mul muln mac2 cmacr dmac cmaci'.split()
MULE = {'imul': 4, 'cmulr': 5, 'dmul': 6, 'cmuli': 7}
ALU = 'add cmp shll shrl shla shra sub norm and or xor not abs min max neg'.split()
SHIFT = ('shll', 'shrl', 'shla', 'shra')
BIT = 'bitc bits biti bitt'.split()
CREG = ('fmode tc imask ip0 ip1 loop0 loop1 guard hwflag ireq c10 c11 vitr c13 amode smode cpc rpc c18 cb0_beg cb1_beg '
        'cb0_end cb1_end timer0 timer1 loop2 loop3 c27 c28 c29 tpc ded').split()
CSHORT = {'fmode': 0, 'loop2': 1, 'loop3': 2, 'loop0': 5, 'loop1': 6, 'guard': 7}      # movl movh
POST = {'+2': 10, '+1': 9, '-2': 14, '-1': 15}
OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.LShift: operator.lshift,
       ast.RShift: operator.rshift, ast.BitAnd: operator.and_, ast.BitOr: operator.or_}


def value(text, sym):
    def ev(n):
        if isinstance(n, ast.Constant) and type(n.value) is int: return n.value
        if isinstance(n, ast.Name):
            if n.id in sym: return sym[n.id]
            raise ValueError('unknown name %s' % n.id)
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.USub): return -ev(n.operand)
        if isinstance(n, ast.BinOp) and type(n.op) in OPS: return OPS[type(n.op)](ev(n.left), ev(n.right))
        if isinstance(n, ast.Call) and getattr(n.func, 'id', '') in ('lo', 'hi') and len(n.args) == 1:
            return ev(n.args[0]) >> (8 if n.func.id == 'hi' else 0) & 255
        raise ValueError('bad expression %s' % text)
    try: return ev(ast.parse(text.strip(), mode='eval').body)
    except SyntaxError: raise ValueError('bad operand %s' % text) from None


def encode(line, pc=0, sym={}):
    """One instruction -> its word."""
    m, _, rest = line.strip().replace('\u2212', '-').partition(' ')
    f = [x.strip() for x in rest.split(',')] if rest.strip() else []
    m, _, form = m.lower().partition('.')

    def need(n):
        if len(f) != n: raise ValueError('%s takes %d operand(s)' % (m, n))

    def reg(s):
        k = re.fullmatch(r'r(\d+)', s)
        if not k or int(k[1]) > 15: raise ValueError('%s is not a register' % s)
        return int(k[1])

    def pair(s):
        k = re.fullmatch(r'r(\d+)r(\d+)', s)
        r = int(k[2]) if k else reg(s)
        if r & 1 or r > 14 or k and int(k[1]) != r + 1: raise ValueError('%s is not a register pair' % s)
        return r

    def num(s, lo, hi):
        v = value(s, sym)
        if not lo <= v <= hi: raise ValueError('%s = %d is outside %d..%d' % (s, v, lo, hi))
        return v
    isreg = lambda s: re.fullmatch(r'r\d+(r\d+)?', s)
    if m in ('nop', 'ret', 'reti') and not form: need(0); return {'nop': 0xcf00, 'ret': 0xbf01, 'reti': 0xbf02}[m]
    if m in ('br', 'call') and not form:
        need(1)
        if m == 'call' and isreg(f[0]): return 0xa700 | reg(f[0]) << 4
        d = value(f[0], sym) - pc
        if m == 'call':
            if d & 1: raise ValueError('call distance is odd: use callp')
            d >>= 1
        if not -2048 <= d <= 2047: raise ValueError('%s is out of range' % f[0])
        return (0x1000 if m == 'call' else 0) | d & 0xfff
    if m in BRANCH and not form:
        need(1)
        d = value(f[0], sym) - pc
        if not -128 <= d <= 127: raise ValueError('%s is out of range (%d words)' % (f[0], d))
        return 0x4000 | BRANCH[m] << 8 | d & 255
    need(2)
    x, y = f
    if m in ('ld', 'st', 'ldu', 'stu', 'ldx', 'stx', 'ldxu', 'stxu', 'lddu', 'stdu') and not form:
        k = re.fullmatch(r'\[(r\d+)(?:\+?(.*?))?\](.*)', y)
        if not k: raise ValueError('bad address %s' % y)
        b, off, post, h = reg(k[1]), k[2], k[3].replace(' ', ''), 0x6000 if m[0] == 's' else 0x7000
        kind = m[2:]
        if kind == '' and not post: return h | (num(off or '0', -4, 3) & 7) << 8 | reg(x) << 4 | b
        if kind == 'u' and post in POST and not off: return h | POST[post] << 8 | reg(x) << 4 | b
        if kind == 'du' and post in ('+2', '-2') and not off: return h | (8 if post == '+2' else 11) << 8 | pair(x) << 4 | b
        if kind in ('x', 'xu'):
            idx = off if kind == 'x' else post.lstrip('+')
            if reg(idx) != b | 1: raise ValueError('the index of r%d is r%d' % (b, b | 1))
            return h | (12 if kind == 'x' else 13) << 8 | reg(x) << 4 | b
        raise ValueError('bad address %s' % y)
    if m in ('vit_a', 'vit_b'): return 0xe000 | (m == 'vit_b') << 8 | reg(x) << 4 | reg(y)
    if form in ('a', 'b'):
        s = (form == 'b') << 11
        if m in ('padd', 'psub'): return 0xe200 | (m == 'psub') << 8 | s | pair(x) << 4 | pair(y)
        if m in MAC: return 0x5000 | MAC.index(m) << 8 | s | reg(x) << 4 | reg(y)
        if m in MULE: return 0xe000 | MULE[m] << 8 | s | reg(x) << 4 | reg(y)
    elif form == 'e':
        if m in ('round', 'addc', 'subc'): return 0xb000 | {'round': 0, 'addc': 6, 'subc': 7}[m] << 8 | pair(x) << 4 | pair(y)
        if m in ALU:
            o = ALU.index(m) << 8
            if m == 'norm': return 0x9000 | o | reg(x) << 4 | pair(y)
            if isreg(y): return 0x9000 | o | pair(x) << 4 | (reg(y) if m in SHIFT else pair(y))
            if m == 'cmp': return 0xb000 | o | pair(x) << 4 | num(y, -8, 7) & 15
            if m in SHIFT: return 0xb000 | o | pair(x) << 4 | num(y, 0, 15)
    elif not form:
        if m in ('movl', 'movh'):
            v, hi = num(y, 0, 255), m == 'movh'
            if x[0] != '%': return 0x2000 | hi << 12 | reg(x) << 8 | v
            if x[1:] not in CSHORT: raise ValueError('%s cannot load %s' % (m, x))
            return 0xd000 | hi << 11 | CSHORT[x[1:]] << 8 | v
        if m == 'mov':
            for s, o, r in (x, 0xba00, y), (y, 0xb800, x):
                if s[0] == '%':
                    if s[1:] not in CREG: raise ValueError('unknown register %s' % s)
                    return o | CREG.index(s[1:]) << 4 | reg(r)
            return 0xbc00 | reg(x) << 4 | reg(y) if isreg(y) else 0xa600 | reg(x) << 4 | num(y, -8, 7) & 15
        if m in BIT:
            o, b = 0xa800 | BIT.index(m) << 8, num(y, 0, 15)
            if x[0] != '%': return o | reg(x) << 4 | b
            if x[1:] not in CREG[:16]: raise ValueError('%s cannot reach %s' % (m, x))
            return o | 0x400 | CREG.index(x[1:]) << 4 | b
        if m == 'revb': return 0xc000 | reg(x) << 4 | num(y, 0, 15)
        if m == 'addsi': return 0xa000 | reg(x) << 4 | num(y, -8, 7) & 15
        if m in ALU:
            o = ALU.index(m) << 8 | reg(x) << 4
            if isreg(y): return 0x8000 | o | reg(y)
            if m in ('add', 'cmp'): return 0xa000 | o | num(y, -8, 7) & 15
            if m in SHIFT: return 0xa000 | o | num(y, 0, 15)
    raise ValueError('no such instruction')


def firmware_names(prog='main'):
    out = {}
    for kind in 'names', 'globals':
        p = hcfg.SCT_ANNOT / prog / (kind + '.txt')
        for l in p.read_text().splitlines() if p.exists() else ():
            f = l.split('#')[0].split()
            if len(f) > 1: out[f[1]] = int(f[0], 16)
    return out


def assemble(source, org=0, names=None):
    """-> [(address, word, line number)], {label: address}. names: symbols known from outside."""
    ext, own, items, pc = dict(names or {}), {}, [], org

    def define(n, v, no):
        if n in own: raise ValueError('line %d: %s defined twice' % (no, n))
        own[n] = v
    lines = source.splitlines()
    for no, l in enumerate(lines, 1):
        l = re.split('[;#]', l)[0].strip()
        while k := re.match(r'([A-Za-z_]\w*):\s*', l):
            define(k[1], pc, no); l = l[k.end():]
        if not l: continue
        op, _, rest = l.partition(' ')
        try:
            if op == '.org': pc = value(rest, {**ext, **own}); continue
            if op == '.equ':
                n, v = rest.split(',', 1); define(n.strip(), value(v, {**ext, **own}), no); continue
        except ValueError as e: raise ValueError('line %d: %s' % (no, e)) from None
        items.append((pc, no, l, op, rest))
        pc += len(rest.split(',')) if op == '.word' else 2 if op in ('li', 'callp') else 1
    out, used, sym = [], {}, {**ext, **own}
    for pc, no, l, op, rest in items:
        try:
            if op == '.word':
                ws = [value(x, sym) for x in rest.split(',')]
                if any(not -0x8000 <= w <= 0xffff for w in ws): raise ValueError('word out of range')
            elif op == 'li':
                r, v = rest.split(',', 1)
                v = value(v, sym)
                if not -0x8000 <= v <= 0xffff: raise ValueError('%d does not fit 16 bits' % v)
                ws = [encode('movl %s,%d' % (r, v & 255)), encode('movh %s,%d' % (r, v >> 8 & 255))]
            elif op == 'callp':
                odd = value(rest, sym) - pc & 1
                ws = [encode('nop')] * odd + [encode('call ' + rest, pc + odd, sym)] + [encode('nop')] * (1 - odd)
            else: ws = [encode(l, pc, sym)]
            for i, w in enumerate(ws):
                if not 0 <= pc + i <= 0xffff or pc + i in used: raise ValueError('address %x used twice or too big' % (pc + i))
                used[pc + i] = 1
                out.append((pc + i, w & 0xffff, no))
        except ValueError as e: raise ValueError('line %d: %s: %s' % (no, l, e)) from None
    return out, own


def selftest():
    import binascii
    import random
    from zsp400emu import SMODE, Zsp
    known = '''8019 add r1,r9|9064 add.e r7r6,r5r4|a0cd addsi r12,-0x3|ac29 bitc %imask,0x9|a15e cmp r5,-0x2|b12f cmp.e r3r2,-0x1
        5e04 dmac.b r0,r4|ee06 dmul.b r0,r6|e410 imul.a r1,r0|7411 ld r1,[r1+-0x4]|780d lddu r1r0,[r13]+2|7b4e lddu r5r4,[r14]-2
        7f4d ldu r4,[r13]-1|7cbc ldx r11,[r12+r13]|bb50 mov %cb0_end,r0|d159 movl %loop2,0x59|da00 movh %loop3,0x0|97d6 norm.e r13,r7r6
        eb48 psub.b r5r4,r9r8|b004 round.e r1r0,r5r4|9587 shra.e r9r8,r7|660c st r0,[r12+-0x2]|6e5c stu r5,[r12]-2|adfd bits %smode,0xd'''
    for t in re.split(r'[|\n]', known):
        w, _, t = t.strip().partition(' ')
        assert encode(t) == int(w, 16), t
    for t, pc in (('call 0x101', 0), ('bz 0x90', 0), ('mov r1,8', 0), ('ld r1,[r2+4]', 0), ('add.e r5,r2', 0), ('ldx r1,[r4+r6]', 0),
                  ('movl %tc,1', 0), ('add r16,r1', 0), ('br nowhere', 0), ('frob r1,r2', 0), ('shll r1,16', 0), ('mac r1,r2', 0)):
        try: encode(t, pc)
        except ValueError: continue
        raise AssertionError('accepted: ' + t)
    for src, want in (('callp f\nnop\nf: ret', [0xcf00, 0x1001, 0xcf00, 0xbf01]), ('callp f\nf: ret', [0x1001, 0xcf00, 0xbf01])):
        assert [w for _, w, _ in assemble(src, 100)[0]] == want
    print('ok: known words; bad operands rejected')

    code, sym = assemble((hcfg.ROOT / 'tools/sct_asm/zsp_crc16.s').read_text(), 0x9001)
    rnd = random.Random(1)
    for n in [0, 1, 2] + [rnd.randrange(3, 80) for _ in range(60)]:
        z = Zsp([0] * 65536, [0] * 65536)
        for a, w, _ in code: z.i[a] = w
        for k in range(16): z.r[k] = rnd.randrange(65536)
        z.r[12] = 0x7000
        z.c[0], z.c[SMODE] = rnd.randrange(64), rnd.choice((0, 4, 8, 12))        # must not depend on the modes
        ws, init = [rnd.randrange(65536) for _ in range(n)], rnd.randrange(65536)
        z.d[0x5000:0x5000 + n] = ws
        r, c, d = list(z.r), list(z.c), list(z.d)
        got = z.call(sym['crc16'], 0x5000, n, init)
        assert got == binascii.crc_hqx(b''.join(w.to_bytes(2, 'big') for w in ws), init)
        assert z.d == d and all(z.r[k] == r[k] for k in range(16) if k not in (4, 5, 6, 13))
        assert [k for k in range(32) if z.c[k] != c[k] and k not in (5, 6, 17)] == []   # loop0 loop1 rpc
    print('ok: zsp_crc16.s = binascii.crc_hqx (63 buffers), saves what the firmware expects')

    from concurrent.futures import ThreadPoolExecutor
    import json
    import urllib.request

    def get(prog, ep, args=''):
        with urllib.request.urlopen('http://127.0.0.1:8083/%s?program=%s%s' % (ep, prog, args), timeout=60) as r:
            return json.load(r)['data']['items']
    try: progs = {p: get(p, 'function_bodies', '&limit=9999') for p in ('main', 'voc', 'alt', 'boot')}
    except OSError: return print('skip: the baseband Ghidra service does not run (scripts/sct start)')
    count, bad = 0, []
    with ThreadPoolExecutor(4) as ex:
        for p, fs in progs.items():
            for items in ex.map(lambda f: get(p, 'disassemble', '&address=' + f['address']), fs):
                for i in items:
                    w = int.from_bytes(bytes.fromhex(i['bytes']), 'little')
                    try: v = encode(i['text'], int(i['address'], 16))
                    except ValueError as e: v = e
                    count += 1
                    if v != w and not (v == 0xcf00 and w >> 8 == 0xcf): bad.append((p, i['address'], '%04x' % w, i['text'], v))
    assert count > 100000 and not bad, (count, len(bad), bad[:5])
    print('ok: %d firmware instructions reassemble to the same words' % count)


def main():
    if len(sys.argv) == 2 and sys.argv[1] == 'selftest': return selftest()
    if len(sys.argv) not in (2, 3) or sys.argv[1].startswith('-'): sys.exit(__doc__)
    src = pathlib.Path(sys.argv[1]).read_text()
    try: code, _ = assemble(src, int(sys.argv[2], 16) if len(sys.argv) > 2 else 0, firmware_names())
    except ValueError as e: sys.exit('%s: %s' % (sys.argv[1], e))
    lines, last = src.splitlines(), None
    for a, w, no in code:
        print(('%04x %04x  %s' % (a, w, lines[no - 1].rstrip() if no != last else '')).rstrip())
        last = no


if __name__ == '__main__':
    main()
