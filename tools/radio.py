#!/usr/bin/env python3
"""Talk to the D878UV over its USB CDC programming link (protocol: docs/pc_link.md).

Read-only by default. Subcommands:
  radio.py info                     PROGRAM handshake + model query, then END (radio reboots)
  radio.py dump OUT [START END]     read SPI NAND [START,END) (default all 128 MB) into OUT; rerun with START to resume
  radio.py dump OUT --skip-contacts  same, but skip the DMR ID / digital contact database
                                    (0x04000000-0x044BFFFF index, 0x04500000-0x07FFFFFF records; reald map)
  radio.py read ADDR LEN            hexdump SPI flash
  (firmware flashing: tools/flash.py)
Debug-patch commands (firmware built by patches/mkpatch_debug.py; work in normal operation, no session):
  radio.py peek ADDR [LEN]          memory read (RAM / flash / peripherals), hexdump
  radio.py poke ADDR HEX --yes      RAM write (0x20000000-0x20018000 only unless --any)
  radio.py call FN [A0..A3] --yes   call a Thumb function, print r0/r1
  radio.py key CODE [CODE..]        inject key codes (0x0D Menu, 0x0E Exit, 0x0F/0x10 Up/Down, digit + 1)
  radio.py screen                   print screen ID / menu node / path
  radio.py mods                     list the mods installed in the mod area (patches/modbuild.py images)
ADDR/FN may be a name from annotations/. Addresses are D878UV ones (as in annotations/): on a D878UVII the
debug commands translate them to the running model (patches/model.py); --raw sends them unchanged.
"""
import sys, os, time, struct, argparse, fcntl, termios
import serial

import hcfg

PORT = hcfg.PORT
ACK = 0x06
MOD_AREA = 0x080E7800   # patches/modbuild.py header
BOOT_RAM0 = 0x200018A0  # patches/modbuild.py BOOT0: first boot-RAM slice


_NAMES, _FUNCS = {}, set()


def names():
    """{name: address} of every function and global in annotations/ (D878UV addresses, functions without the Thumb bit)."""
    if not _NAMES:
        for f in ("globals.txt", "names.txt"):
            for line in (hcfg.ANNOT / f).read_text().splitlines():
                p = line.split("#")[0].split()
                if len(p) >= 2:
                    _NAMES[p[1]] = int(p[0], 16)
                    if f == "names.txt": _FUNCS.add(p[1])
    return _NAMES


