#!/usr/bin/env python3
"""Show scan lists, or set their Revert Channel, over the stock PC link (PROGRAM session: the radio
reboots at the end of each run).

  scanlist.py show                       list the scan lists in use: name, revert, priority, members
  scanlist.py revert VALUE [N..] --yes   set Revert Channel on lists N.. (1-based; default: all in use)

Revert Channel (scan list header +0xE; ptt_press -> FUN_080639c2 switches on it during a memory scan):
  0 Selected, 1 Selected + TalkBack, 2 Priority Ch 1, 3 Priority Ch 2, 4 Last Called, 5 Last Used,
  6 Priority Ch 1 + TalkBack, 7 Priority Ch 2 + TalkBack.

Layout (docs/ref/anytone-flash-tools/at-d878uv_memory.md): list n (0-based) at
0x01080000 + (n // 16) * 0x40000 + (n % 16) * 0x200, 0x90 bytes; members u16 at +0x20, 0xFFFF empty.
Writing uses the CPS `W` path: every W to a 128 KB slot goes to the inactive bank of its A/B pair, the
first one erases it, and END commits + syncs + reboots. So the whole slot is resent (non-blank pages),
with the 12 bank-marker bytes at the end as 0xFF (the radio writes its own). A copy of each slot as read
is kept in out/scanlist/ before anything is written.
"""
import sys, time, struct, argparse

import hcfg
from radio import Radio, ACK

BASE, SLOT, PAGE, MARK = 0x01080000, 0x20000, 0x800, 12
NLISTS, REV = 250, 0x0E
NAMES = ["Selected", "Selected+TalkBack", "Prio1", "Prio2", "Last Called", "Last Used",
         "Prio1+TalkBack", "Prio2+TalkBack"]


def list_addr(n):
    return BASE + (n // 16) * 0x40000 + (n % 16) * 0x200


def read_span(r, addr, n):
    return b"".join(r.read(addr + o, min(255, n - o)) for o in range(0, n, 255))


def scan(r):
    out = {}
    for n in range(NLISTS):
        h = read_span(r, list_addr(n), 0x84)
        if h[:0x20].count(0xFF) == 0x20 or h[0x20:0x84].count(0xFF) == 0x64:
            continue  # erased, or no members
        out[n] = h
    return out


def show(lists):
    for n, h in lists.items():
        name = h[0x0F:0x1F].split(b"\0")[0].decode("ascii", "replace")
        mem = [m for m in struct.unpack("<50H", h[0x20:0x84]) if m != 0xFFFF]
        rv = h[REV]
        print("%3d  %-16s revert %d (%s)  prio %d  %d channels"
              % (n + 1, name, rv, NAMES[rv] if rv < 8 else "?", h[1], len(mem)))


def w16(r, addr, data):
    body = struct.pack(">IB", addr, 16) + data
    pkt = b"W" + body + bytes([sum(body) & 0xFF, ACK])
    for _ in range(3):  # a repeat of the last address is acked without writing, so retry is safe
        if r.xfer(pkt, 1) == b"\x06":
            return
        time.sleep(0.05)
    raise IOError("W %08x not acked" % addr)


def write_slot(r, s, d):
    sent = False
    for p in range(0, SLOT, PAGE):
        pg = d[p:p + PAGE]
        if pg.count(0xFF) == PAGE and (sent or p < SLOT - PAGE):
            continue
        sent = True
        for o in range(0, PAGE, 16):
            w16(r, s + p + o, pg[o:o + 16])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["show", "revert"])
    ap.add_argument("args", nargs="*", type=int)
    ap.add_argument("--yes", action="store_true")
    a = ap.parse_args()
    if a.cmd == "revert":
        if not a.args or not 0 <= a.args[0] <= 7:
            ap.error("revert VALUE (0-7) [LIST..]")
        if not a.yes:
            ap.error("revert rewrites scan list slots of the codeplug; pass --yes")
    r = Radio()
    try:
        r.program()
        lists = scan(r)
        show(lists)
        if a.cmd == "show":
            return
        value, which = a.args[0], [x - 1 for x in a.args[1:]] or list(lists)
        todo = {}
        for n in which:
            if n not in lists:
                raise SystemExit("list %d is not in use" % (n + 1))
            if lists[n][REV] != value:
                todo.setdefault(list_addr(n) & ~(SLOT - 1), []).append(n)
        if not todo:
            print("nothing to change")
            return
        bak = hcfg.OUT / "scanlist"
        bak.mkdir(exist_ok=True)
        want = {}
        for s, ns in todo.items():
            d = bytearray(read_span(r, s, SLOT))
            (bak / ("slot_%07x_%d.bin" % (s, int(time.time())))).write_bytes(d)
            d[-MARK:] = b"\xff" * MARK
            for n in ns:
                d[list_addr(n) - s + REV] = value
            want[s] = bytes(d)
        for s, d in want.items():
            write_slot(r, s, d)
            print("wrote slot %07x (lists %s)" % (s, ", ".join(str(n + 1) for n in todo[s])), flush=True)
        r.end()
        print("END sent; waiting for reboot")
        time.sleep(8)
        r.reopen()
        time.sleep(3)
        r.program()
        bad = [s for s, d in want.items() if read_span(r, s, SLOT)[:-MARK] != d[:-MARK]]
        show(scan(r))
        print("verify: %s" % ("OK" if not bad else "MISMATCH " + " ".join("%07x" % s for s in bad)))
        sys.exit(1 if bad else 0)
    finally:
        if r.in_session:
            r.end()
        r.close()


if __name__ == "__main__":
    main()
