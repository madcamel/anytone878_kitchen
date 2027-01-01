#!/usr/bin/env python3
"""SCT3258 baseband counterpart of radio.py's peek / poke / call: read the chip's own DATA memory,
write it, and call a resident chip routine, all from the MCU over the USB debug channel, via host
field 0x3F (docs/sct3258/INTERFACE.md §7). The SCT3258 is the radio's offline DMR modem chip; it has
no network of its own. Reads change nothing. Writes happen only with --poke-test, --call-test or an
explicit ADDR=VAL; they are RAM-only (a power cycle undoes them) but have no range check on the chip,
so a bad address can crash the baseband. Never transmits, never reboots.

Why it can't use the stock sct_msg_* path: FID 3F's entry in the MCU field-length table
(0x080DE48A) is 0, and sct_msg_send's *read* path hardcodes 0 payload bytes for 3F — so the
stock API sends the FID with no address. We therefore hand-build the packet and stream it with
sct_boot_write_buf (the "hand-built packet bypasses the length table" route from §8), then read
the reply out of sct_rxbuf exactly as sctprobe.py does.

Default: read the chip's field-descriptor table at data:0x16D8, whose first three words are the
ground-truth signature 0x0000 0x0003 0x0002 (entry 0 = FID 00, write-len 3, read-len 2). A match
proves three things at once: the debug channel reaches the chip, FID 3F really is a general-purpose data
read (no gate flag, no prior command), and the field table is where our notes say. The table is the same in
05NJ and 07BA, so it does not identify the version: every run first asks the chip for that (FID 0x32) and
prints it. --poke-test and --call-test use addresses from VERSIONS and refuse a version not listed there;
addresses you type yourself must come from notes for the version printed (annotations/sct3258 = 07BA).

  tools/sct_peek.py                 # signature self-test at 0x16D8 (pass/fail)
  tools/sct_peek.py 16d8 16d9 16da  # peek: read specific data-memory words (hex)
  tools/sct_peek.py 2f3b +32        # peek a run: 32 consecutive words from 0x2f3b (task_table in 07BA)
  tools/sct_peek.py --poke-test     # poke: write patterns to a word the firmware never reads, restore it
  tools/sct_peek.py --call-test     # call: invoke a resident chip routine via an unused field-handler slot
  tools/sct_peek.py 3f80=00ff       # poke one word, then read it back

Requires: radio idle on standby, the debug-channel firmware (patches/mkpatch_debug.py), and the
scratch window hcfg.SCRATCH unused by mods. One word per request; keep the radio off TX.
-v prints every packet received.
"""
import re
import struct
import sys
import time

import hcfg
from radio import Radio

# --- MCU entry points and globals (D878UV V4.00), all also used by tools/sctprobe.py ----------
SEM_PTR      = 0x2000116C        # -> uC/OS mutex guarding the HPI bus (shared with the DMR task)
LOCK         = 0x08096988        # pend(sem): returns &0xffff truthy once held
UNLOCK       = 0x08096C1C        # post(sem)
RX_POLL      = 0x080872EC        # sct_rx_poll: pump HPI RX, store a packet in sct_rxbuf, return count
BOOT_WRITE   = 0x0808713E        # sct_boot_write_buf(ptr, len): stream raw bytes to the chip over HPI
SCT_RXBUF    = 0x2000F6A0        # where sct_rx_poll leaves a received packet
NFIELDS      = 0x2000F8FC        # sct_msg.nfields (cleared so a stray build doesn't leak into ours)
TX_FLAG      = 0x200001B1        # 1 while the radio is transmitting
SCRATCH      = hcfg.SCRATCH      # our packet staging buffer

PREAMBLE = bytes([0x84, 0xA9, 0x61])   # the MCU's own host-packet framing; chip scans for 0x61
TYPE_READ = 0x23                       # bit5 (0x20) = read request; low bits are ignored by the chip
TYPE_WRITE = 0x03                      # same without bit5
HOOK_FID = 0x74                        # stub field the stock MCU cannot send (length-table entry 0)
HOOK_PTR = 0x16C4                      # its write handler, d1658[108]; 5 payload bytes
# Addresses that move between firmware versions. word: report_field_mask, stored at init and by FID 1D, never
# read. Code: stub = return 1, ret0 = return 0, poke = fid3f_poke_data. err: how the chip reports a handler's
# `return 1` (05NJ turns nearly every error into 6). The tests passed on D878UV hardware with both versions.
VERSIONS = {
    'V2.01.05NJ': dict(word=0x4025, stub=0x2B48, ret0=0x26B2, poke=0x2D9C, err=6),
    'V2.01.07BA': dict(word=0x3F80, stub=0x2AEC, ret0=0x2654, poke=0x2D62, err=1),
}


