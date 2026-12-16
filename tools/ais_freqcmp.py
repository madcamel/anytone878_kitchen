"""Mod decode rate vs HackRF gain at 145.650 and 161.975 (cage). TRANSMITS."""
import struct, subprocess, sys, time
sys.path.insert(0, ".")
import numpy as np
import aiscap as C, aissweep as SW, aistx
from radio import Radio
call = sys.argv[1]; gains = [int(g) for g in sys.argv[2].split(",")]
r = Radio(); c = C.Cap(r)
base = r.mods()["ais"]["ram"]; TF = base + 1580
bursts = lambda: struct.unpack("<I", r.peek(base + 1576 + 32, 4))[0]
SECS = 8
saved = {o: r.peek(C.SETTINGS + o, 1) for o in (0x0B, 0x2D)}
def tune(f):
    c.w32(0x200003C4, f); c.w32(0x200003C8, f)
    c.call("rf_freq_select_active"); c.call("rf_cmd_post", 1); time.sleep(0.6)
    assert c.u32(C.RX_FREQ) == f
res = {}
try:
    for o in saved: r.poke(C.SETTINGS + o, b"\0", any_addr=True)
    for f in (14565000, 16197500):
        tune(f)
        c.w32(TF, f if f == 14565000 else 0); time.sleep(1.0)
        off = aistx.LO_OFFSET + round(SW.ERROR * f / 14565000)
        burst = aistx.burst(SW.MSG, off)
        cyc = bytearray(2 * int(0.04 * aistx.FS)); cyc[:len(burst)] = burst
        iq = SW.OUT / "fc.iq"
        with open(iq, "wb") as fh:
            for _ in range(int(SECS / 0.04)): fh.write(cyc)
            if f < 14800000: fh.write(aistx.morse("DE " + call, off))
        for g in gains:
            b0 = bursts()
            tx = subprocess.Popen(["hackrf_transfer", "-t", str(iq), "-f", str(f * 10 - aistx.LO_OFFSET), "-s", str(aistx.FS),
                                   "-a", "0", "-x", str(g)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            tx.wait(); time.sleep(0.3)
            res[(f, g)] = 100 * (bursts() - b0) / (SECS / 0.04)
            print("%.3f gain %2d  decoded %3.0f%%" % (f / 1e5, g, res[(f, g)]), flush=True)
finally:
    c.w32(TF, 0)
    for o, v in saved.items(): r.poke(C.SETTINGS + o, v, any_addr=True)
    c.retune(); print("restored to", c.u32(C.RX_FREQ_A))
