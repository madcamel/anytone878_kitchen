"""scopeview.py : drive the scope mod over USB and see its screen, redrawn from its RAM (the LCD can't be read).

  scopeview.py ACTION..   actions, in order:
    open | exit | k:HEX[*N] (key code) | w:SECONDS | shot:FILE.png | hits | rate:SECONDS | cur:MHZ (sets the cursor)

Reads are few and small on purpose: the USB task runs before the scan task, so polling slows the sweep. Receive only."""
import struct
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "patches"), str(ROOT / "patches/mods/scope"), str(Path(__file__).parent)]
from radio import Radio  # noqa: E402
import mod as M  # noqa: E402

SCREEN_ID, KEY_LONG, OSTIME, FN55 = 0x20000951, "key_long_press", 0x20001328, 0x200001B4 + 220
PAL = [0x0000, 0x0010, 0x001F, 0x021F, 0x041F, 0x05FF, 0x07FF, 0x07EF, 0x07E0, 0x5FE0, 0xAFE0, 0xFFE0, 0xFE60, 0xFD20, 0xFA80, 0xF800]
rgb = lambda c: bytes(((c >> 11) * 255 // 31, (c >> 5 & 63) * 255 // 63, (c & 31) * 255 // 31))


class View:
    def __init__(self, r=None):
        self.r = r or Radio()
        m = self.r.mods()["scope"]
        self.S, self.boot = m["ram"], m["boot_ram"]

    def rd(self, off, n):
        return b"".join(self.r.peek(self.S + off + i, min(192, n - i)) for i in range(0, n, 192))

    def u32(self, a):
        return struct.unpack("<I", self.r.peek(a, 4))[0]

    def state(self):
        return self.rd(M.O_STATE, 1)[0]

    def open(self):
        assert self.r.peek(SCREEN_ID, 1)[0] == 0, "not on the standby screen"
        self.r.call(0x08062994 | 1)                  # ui_activity_wake
        time.sleep(.2)
        self.r.call(self.u32(FN55) | 1)

    def close(self):
        if self.r.peek(SCREEN_ID, 1)[0] == M.SCOPE_ID:
            for _ in range(3):
                self.r.key(M.EXIT); time.sleep(.6)
                if self.r.peek(SCREEN_ID, 1)[0] == 0: break
        time.sleep(1)

    def range(self, name):
        for _ in range(len(M.RANGES)):
            if M.RANGES[self.rd(M.O_RANGE, 1)[0]][0] == name: return
            self.r.key(M.UP); time.sleep(.15)
        raise SystemExit("no range " + name)

    def hits(self):
        return M.hits(self.rd(M.O_HITS, 8 * M.NHITS))

    def progress(self):
        """(passes, pos, vn, seconds on the radio's clock)"""
        vs, vn = struct.unpack("<HH", self.rd(M.O_VS, 4))
        pos, _, passes = struct.unpack("<HHH", self.rd(M.O_POS, 6))
        return passes, pos, vn, self.u32(OSTIME) / 200

    def rate(self, sec):
        """(ms per step, seconds per pass), two tiny reads"""
        a = self.progress(); time.sleep(sec); b = self.progress()
        n = ((b[0] - a[0]) & 0xFFFF) * a[2] + b[1] - a[1]
        ms = (b[3] - a[3]) * 1e3 / n
        return ms, ms * a[2] / 1e3

    def shot(self, path):
        b = self.rd(0, M.RAM); hold = self.r.peek(self.boot + M.B_HOLD, 160); r = b[M.O_RANGE]; vs, vn = struct.unpack_from("<HH", b, M.O_VS)
        cursor = struct.unpack_from("<I", b, M.O_CURSOR)[0]; name, rlo, _ = M.RANGES[r]; blo = M.BLO(rlo); lo = blo + vs * 1250
        band = {13100000: 0, 20000000: 1, 39300000: 2}[blo]; col = lambda f: (f - lo) * 160 // (vn * 1250)
        im = bytearray(160 * 128 * 3); H = M.hits(b[M.O_HITS:M.O_HITS + 8 * M.NHITS])

        def pp(x, y, c): im[(y * 160 + x) * 3:(y * 160 + x) * 3 + 3] = rgb(c)
        listening = b[M.O_STATE] == M.ST_LISTEN; lev = lambda o: 0 if o < 7 else min(15, (o - 5) // 2)
        marks = {col(h["f"]): h["on"] for h in H if not h["lock"] and lo <= h["f"] < lo + vn * 1250}
        for c in range(160):
            o = max(0, b[M.O_CUR + c] - 1) if not listening else 0; k = hold[c]
            bar, pk = min(28, o - 4 if o > 5 else 0), min(28, k - 4 if k >= 8 else 0)
            for y in range(32):
                v = 0
                if y >= 29: v = 0 if c not in marks else 0x07E0 if marks[c] else 0xFD20
                elif c == col(cursor): v = 0xF81F
                elif y < bar: v = PAL[lev(o) or 1]
                elif y < pk: v = 0xFFE0 if y == pk - 1 else 0x3186
                v = v or (0xF81F if c == col(cursor) else 0); d = abs(c - col(cursor))
                for _ in range(0 if not 0 < d <= 4 or (y >= 29 and c in marks) else 2 if d == 4 else 1): v = v - (v >> 2 & 0x39E7) + 0x39E7
                pp(c, 45 - y, v)
        head, nrows = b[M.O_HEAD], b[M.O_HEAD + 1]
        for i in range(M.WF_ROWS):
            q = M.O_WF + 84 * ((head + M.WF_ROWS - i) % M.WF_ROWS); rvs, rvn = struct.unpack_from("<HH", b, q); rb, rvn = rvn >> 14, rvn & 0x3FFF
            for c in range(160):
                v = 0
                if i < nrows:
                    a = vs * 160 + c * vn - rvs * 160; z = a + vn - 1
                    c0, c1 = (0 if a < 0 else a // rvn), min(159, -1 if z < 0 else z // rvn)
                    v = PAL[max(b[q + 4 + x // 2] >> (x % 2 * 4) & 15 for x in range(c0, c1 + 1))] if rb == band and c0 <= c1 else 0x18C3
                pp(c, 54 + 2 * i, v); pp(c, 55 + 2 * i, v)
        top = "%s  %.2f-%.2f" % (name, lo / 1e5, (lo + vn * 1250) / 1e5)
        near = [h for h in H if abs(h["f"] - cursor) <= 625]
        c = col(cursor); val = b[M.O_CUR + c] if 0 <= c < 160 and not listening else 0
        l1 = "%.4f  %s" % (cursor / 1e5, "LISTENING" if listening else "+%ddB" % (val - 1) if val > 6 else "--")
        l2 = "heard x%d  %s" % (near[0]["cnt"], "on air" if near[0]["on"] else "off") if near else "%d heard" % len(H)
        subprocess.run(["convert", "ppm:-", "-filter", "point", "-resize", "300%", "-fill", "white", "-font", "DejaVu-Sans-Mono", "-pointsize", "30",
                        "-gravity", "North", "-annotate", "+0+2", top, "-annotate", "+0+309", l1, "-annotate", "+0+345", l2, str(path)],
                       input=b"P6 160 128 255\n" + bytes(im), check=True)



def act(v, a):
    """one action of the command line"""
    c, _, x = a.partition(":")
    if c == "open": v.open()
    elif c == "exit": v.close()
    elif c == "k":
        k, _, n = x.partition("*")
        for _ in range(int(n or 1)): v.r.key(int(k, 16)); time.sleep(.15)
    elif c == "w": time.sleep(float(x))
    elif c == "shot": v.shot(x)
    elif c == "range": v.range(x)
    elif c == "cur": v.r.poke(v.S + M.O_CURSOR, struct.pack("<I", round(float(x) * 1e5)))
    elif c == "rate": print("%.2f ms per step, %.2f s per pass" % v.rate(float(x)), flush=True)
    elif c == "hits":
        for h in v.hits(): print("%.4f  +%d (peak +%d)  x%d  %s%s" % (h["f"] / 1e5, h["now"], h["peak"], h["cnt"], "on" if h["on"] else "off", "  ignored" if h["lock"] else ""))
    else: raise SystemExit(__doc__)


def main():
    v = View()
    for a in sys.argv[1:]: act(v, a)


if __name__ == "__main__":
    main()