class Radio:
    def __init__(self, port=PORT, timeout=1.0):
        # single user of the port at a time (dump vs. debug sessions)
        hcfg.OUT.mkdir(exist_ok=True)
        self.lock = open(hcfg.OUT / ".radio.lock", "w")
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("radio port busy (out/.radio.lock held)")
        self.lock.write(str(os.getpid())); self.lock.flush()
        for _ in range(30):  # after END the radio reboots; wait for udev perms
            if os.access(port, os.R_OK | os.W_OK): break
            time.sleep(1)
        self.s = serial.Serial(port, 115200, timeout=timeout)
        self.s.reset_input_buffer()
        self.in_session = False
        self._fw = None

    # ---- radio model: the debug commands take D878UV addresses and translate them (patches/model.py)
    @property
    def fw_model(self):
        """'uv' / 'uvii' from the running image's initial SP (one raw peek)."""
        if self._fw is None:
            sys.path.insert(0, str(hcfg.ROOT / "patches"))
            import model as MODEL
            sp = struct.unpack("<I", self.peek(hcfg.BASE, 4, raw=True))[0]
            name = MODEL.detect(sp)
            if name is None:
                raise IOError("unknown firmware model (initial SP %#x)" % sp)
            self._fw = (name, None if name == MODEL.REF else MODEL.get(name))
        return self._fw[0]

    def tr(self, a):
        """D878UV address -> the running model's (identity on a D878UV)."""
        self.fw_model
        return a if self._fw[1] is None else self._fw[1].tr(a)

    @staticmethod
    def addr(x):
        """A number as it is, a name from annotations/ as its address. peek, poke and call take both."""
        if not isinstance(x, str):
            return x
        try:
            return names()[x]
        except KeyError:
            raise SystemExit("unknown name %r (not in annotations/)" % x)

    def u8(self, a):
        return self.peek(a, 1)[0]

    def u16(self, a):
        return struct.unpack("<H", self.peek(a, 2))[0]

    def u32(self, a):
        return struct.unpack("<I", self.peek(a, 4))[0]

    def xfer(self, data, n=None, wait=0.5):
        self.s.reset_input_buffer()
        self.s.write(data)
        self.s.flush()
        if n is not None:
            return self.s.read(n)
        time.sleep(wait)
        return self.s.read(self.s.in_waiting or 1)

    def program(self):
        r = self.xfer(b"PROGRAM", 3)
        if r != b"QX\x06":
            raise IOError("PROGRAM handshake failed: %r" % r)
        self.in_session = True
        return r

    def model(self):
        r = self.xfer(b"\x02", wait=0.3)
        return r

    def read(self, addr, n=16, tries=3):
        # stock firmware accepts len 1..255 (reply buf 1 KB); 255 gives ~150 KB/s
        assert 1 <= n <= 255 and addr + n <= 0x8000000
        req = b"R" + struct.pack(">IB", addr, n)
        for _ in range(tries):
            r = self.xfer(req, 8 + n)
            if len(r) == 8 + n and r[0] == 0x57 and r[1:6] == req[1:6] and r[-1] == ACK:
                if sum(r[1:6 + n]) & 0xFF == r[6 + n]:
                    return r[6:6 + n]
            time.sleep(0.05)
        raise IOError("read %08x failed: %r" % (addr, r))

    def end(self):
        self.s.write(b"END")
        self.s.flush()
        self.in_session = False

    def close(self):
        self.s.close()

    def reopen(self, wait=60):
        """Reopen the serial port after the radio rebooted/disappeared (keeps the port lock)."""
        try:
            self.s.close()
        except Exception:
            pass
        port = self.s.port
        for _ in range(wait):
            if os.access(port, os.R_OK | os.W_OK):
                try:
                    self.s = serial.Serial(port, 115200, timeout=self.s.timeout)
                    self.s.reset_input_buffer()
                    return
                except (OSError, serial.SerialException, termios.error):
                    pass
            time.sleep(1)
        raise IOError("radio port %s did not come back within %d s" % (port, wait))

    # ---- debug patch (dbg_hook @0x080065C8) ----
    def peek(self, addr, n, raw=False):
        """Read n bytes. addr is a name or a D878UV address, unless raw (e.g. a pointer read from the radio)."""
        addr = self.addr(addr)
        addr = addr if raw else self.tr(addr)
        out = b""
        while n:
            k = min(n, 240)
            req = bytes([0xD0, 0x64, k, 0]) + struct.pack("<I", addr)
            r = self.xfer(req, 5 + k)
            if len(r) != 5 + k or r[0] != 0xD0 or r[1] != k or sum(r[:4 + k]) & 0xFF != r[4 + k]:
                raise IOError("peek %08x: bad reply %r (debug firmware not running?)" % (addr, r[:16]))
            out += r[4:4 + k]
            addr += k; n -= k
        return out

    def poke(self, addr, data, any_addr=False, raw=False):
        """Write bytes (RAM only unless any_addr). addr as for peek."""
        addr = self.addr(addr)
        addr = addr if raw else self.tr(addr)
        if not any_addr and not (0x20000000 <= addr and addr + len(data) <= 0x20018000):
            raise ValueError("poke outside SRAM refused (use --any)")
        for i in range(0, len(data), 48):  # stay inside one 64-byte USB packet
            c = data[i:i + 48]
            r = self.xfer(bytes([0xD1, 0x64, len(c), 0]) + struct.pack("<I", addr + i) + c, 2)
            if r != b"\xd1\x06":
                raise IOError("poke %08x: bad reply %r" % (addr + i, r))

    def call(self, fn, *args, raw=False):
        """Call a firmware function by name or address, return (r0, r1)."""
        fn = self.addr(fn) | 1 if isinstance(fn, str) else fn
        fn = fn if raw else self.tr(fn)
        a = list(args) + [0] * (4 - len(args))
        r = self.xfer(bytes([0xD2, 0x64, 0, 0]) + struct.pack("<5I", fn, *a), 12, )
        if len(r) != 12 or r[:2] != b"\xd2\x06":
            raise IOError("call %08x: bad reply %r" % (fn, r))
        return struct.unpack_from("<II", r, 4)

    def mods(self):
        """Mod table from the mod area header (patches/modbuild.py): {name: dict(version, code,
        code_len, ram, ram_len, boot_ram, boot_len)}; {} on an image without mods. Boot-RAM slices are
        stored by length only: addresses follow in table order from BOOT_RAM0, 8-byte aligned."""
        h = self.peek(MOD_AREA, 16, raw=True)
        if h[:8] != b"D878MODS":
            return {}
        fmt, n, _end = struct.unpack_from("<HHI", h, 8)
        if fmt != 1:
            raise IOError("mod table format %d unknown" % fmt)
        out, boot = {}, BOOT_RAM0
        raw = self.peek(MOD_AREA + 16, 32 * n, raw=True) if n else b""
        for k in range(n):
            e = raw[32 * k:32 * k + 32]
            name = e[:12].rstrip(b"\0").decode()
            ver, boot_len, code, code_len, ram, ram_len = struct.unpack_from("<HHIIII", e, 12)
            boot = (boot + 7) & ~7
            out[name] = dict(version=ver, code=code, code_len=code_len, ram=ram, ram_len=ram_len,
                             boot_ram=boot, boot_len=boot_len)
            boot += boot_len
        return out

    def key(self, code):
        """Same as keypad_scan: key code -> 0x20000901, key_post_wait posts it to the UI task's mailbox
        and blocks until task_p10_keys_ui has handled it (so the reply means the key is done)."""
        self.poke(0x20000901, bytes([code]))
        self.call(0x08028F50)

    # ---- firmware update (protocol: pc_write_codeplug_block, screen 0x13) ----
    # ---- bootloader firmware update (PTT+PF3 at power-on; docs/pc_link.md §9). Use tools/flash.py. ----
    def boot_handshake(self):
        """UPDATE + 02: the bootloader answers with its identity (model at [1:7], hw at [9:13]); the app
        never does (it ignores 02 outside a session), so a reply means bootloader mode. -> ident or None."""
        if self.xfer(b"UPDATE", 1) != b"\x06":
            return None
        ident = self.xfer(b"\x02", wait=0.3)
        return ident if len(ident) >= 13 else None

    def boot_upload(self, cdd, start, log=print):
        """After boot_handshake: 32-byte 01 blocks, then 18 (close)."""
        data = cdd + bytes(-len(cdd) % 32)
        t0 = time.time()
        for off in range(0, len(data), 32):
            blk = struct.pack("<I", start + off) + data[off:off + 32]
            pkt = b"\x01" + blk + struct.pack("<H", sum(blk) & 0xFFFF) + b"\x06"
            for _ in range(3):
                if self.xfer(pkt, 1) == b"\x06":
                    break
            else:
                raise IOError("block %#x not acked; stop here and retry the whole upload" % (start + off))
            if off % 0x8000 == 0:
                log("  %6.1f%%  %.0f s" % (100.0 * off / len(data), time.time() - t0))
        if self.xfer(b"\x18", 1) != b"\x06":
            raise IOError("close (0x18) not acked")
        log("upload complete (%.0f s)" % (time.time() - t0))


