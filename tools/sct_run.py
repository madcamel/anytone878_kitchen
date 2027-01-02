#!/usr/bin/env python3
"""Run our own ZSP400 code on the SCT3258 baseband (V2.01.07BA). Everything is in RAM: the MCU sends the chip a boot
loader at every reset, and this resets the chip and sends it a copy that also carries tools/sct_asm/sct_ram.s. Nothing is
written to the radio's or the chip's flash; switching the radio off and on brings back the stock state.

  sct_run.py rehearse          the whole boot and the calls below in the emulator, without a radio
  sct_run.py boot [--stock]    reset the chip and boot it with our code (--stock: with the unchanged loader)
  sct_run.py check             compare our code on the chip with what was built, then run CRC-16s and code writes
  sct_run.py try [--stock]     boot and check under tools/watchdog.py: the radio power cycles itself afterwards
  sct_run.py call FN [ARG..]   call code at FN (hex, or a name) with up to 3 register arguments and a stack one

Needs the debug channel and a radio on standby. Never transmits, and don't key the radio after `boot`: the MCU hangs,
with the stock loader too, until it is power cycled. Restart it first (tools/watchdog.py restart). How it works: docs/sct3258/INTERFACE.md section 7."""
import binascii
import random
import struct
import sys
import time

import hcfg
import sct_fwunpack as fw
from sct_peek import BOOT_WRITE, HOOK_FID, HOOK_PTR, SCRATCH, TX_FLAG, UNLOCK, Peeker
from zsp400asm import assemble, firmware_names

VERSION = 'V2.01.07BA'
JUMP, JUMP_WORD = 0xfa98, 0xa770                # the loader's `call r7` to the program it loaded
MONITOR = 0xf81c, 0xf924                        # its debug monitor, never called
FREE = 0x0088, 0x02d3                           # the main program's copy of the monitor
STUB = 0x2aec                                   # the unused field's stock handler
BUF = 0x6b10                                    # data memory for arguments, after the mailbox

# MCU (V4.00)
LINK_GPIO, RESET_BEGIN, RESET_RELEASE, HPI_IDLE = 0x08081fa0, 0x080820ec, 0x0808216a, 0x08087150
STATE_CLEAR, STEP_RUN, READ_BYTE, GPIOD_IDR, GPIOD_BRR = 0x08089f62, 0x0808a1d6, 0x0808711a, 0x40011408, 0x40011414
PC_MODE, LOADED, INIT_FLAGS, INIT_STEPS, INIT_BUSY = 0x200010d4, 0x200011cc, 0x20001212, 0x20001200, 0x2000120f


def build():
    """-> 1024 loader words with our code in them, {name: chip address}, {address: resident word}"""
    src = ''.join((hcfg.ROOT / 'tools/sct_asm' / f).read_text() + '\n' for f in ('sct_ram.s', 'zsp_crc16.s')) + 'end:\n'
    code, sym = assemble(src, names=firmware_names())
    code = {a: w for a, w, _ in code}
    res = {a: w for a, w in code.items() if a < 0xf800}
    assert sorted(res) == list(range(FREE[0], sym['end'])) and sym['end'] <= FREE[1], 'resident part too big'
    ldr = list(fw.loader_words(hcfg.fw_path('uv')))
    assert ldr[JUMP - 0xf800] == JUMP_WORD, 'not the loader we know'
    new = {a: w for a, w in code.items() if a >= 0xf800}
    new.update({sym['blob'] + i: res[a] for i, a in enumerate(sorted(res))})
    assert min(new) == MONITOR[0] and max(new) < MONITOR[1], 'the monitor area is too small'
    new[JUMP] = sym['install'] - JUMP & 0xfff                           # br install
    for a, w in new.items(): ldr[a - 0xf800] = w
    return ldr, sym, res


def packed(ldr):
    """Loader words -> the 2048 bytes the MCU sends."""
    return b''.join((w if i < fw.LOADER_PLAIN else w ^ fw.LOADER_XOR).to_bytes(2, 'little') for i, w in enumerate(ldr))


