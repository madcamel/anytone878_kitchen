#!/usr/bin/env python3
"""taskmap.py : every RTOS task on the running radio: priority, control block, saved stack pointer, and the calls it waits in.

Never writes. The calls are return addresses found on the task's stack, innermost first, without the OS's own functions; a stale
one can show up among them. Names are the nearest named function before the address."""
import bisect
import struct

from radio import Radio, names

FRAME = 0x40                                 # R4-R11, then R0-R3, R12, LR, PC, xPSR, saved by the context switch
DEPTH, SHOW = 240, 4


def main():
    flash = sorted((a, n) for n, a in names().items() if 0x08004000 <= a < 0x080A0000)      # code only

    def name(a):
        if a >= 0x080E7800: return "mod code %08x" % a
        i = bisect.bisect_right(flash, (a, "~")) - 1
        return "%s+%x" % (flash[i][1], a - flash[i][0]) if i >= 0 else "%08x" % a

    def after_call(r, a):
        """Is the instruction before this address a BL or BLX?"""
        h = struct.unpack("<HH", r.peek(a - 4, 4, raw=True))
        return h[0] >> 11 == 0x1E and h[1] >> 14 == 3 or h[1] & 0xFF87 == 0x4780

    r = Radio()
    try:
        tbl = struct.unpack("<64I", r.peek("OSTCBPrioTbl", 256))
        if r.fw_model != "uv": flash = []                   # the other model's code addresses: shown as numbers
        print("prio  TCB       SP        waits in")
        for prio, tcb in enumerate(tbl):
            if not 0x20000000 <= tcb < 0x20018000: continue
            sp, = struct.unpack("<I", r.peek(tcb, 4, raw=True))
            calls = []
            for v in struct.unpack("<%dI" % (DEPTH // 4), r.peek(sp + FRAME, DEPTH, raw=True)):
                a = v & ~1
                if v & 1 and 0x08004000 < a < 0x08100000 and len(calls) < SHOW and after_call(r, a):
                    n = name(a)
                    if not n.startswith("OS"): calls.append(n)
            print("%4d  %08x  %08x  %s" % (prio, tcb, sp, " < ".join(calls) or "-"))
    finally:
        r.close()


if __name__ == "__main__":
    main()