def hexdump(addr, b):
    for i in range(0, len(b), 16):
        c = b[i:i + 16]
        print("%08x  %-48s %s" % (addr + i, " ".join("%02x" % x for x in c),
                                  "".join(chr(x) if 32 <= x < 127 else "." for x in c)))


def sym(x):
    """int literal, or a name from annotations/ (names.txt functions, globals.txt), as a D878UV address."""
    try:
        return int(x, 0)
    except ValueError:
        pass
    return Radio.addr(x) | (1 if x in _FUNCS else 0)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd")
    ap.add_argument("args", nargs="*")
    ap.add_argument("--port", default=PORT)
    ap.add_argument("--no-end", action="store_true", help="leave session open (no reboot)")
    ap.add_argument("--yes", action="store_true", help="confirm a write/flash/call")
    ap.add_argument("--skip-contacts", action="store_true", help="dump: skip the DMR ID database")
    ap.add_argument("--any", action="store_true", help="allow addresses outside the safe ranges")
    ap.add_argument("--raw", action="store_true", help="peek/poke/call: don't translate the address for the model")
    a = ap.parse_args()
    r = Radio(a.port)
    try:
        if a.cmd == "info":
            print("PROGRAM ->", r.program())
            m = r.model()
            print("model ->", m, m.hex())
        elif a.cmd == "read":
            r.program()
            addr, n = int(a.args[0], 0), int(a.args[1], 0)
            buf = b""
            for x in range(addr, addr + n, 16):
                buf += r.read(x, min(16, addr + n - x))
            hexdump(addr, buf)
        elif a.cmd == "dump":
            out = a.args[0]
            start = int(a.args[1], 0) if len(a.args) > 1 else 0
            stop = int(a.args[2], 0) if len(a.args) > 2 else 0x8000000  # 1 Gbit SPI NAND
            r.program()
            mode = "r+b" if os.path.exists(out) else "wb"
            with open(out, mode) as f:
                t0 = time.time()
                C = 240  # 15x16: keeps progress/alignment arithmetic simple
                skip = [(0x04000000, 0x044C0000), (0x04500000, 0x08000000)] if a.skip_contacts else []
                for x in range(start, stop, C):
                    if any(lo <= x < hi for lo, hi in skip):
                        continue
                    f.seek(x)  # file offset == flash address, so START resumes in place
                    f.write(r.read(x, min(C, stop - x)))
                    if (x - start) % (C * 4096) == 0:
                        f.flush()
                        el = time.time() - t0
                        done = x - start + 16
                        print("%08x  %.0f KB/s  eta %.0f s" % (x, done / 1024 / max(el, 1e-3),
                              (stop - x) / max(done / max(el, 1e-3), 1)), flush=True)
        elif a.cmd == "peek":
            addr = sym(a.args[0]) & ~1; n = int(a.args[1], 0) if len(a.args) > 1 else 64
            if not (0x08000000 <= addr < 0x08100000 or 0x20000000 <= addr < 0x20018000
                    or 0x40000000 <= addr < 0x50000000 or 0xE0000000 <= addr < 0xE0100000) and not a.any:
                ap.error("address outside flash/SRAM/peripherals (use --any)")
            hexdump(addr if a.raw else r.tr(addr), r.peek(addr, n, raw=a.raw))
        elif a.cmd == "poke":
            if not a.yes:
                ap.error("poke writes live RAM; pass --yes")
            r.poke(sym(a.args[0]) & ~1, bytes.fromhex(a.args[1]), a.any, raw=a.raw)
            print("ok")
        elif a.cmd == "call":
            if not a.yes:
                ap.error("call runs arbitrary firmware code; pass --yes")
            r0, r1 = r.call(sym(a.args[0]), *[int(x, 0) for x in a.args[1:]], raw=a.raw)
            print("r0=%#010x r1=%#010x" % (r0, r1))
        elif a.cmd == "key":
            for k in a.args:
                r.key(int(k, 0)); time.sleep(0.3)
            print("screen=%#04x" % r.peek(0x20000951, 1)[0])
        elif a.cmd == "mods":
            ms = r.mods()
            if not ms:
                print("no mod table at %#x (baseline/stock image)" % MOD_AREA)
            for n, m in ms.items():
                print("%-12s v%-3d code %#x+%-5d RAM %#x+%d%s" % (n, m["version"], m["code"], m["code_len"], m["ram"], m["ram_len"],
                      "  boot RAM %#x+%d" % (m["boot_ram"], m["boot_len"]) if m["boot_len"] else ""))
        elif a.cmd == "screen":
            scr = r.peek(0x20000951, 1)[0]; node = r.peek(0x20000B20, 1)[0]; depth = r.peek(0x20000B30, 1)[0]
            path = struct.unpack("<10I", r.peek(0x20007DF0, 40))
            print("screen=%#04x node=%d depth=%d path=%s" % (scr, node, depth, list(path[:max(depth, 1)])))
        else:
            ap.error("unknown cmd")
    finally:
        if r.in_session and not a.no_end:
            r.end()
        r.close()


if __name__ == "__main__":
    main()