class Emulated:
    """The chip after booting `ldr` in the emulator, with the calls of `Chip`."""
    def __init__(self, ldr):
        from zsp400emu import Zsp
        raw = packed(ldr)
        mem = [0] * 0xf800 + [raw[i] | raw[i + 1] << 8 for i in range(0, 2048, 2)] + [0] * 0x400
        z = self.z = Zsp(mem, [0] * 65536)
        flash = iter([0x4353, 0] + fw.stitch(fw.load(hcfg.sct_fw_path()), fw.STREAMS['main']))

        def read(z):
            for k in range(z.r[4]): z.d[z.r[5] + k & 0xffff] = next(flash)

        def descramble(z):                                              # (address, count, is_data, mode, 1)
            m, a, n = z.d if z.r[6] else z.i, z.r[4], z.r[5]
            m[a:a + n] = fw.decrypt({3: 0xa88c, 2: 0xa88a}[z.d[z.r[12] + 1]], m[a:a + n])
        z.hooks = {0xf998: lambda z: None, 0xf9b0: read, 0xf9ec: lambda z: None, 0xfb9c: descramble}
        pc = 0xf800
        # The stub's loads and stores with smode bits 4 and 5 go to code memory, as on the chip.
        steps = 0
        while pc != 0x0800:
            steps += 1
            if steps > 3_000_000: raise SystemExit('the loader does not finish: at %04x' % pc)
            if pc in z.hooks: z.hooks[pc](z); pc = z.c[17]
            else: pc = z.execute(z.i[pc], pc)
        z.hooks = {}
        self.sp = z.r[12] = 0x7b7e

    def poke(self, a, ws): self.z.d[a:a + len(ws)] = ws
    def peek(self, a, n): return self.z.d[a:a + n]

    def handler(self, pc):
        before = [self.z.r[k] for k in (0, 1, 2, 3, 7, 8, 9, 10, 11, 12, 14, 15)], [self.z.c[k] for k in (0, 2, 5, 6, 15)]
        self.z.steps = 0
        self.z.call(pc)
        smode = self.z.c[15] & ~0x200                                   # the cache bit toggles
        after = [self.z.r[k] for k in (0, 1, 2, 3, 7, 8, 9, 10, 11, 12, 14, 15)], [self.z.c[k] for k in (0, 2, 5, 6)] + [smode]
        before[1][-1] &= ~0x200
        assert before == after, 'a saved register changed'
        return self.z.r[4]


class Chip:
    """The chip in the radio."""
    def __init__(self, guard=False):
        from radio import Radio
        from watchdog import Guarded
        self.r = Guarded() if guard else Radio(timeout=3)
        if self.r.peek(TX_FLAG, 1) != b'\0': raise SystemExit('radio is transmitting: stop TX and retry')
        self.p = Peeker(self.r)
        self.armed = None

    def need_version(self):
        v = self.p.version()
        if v != VERSION: raise SystemExit('baseband answers %s, this needs %s' % (v, VERSION))

    def ready(self):
        return not self.r.peek(GPIOD_IDR, 1)[0] & 0x20                  # HOBIB, active low

    def boot(self, ldr):
        r, raw = self.r, packed(ldr)
        for _ in range(8):                      # an MCU waiting for a chip that does not answer keeps the lock: end that
            r.poke(INIT_STEPS, b'\0')
            try: self.p._acquire(); break
            except SystemExit: pass
        else: raise SystemExit('the MCU does not release the chip')
        try:
            # As at power-up. LINK_GPIO makes the boot strap PC12 an output again, which RESET_RELEASE undoes; without
            # it the chip starts in another mode and the MCU hangs in its first read.
            r.poke(PC_MODE, b'\1')             # stops the radio's task switching, so nothing else uses the bus
            r.call(LINK_GPIO); time.sleep(.4); r.call(RESET_BEGIN); r.call(RESET_RELEASE)
            r.call(HPI_IDLE)
            for i in range(0, len(raw), 512):
                part = raw[i:i + 512]
                r.poke(SCRATCH, part)
                assert bytes(r.peek(SCRATCH, len(part))) == part
                r.call(BOOT_WRITE, SCRATCH, len(part))
            # The data-ready line is low from the reset on and means nothing until the loader runs. It goes high, and
            # low again with the reply once the program is loaded, after about 2 s. The stock receive loop never ends
            # if the line stays low, so do this part from here.
            t0, got, high = time.time(), b'', False
            while time.time() - t0 < 8 and b'\x17\x01' not in got:
                if not self.ready(): high = True
                elif high: got += bytes([r.call(READ_BYTE)[0] & 255])
            print('reply after %.1f s: %s' % (time.time() - t0, got.hex(' ') or 'none'))
            if b'\x17\x01' not in got or self.ready():
                r.poke(GPIOD_BRR, struct.pack('<I', 0x40), any_addr=True)           # hold the chip in reset
                raise SystemExit('the chip did not boot; it is held in reset now: tools/watchdog.py restart')
            r.poke(LOADED, b'\1')
            r.call(STATE_CLEAR)
            r.poke(INIT_BUSY, b'\0')
            r.poke(INIT_FLAGS, b'\0\0')
            r.poke(PC_MODE, b'\0')
            r.poke(INIT_STEPS, b'\x7c')          # the rest of the stock start-up: codec, overlays, gains, filters
            t0 = time.time()
            while r.peek(INIT_STEPS, 1) != b'\0' and time.time() - t0 < 10: r.call(STEP_RUN)
            print('start-up steps left: %02x after %.1f s' % (r.peek(INIT_STEPS, 1)[0], time.time() - t0))
        finally:
            r.call(UNLOCK, self.p.sem)
        return True

    def poke(self, a, ws):
        for i, w in enumerate(ws):
            if self.p.write_word(a + i, w) != 0: raise SystemExit('write of data:%04x not accepted' % (a + i))

    def peek(self, a, n):
        out = [self.p.read_word(a + i) for i in range(n)]
        if None in out: raise SystemExit('no answer reading data:%04x' % (a + out.index(None)))
        return out

    def handler(self, pc):
        if self.armed != pc:
            self.poke(HOOK_PTR, [pc])
            if self.peek(HOOK_PTR, 1) != [pc]: raise SystemExit('handler pointer did not take')
            self.armed = pc
        return self.p.write_field(HOOK_FID, bytes(5), 2)

    def close(self):
        if self.armed: self.poke(HOOK_PTR, [STUB])
        self.armed = None


