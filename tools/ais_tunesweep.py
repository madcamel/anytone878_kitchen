"""Sweep the RX tracking-filter PWM (TIM3 CCR1) and read RSSI. Optional HackRF CW (TRANSMITS) on 145.650."""
import math, struct, subprocess, sys, time
sys.path.insert(0, ".")
import numpy as np
import aiscap as C, aissweep as SW, aistx
from radio import Radio
CCR1 = 0x40000434
r = Radio(); c = C.Cap(r)
call, gain = sys.argv[1], sys.argv[2]          # gain "-" = no transmission
lo, hi, step = (int(x) for x in sys.argv[3].split(":"))
freq = c.u32(C.RX_FREQ_A)
tx = None
saved = {o: r.peek(C.SETTINGS + o, 1) for o in (0x0B, 0x2D)}
try:
    for o in saved: r.poke(C.SETTINGS + o, b"\0", any_addr=True)
    c.retune(); time.sleep(0.3)
    if len(sys.argv) > 4:                       # direct RX retune (no TX: never key up after this)
        f = round(float(sys.argv[4]) * 1e5)
        c.w32(0x200003C4, f); c.w32(0x200003C8, f)
        c.call("rf_freq_select_active"); c.call("rf_cmd_post", 1); time.sleep(0.5)
        freq = c.u32(C.RX_FREQ)
        assert freq == f, "retune failed: %d" % freq
    table = struct.unpack("<I", r.peek(CCR1, 4))[0]
    if gain != "-":
        off = aistx.LO_OFFSET + round(SW.ERROR * freq / 14565000)
        t = np.arange(int((hi - lo) / step * 0.35 + 6) * aistx.FS) / aistx.FS
        sig = 100 * np.exp(2j * math.pi * off * t)
        q = np.empty(2 * len(sig), np.int8); q[0::2] = np.round(sig.real); q[1::2] = np.round(sig.imag)
        iq = SW.OUT / "cw2.iq"
        with open(iq, "wb") as f:
            f.write(q.tobytes())
            if freq < 14800000: f.write(aistx.morse("DE " + call, off))
        tx = subprocess.Popen(["hackrf_transfer", "-t", str(iq), "-f", str(freq * 10 - aistx.LO_OFFSET), "-s", str(aistx.FS),
                               "-a", "0", "-x", gain], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(1.5)
    print("freq %.4f MHz, table PWM %d" % (freq / 1e5, table), flush=True)
    res = []
    for v in list(range(lo, hi + 1, step)) + [table]:
        r.poke(CCR1, struct.pack("<I", v), any_addr=True)
        time.sleep(0.12)
        rs = [c.chip("at1846_read_reg", 0x1B) >> 8 for _ in range(5)]
        res.append((v, np.mean(rs)))
    best = max(res[:-1], key=lambda x: x[1])
    for v, m in res[:-1]:
        print("%5d %5.1f %s" % (v, m, "#" * int(max(0, m - 20))), flush=True)
    print("table %d -> %.1f ; best %d -> %.1f" % (table, res[-1][1], best[0], best[1]), flush=True)
finally:
    if tx: tx.wait()
    for o, v in saved.items(): r.poke(C.SETTINGS + o, v, any_addr=True)
    c.retune(); print("restored, PWM", struct.unpack("<I", r.peek(CCR1, 4))[0])