def build_field(type_, fid, data=b''):
    """84 A9 61 <lenhi=0> <lenlo> <TYPE> <FID> <data>, padded to even length. lenlo counts field bytes
    only (FID + data), matching sct_msg_send's accounting."""
    pkt = PREAMBLE + bytes([0x00, 1 + len(data), type_, fid]) + data
    return pkt + b'\0' * (len(pkt) & 1)


def build_packet(addr, val=None):
    """A FID 3F request, data <addr BE16> [<val BE16>]; a write if val is given."""
    if val is None:
        return build_field(TYPE_READ, 0x3F, struct.pack('>H', addr))
    return build_field(TYPE_WRITE, 0x3F, struct.pack('>HH', addr, val))


def find_reply(rep, type_, fid, size):
    """Data bytes of the packet in rep with this TYPE, FID and data size, or None. One buffer can hold
    several packets: the chip's own reports land before or after our reply."""
    head = PREAMBLE + bytes([0x00, size + 1, type_, fid])
    i = rep.find(head)
    d = rep[i + len(head):i + len(head) + size]
    return d if i >= 0 and len(d) == size else None


def parse_reply(rep):
    """-> the 16-bit word the chip returned for a 3F read, or None. Reply field is `3F hi lo`."""
    d = find_reply(rep, TYPE_READ, 0x3F, 2)
    return None if d is None else d[0] << 8 | d[1]


def parse_version(rep):
    """-> the firmware version string in a FID 0x32 reply (`32 <n> <ascii>`), or None."""
    m = re.search(rb'\x84\xa9\x61\x00.[\x00-\xff]\x32(.)(V[\w.]+)', rep, re.S)
    return m[2][:m[1][0]].decode() if m else None


class Peeker:
    def __init__(self, r, verbose=False):
        self.r = r
        self.verbose = verbose
        self.sem = struct.unpack('<I', r.peek(SEM_PTR, 4))[0]

    def _acquire(self):
        for _ in range(200):
            if self.r.call(LOCK, self.sem)[0] & 0xffff:
                return
            time.sleep(.01)
        raise SystemExit('could not take the SCT HPI lock (radio busy with a DMR call?)')

    def _transact(self, pkt, accept, wait):
        """Send pkt and poll until accept(reply) is not None. Other packets (the chip's own reports)
        can arrive first and are skipped."""
        self._acquire()
        try:
            self.r.call(RX_POLL)                       # discard anything already queued
            self.r.poke(SCT_RXBUF, bytes(48))          # clear the reply slot
            self.r.poke(NFIELDS, b'\0\0')              # keep stray stock builds out of our buffer
            self.r.poke(SCRATCH, pkt)
            self.r.call(BOOT_WRITE, SCRATCH, len(pkt))
            t0 = time.time()
            while time.time() - t0 < wait:
                if self.r.call(RX_POLL)[0]:
                    rep = self.r.peek(SCT_RXBUF, 48)
                    if self.verbose:
                        print('   rx', rep[:16].hex(' '))
                    got = accept(rep)
                    if got is not None:
                        return got
                    self.r.poke(SCT_RXBUF, bytes(48))
                time.sleep(.005)
            return None
        finally:
            self.r.call(UNLOCK, self.sem)

    def read_word(self, addr, wait=0.5):
        return self._transact(build_packet(addr), parse_reply, wait)

    def version(self, wait=0.5):
        return self._transact(build_field(TYPE_READ, 0x32), parse_version, wait)

    def write_field(self, fid, data, wait=0.5):
        """Send one write field. -> status byte if the chip echoed the field (0 = accepted), or
        ('err', code) for a 17 xx error reply (a stub FID gives VERSIONS' err), or None if silent."""
        def ack(rep):
            d = find_reply(rep, TYPE_WRITE, fid, 1)
            if d is not None:
                return d[0]
            e = find_reply(rep, 0x03, 0x17, 1)        # 17 xx error field
            return ('err', e[0]) if e is not None else None
        return self._transact(build_field(TYPE_WRITE, fid, data), ack, wait)

    def write_word(self, addr, val, wait=0.5):
        return self.write_field(0x3F, struct.pack('>HH', addr, val), wait)


def poke_test(p, v):
    """Poke patterns to the version's test word, reading it and both neighbours back each time; always restore."""
    TEST_WORD = v['word']
    around = [TEST_WORD - 1, TEST_WORD, TEST_WORD + 1]
    before = [p.read_word(a) for a in around]
    print('before   ', ' '.join('----' if g is None else '%04x' % g for g in before))
    if None in before:
        raise SystemExit('no baseline, nothing written')
    ok = True
    try:
        for pat in (0xA55A, 0x5AA5, 0x1234):
            st = p.write_word(TEST_WORD, pat)
            got = [p.read_word(a) for a in around]
            good = got == [before[0], pat, before[2]]
            ok &= good
            print('wrote %04x' % pat, ' '.join('----' if g is None else '%04x' % g for g in got),
                  ' status', st, 'ok' if good else 'MISMATCH')
    finally:
        p.write_word(TEST_WORD, before[1])
        back = p.read_word(TEST_WORD)
        print('restored ', '----' if back is None else '%04x' % back)
    ok &= back == before[1]
    print('FID 3F write @ data:%04x:' % TEST_WORD, 'CONFIRMED' if ok else 'FAILED')
    return ok