class Runner:
    def __init__(self, chip, sym): self.chip, self.sym, self.mbox = chip, sym, sym['MBOX']

    def call(self, fn, *args):
        """-> r4, r5 returned by the function (address or name)."""
        fn = self.sym[fn] if isinstance(fn, str) else fn
        self.chip.poke(self.mbox, [fn] + [a & 0xffff for a in args] + [0] * (4 - len(args)) + [0xdead, 0xdead])
        st = self.chip.handler(self.sym['run'])
        if st != 0: raise SystemExit('call of %04x: status %s' % (fn, st))
        return self.chip.peek(self.mbox + 5, 2)

    def code_read(self, a, n):
        self.call('code_read', BUF, a, n)
        return self.chip.peek(BUF, n)

    def code_write(self, a, ws):
        self.chip.poke(BUF, ws)
        self.call('code_write', a, BUF, len(ws))


def check(run, res):
    a0, n = min(res), len(res)
    got = sum((run.code_read(a, min(24, a0 + n - a)) for a in range(a0, a0 + n, 24)), [])
    bad = [a0 + i for i, w in enumerate(got) if w != res[a0 + i]]
    print('resident code read back: %d words, %d differ' % (n, len(bad)))
    rnd, ok = random.Random(3), not bad
    for k in range(12):
        ws, init = [rnd.randrange(65536) for _ in range((0, 1, 2, 40)[k] if k < 4 else rnd.randrange(3, 24))], rnd.randrange(65536)
        run.chip.poke(BUF, ws)
        want = binascii.crc_hqx(struct.pack('>%dH' % len(ws), *ws), init)
        got = run.call('crc16', BUF, len(ws), init)[0]
        ok &= got == want
        print('crc16 of %2d words: %04x %s' % (len(ws), got, 'ok' if got == want else 'WRONG, want %04x' % want))
    # A function written into code memory while the program runs, twice at the same place: the second must not run stale
    slot = run.sym['end'] + 1 & ~1
    for src, f in (('add r4,r5\nxor r4,r6\nret', lambda a, b, c: (a + b ^ c) & 0xffff), ('sub r4,r6\nand r4,r5\nret', lambda a, b, c: a - c & b)):
        run.code_write(slot, [w for _, w, _ in assemble(src, slot)[0]])
        for _ in range(3):
            v = [rnd.randrange(65536) for _ in range(3)]
            got = run.call(slot, *v)[0]
            ok &= got == f(*v)
            print('new function %-28s %04x %s' % (src.split('\nret')[0].replace('\n', '; '), got, 'ok' if got == f(*v) else 'WRONG'))
    print('OK' if ok else 'FAILED')
    return ok


def main():
    a = sys.argv[1:]
    if not a or a[0] not in ('rehearse', 'boot', 'check', 'try', 'call'): sys.exit(__doc__)
    ldr, sym, res = build()
    if a[0] == 'rehearse':
        print('resident: %d words at %04x-%04x' % (len(res), min(res), max(res)))
        e = Emulated(ldr)
        stock = Emulated(fw.loader_words(hcfg.fw_path('uv')))
        ours = set(res) | set(range(*MONITOR)) | {JUMP}
        diff = [k for k in range(0x10000) if e.z.i[k] != stock.z.i[k] and k not in ours] \
            + [k for k in range(0x7a00) if e.z.d[k] != stock.z.d[k]]
        print('code and data after the boot, against the stock loader: %d words differ outside our own' % len(diff))
        sys.exit(0 if check(Runner(e, sym), res) and not diff else 1)
    c = Chip(guard=a[0] == 'try')
    if a[0] in ('boot', 'try'):
        ok = c.boot(fw.loader_words(hcfg.fw_path('uv')) if '--stock' in a else ldr)
        v = c.p.version() if ok else None
        print('version after the boot:', v)
        if a[0] == 'boot' or '--stock' in a or v != VERSION: sys.exit(0 if v == VERSION else 1)
        a[0] = 'check'
    c.need_version()
    try:
        run = Runner(c, sym)
        if a[0] == 'check': sys.exit(0 if check(run, res) else 1)
        names = {**firmware_names(), **sym}
        v = [names[x] if x in names else int(x, 16) for x in a[1:]]
        print('r4 = %04x  r5 = %04x' % tuple(run.call(*v)))
    finally:
        c.close()


if __name__ == '__main__':
    main()
