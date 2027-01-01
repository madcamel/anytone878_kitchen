"""scopegif.py : exact pictures of the scope's screen, e.g. for docs/img/demo.gif.

  scopegif.py record OUT.bin ACTION..     run scopeview.py actions; "rec:SECONDS" saves the scope's RAM ~4 times a second
  scopegif.py render IN.bin DIR           draw each saved state: DIR/NNNN.ppm + DIR/times.txt

The LCD can't be read back, so the picture is drawn a second time: the mod's own render code and the stock fonts run
in the emulator (built from this tree: it must be the version on the radio) on RAM saved during real reception.
Look through the frames before publishing them: they show what is on the air at your place."""
import struct
import sys
import time
from pathlib import Path

import scopeview as V

M, ROOT = V.M, V.ROOT


def record(path, actions):
    v = V.View(); t0 = time.time()
    with open(path, "wb") as f:
        def snap():
            b = v.rd(0, M.RAM) + b"".join(v.r.peek(v.boot + i, 160) for i in range(0, M.B_STK, 160))   # + the peak trace
            f.write(struct.pack("<dI", time.time() - t0, v.u32(V.OSTIME)) + b)
        try:
            for a in actions:
                if a.startswith("rec:"):
                    end = time.time() + float(a[4:])
                    while time.time() < end:
                        t = time.time(); snap(); time.sleep(max(0, t + .25 - time.time()))
                else:
                    V.act(v, a)
        finally:
            v.close()


def render(path, out):
    out = Path(out); out.mkdir(parents=True, exist_ok=True)
    raw = Path(path).read_bytes(); n = 12 + M.RAM + M.B_STK
    frames = [raw[i:i + n] for i in range(0, len(raw), n)]

    def draw(e, m, fw):
        S, fb, lcd = m["ram"], {}, dict(win=(0, 0, 0, 0), n=0, hi=0)

        def window(e):
            lcd.update(win=tuple(e.arg(i) for i in range(4)), n=0)

        def strobe(u, acc, addr, size, val, _):
            if val != 1 << 13: return
            b = e.r32(0x4001180C) >> 7 & 0xFF
            x0, y0, x1, y1 = lcd["win"]; k, lcd["n"] = lcd["n"], lcd["n"] + 1
            if k & 1 == 0: lcd["hi"] = b; return
            k >>= 1; h = y1 - y0 + 1; fb[x0 + k // h, y0 + k % h] = lcd["hi"] << 8 | b
        e.u.hook_add(M.UC_HOOK_MEM_WRITE, strobe, begin=0x40010C14, end=0x40010C14)
        for name, fn in (("lcd_set_window", window), ("lcd_write_cmd", lambda e: None), ("OSSemPend", lambda e: None),
                         ("OSSemPost", lambda e: None), ("ui_render", lambda e: None)):
            e.stub(fw[name], fn)
        times = []
        for k, b in enumerate(frames):
            t, tick = struct.unpack_from("<dI", b)
            e.write(S, b[12:12 + M.RAM]); e.write(m["boot_ram"], b[12 + M.RAM:]); e.w32(fw["OSTime"], tick)
            e.w8(fw["screen_id"], M.SCOPE_ID); e.w32(fw["disp_dirty_bits"], 0x80000000)
            fb.clear(); e.call(m["syms"]["scope_render"])
            px = b"".join(V.rgb(fb.get((x, y), 0)) for y in range(128) for x in range(160))
            (out / ("%04d.ppm" % k)).write_bytes(b"P6 160 128 255\n" + px); times.append("%04d %.3f" % (k, t))
        (out / "times.txt").write_text("\n".join(times) + "\n")
        return "%d frames drawn" % len(frames)

    sys.path.insert(0, str(ROOT / "patches"))
    import modbuild
    load = modbuild.load_mod

    def load_mod(name, *a, **k):
        m = load(name, *a, **k)
        if name == "scope": m.test = draw
        return m
    modbuild.load_mod = load_mod
    sys.argv = ["modbuild.py", "--no-snake", "scope"]
    modbuild.main()


if __name__ == "__main__":
    if len(sys.argv) < 4: raise SystemExit(__doc__)
    record(sys.argv[2], sys.argv[3:]) if sys.argv[1] == "record" else render(sys.argv[2], sys.argv[3])
