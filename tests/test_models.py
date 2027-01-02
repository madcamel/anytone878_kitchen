#!/usr/bin/env python3
"""Offline checks of the multi-model support (scripts/selftest.sh runs this; no radio needed).

1. patches/model.py: UV band-unlock patch sites translate to the UVII sites found independently by
   patches/bandunlock_sigs.py (ground truth from a different method).
2. tools/radio.py on a UVII: a fake debug link serves the UVII stock image + RAM; peek/poke/call with
   UV addresses land on the UVII ones, raw=True and mod-area/peripheral addresses are left alone.
3. tools/flash.py refuses to self-flash an image for another model than the running one.
"""
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "patches")]
import bandunlock_sigs as SIG  # noqa: E402
import hcfg  # noqa: E402
import model as MODEL  # noqa: E402


def check_sites():
    uv, ii = MODEL.get("uv").image, MODEL.get("uvii")
    (t_uv, d_uv), (t_ii, d_ii) = SIG.find_sites(uv), SIG.find_sites(ii.image)
    for a, b in ((x["site"], y["site"]) for x, y in zip(t_uv + d_uv, t_ii + d_ii)):
        assert ii.tr(a) == b, "patch site %#x -> %#x, signatures say %#x" % (a, ii.tr(a), b)
    return len(t_uv) + len(d_uv)


class FakeLink:
    """Answers debug-channel packets (D0 peek / D1 poke / D2 call) from an image + a RAM dict."""
    def __init__(self, img):
        self.img, self.ram, self.log, self.out = img, {}, [], b""

    def mem(self, a, n):
        if hcfg.BASE <= a < hcfg.BASE + len(self.img):
            return self.img[a - hcfg.BASE:a - hcfg.BASE + n]
        return bytes(self.ram.get(a + i, 0) for i in range(n))

    def xfer(self, data, n=None, wait=0.5):
        op, k, addr = data[0], data[2], struct.unpack_from("<I", data, 4)[0]
        self.log.append((op, addr))
        if op == 0xD0:
            b = bytes([0xD0, k, 0, 0]) + self.mem(addr, k)
            return b + bytes([sum(b) & 0xFF])
        if op == 0xD1:
            for i, v in enumerate(data[8:8 + k]):
                self.ram[addr + i] = v
            return b"\xd1\x06"
        return b"\xd2\x06\0\0" + struct.pack("<II", 7, 0)


def check_radio():
    import radio
    ii = MODEL.get("uvii")
    r = radio.Radio.__new__(radio.Radio)
    r._fw, r.in_session = None, False
    link = FakeLink(ii.image)
    r.xfer = link.xfer
    assert r.fw_model == "uvii"
    pc_buf, scan_idx, ptr = 0x2000D5A8, 0x200003A4, 0x2000D6E4
    r.poke(pc_buf, b"\x11\x22")
    assert link.ram[ii.tr(pc_buf)] == 0x11 and ii.tr(pc_buf) != pc_buf, "poke not translated"
    assert r.peek(pc_buf, 2) == b"\x11\x22"
    assert r.peek(ptr, 2, raw=True) == b"\x11\x22", "raw peek translated"
    r.call(0x08028F51)
    assert link.log[-1] == (0xD2, ii.tr(0x08028F51)), "call not translated"
    for a in (0x080E7800, 0x20015900, 0x40005C04):   # mod area, mod RAM, peripheral: as given
        r.peek(a, 4)
        assert link.log[-1] == (0xD0, a), hex(a)
    assert ii.tr(scan_idx) == scan_idx                # below the RAM shift
    return "UV addresses translated, raw/mod/peripheral untouched"


def check_flash_guard():
    import flash

    class R:
        fw_model = "uv"
    img = MODEL.get("uvii").image
    try:
        flash.selfflash(R(), img, "app", None)
    except SystemExit as e:
        assert "refused" in str(e), e
        return "UVII image on a UV radio refused before the flasher starts"
    raise AssertionError("flash.selfflash accepted a UVII image on a UV radio")


if __name__ == "__main__":
    print("model map: %d band-unlock sites agree with bandunlock_sigs" % check_sites())
    print("radio.py:", check_radio())
    print("flash.py:", check_flash_guard())