def call_test(p, v):
    """Point HOOK_FID's (unused) field handler at a resident chip routine and send the field, so the
    chip runs that routine — the chip-side equivalent of radio.py's `call`. First a `return 0` routine
    (its ack must change from an error to 00), then the poke routine (TEST_WORD must take the value we pass in
    the field). Always restores both words."""
    TEST_WORD, CODE_STUB, CODE_RET0, CODE_POKE = v['word'], v['stub'], v['ret0'], v['poke']
    if [p.read_word(HOOK_PTR), p.read_word(0x181C), p.read_word(0x181D)] != [CODE_STUB, HOOK_FID, 6]:
        raise SystemExit('handler table is not as expected, nothing written')
    old = p.read_word(TEST_WORD)
    if old is None:
        raise SystemExit('no baseline, nothing written')
    val = old ^ 0xA55A
    args = struct.pack('>HHB', TEST_WORD, val, 0)
    ok = True

    def step(name, code, want_st, want_word):
        nonlocal ok
        if code is not None:
            p.write_word(HOOK_PTR, code)
            if p.read_word(HOOK_PTR) != code:
                raise SystemExit('handler pointer did not take')
        st, w = p.write_field(HOOK_FID, args), p.read_word(TEST_WORD)
        good = (st, w) == (want_st, want_word)
        ok &= good
        shown = '--' if st is None else (str(st) if isinstance(st, tuple) else '%02x' % st)
        print('%-22s ack %-9s data:%04x = %s  %s' % (name, shown, TEST_WORD,
              '----' if w is None else '%04x' % w, 'ok' if good else 'UNEXPECTED'))
    try:
        step('stock stub', None, ('err', v['err']), old)
        step('-> %04x (return 0)' % CODE_RET0, CODE_RET0, 0, old)
        step('-> %04x (poke)' % CODE_POKE, CODE_POKE, 0, val)
    finally:
        p.write_word(HOOK_PTR, CODE_STUB)
        p.write_word(TEST_WORD, old)
        back = p.read_word(HOOK_PTR), p.read_word(TEST_WORD)
        print('restored:', back == (CODE_STUB, old))
    step('stock stub again', None, ('err', v['err']), old)
    ok &= back == (CODE_STUB, old)
    print('resident chip call:', 'CONFIRMED' if ok else 'FAILED')
    return ok


def parse_targets(argv):
    """Accept bare hex words and a `+N` run length, e.g. `3022 +32` or `16d8 16d9 16da`."""
    out = []
    for a in argv:
        if a.startswith('+'):
            if not out:
                raise SystemExit('`+N` must follow a start address')
            start = out[-1]
            out += [start + i for i in range(1, int(a[1:], 0))]
        else:
            out.append(int(a, 16))
    return out


def main():
    args = sys.argv[1:]
    if '-h' in args or '--help' in args:
        sys.exit(__doc__)
    verbose = '-v' in args
    args = [a for a in args if a != '-v']
    r = Radio()
    if r.peek(TX_FLAG, 1) != b'\0':
        raise SystemExit('radio is transmitting — stop TX and retry')
    p = Peeker(r, verbose)
    ver = p.version()
    print('baseband firmware:', ver or 'no answer to the version query')

    if not args:                            # default: the d16d8 signature self-test
        want = [0x0000, 0x0003, 0x0002]
        got = [p.read_word(0x16D8 + i) for i in range(3)]
        shown = ' '.join('----' if g is None else '%04x' % g for g in got)
        print('field table @ data:16d8 =', shown, '  expected 0000 0003 0002')
        ok = got == want
        print('FID 3F read:', 'CONFIRMED — general-purpose data read works'
              if ok else 'no / unexpected — see docs/sct3258/INTERFACE.md §7 before trusting it')
        sys.exit(0 if ok else 1)

    if args in (['--poke-test'], ['--call-test']):
        if ver not in VERSIONS:
            raise SystemExit('no test addresses for this version, nothing written')
        test = poke_test if args == ['--poke-test'] else call_test
        sys.exit(0 if test(p, VERSIONS[ver]) else 1)

    if len(args) == 1 and '=' in args[0]:
        addr, val = (int(x, 16) for x in args[0].split('='))
        st = p.write_word(addr, val)
        got = p.read_word(addr)
        print('data:%04x <- %04x  status %s, reads back %s'
              % (addr, val, st, '----' if got is None else '%04x' % got))
        sys.exit(0 if got == val else 1)

    for addr in parse_targets(args):
        w = p.read_word(addr)
        print('data:%04x = %s' % (addr, '----  (no reply)' if w is None else '%04x' % w))


if __name__ == '__main__':
    main()
