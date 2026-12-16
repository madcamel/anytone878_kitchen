"""ais_rssiscan.py MHz[,MHz...] : RSSI (median of 15 reads over ~1.5 s) per frequency, stock retune, receive
only; puts the main side back afterwards. Run from tools/."""
import sys, time
sys.path.insert(0, ".")
import numpy as np
import aiscap as C
from radio import Radio
r = Radio(); c = C.Cap(r)
saved = {o: r.peek(C.SETTINGS + o, 1) for o in (0x0B, 0x2D)}
try:
    for o in saved: r.poke(C.SETTINGS + o, b"\0", any_addr=True)
    for mhz in sys.argv[1].split(","):
        f = round(float(mhz) * 1e5)
        c.w32(0x200003C4, f); c.w32(0x200003C8, f)
        c.call("rf_freq_select_active"); c.call("rf_cmd_post", 1); time.sleep(0.6)
        v = []
        for _ in range(15):
            x = c.chip("at1846_read_reg", 0x1B) >> 8
            if x < 0xE0: v.append(x)
            time.sleep(0.1)
        print("%8s MHz  rssi median %4.1f  min %d max %d" % (mhz, np.median(v), min(v), max(v)), flush=True)
finally:
    for o, v in saved.items(): r.poke(C.SETTINGS + o, v, any_addr=True)
    c.retune(); print("back on %.4f" % (c.u32(C.RX_FREQ_A) / 1e5))
