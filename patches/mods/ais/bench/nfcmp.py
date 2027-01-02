"""nfcmp.py SIG_MHz REF_MHz [ROUNDS] : receive-only sensitivity comparison of chip setups on a real
signal. Quieting = 7-15 kHz PC0 noise at REF (empty) minus at SIG, per setup, interleaved; then a
tracking-filter (TIM3 CCR1) sweep on SIG in the mod's setup."""
import struct, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[4] / "tools"))
import numpy as np
import aiscap as C
from kit import bench
from radio import Radio

CCR1 = 0x40000434
r = Radio(); c = C.Cap(r)
base = r.mods()["ais"]["ram"]; TF = base + 1580
buf, length = C.buffer_for(r.mods()); n = length // 2
SIG, REF = (round(float(x) * 1e5) for x in sys.argv[1:3])
ROUNDS = int(sys.argv[3]) if len(sys.argv) > 3 else 3
FIXED = {k: 0x3F44 for k in range(0x00, 0x10)}; FIXED[0x12] = 0xE0EB

def w(k, v): c.call("at1846_write_reg", k, v)

def page1(regs):
    with c.bus(page=1):
        for k, v in regs.items(): w(k, v)

def wide25(fast):
    with c.bus():
        c.call("at1846_profile_analog_25k")
        if fast: w(0x33, 0x44DD)
        w(0x58, 0x80E5)
        r30 = c.call("at1846_read_reg", 0x30) & 0xFFFF | 0x3000
        w(0x30, r30 & ~0x20); w(0x30, r30)

def setup(name, f):
    mod = name.startswith("mod")
    c.w32(TF, f if mod else 0)
    c.w32(0x200003C4, f); c.w32(0x200003C8, f)
    c.call("rf_freq_select_active"); c.call("rf_cmd_post", 1); time.sleep(0.7)
    assert c.u32(C.RX_FREQ) == f
    if name == "wide": wide25(False)
    elif name == "wide+fast": wide25(True)
    elif name == "mod+fixed": page1(FIXED)
    time.sleep(0.3)

def hf_db(k=14):
    p = []
    for _ in range(k):
        s = np.array(c.snapshot(buf, n), float); x = s - s.mean()
        X = np.abs(np.fft.rfft(x * np.hanning(len(x)))) ** 2
        fq = np.fft.rfftfreq(len(x), 1 / 38400)
        p.append(X[(fq > 7000) & (fq < 15000)].mean())
    return 10 * np.log10(np.median(p))

def rssi():
    v = [c.chip("at1846_read_reg", 0x1B) >> 8 for _ in range(7)]
    return float(np.median([x for x in v if x < 0xE0]))

names = ["mod", "wide", "wide+fast", "mod+fixed"]
apb2 = c.u32(C.RCC_APB2ENR)
q = {k: [] for k in names}
with bench.quiet(c):
  try:
    c.w32(C.RCC_APB2ENR, apb2 | (1 << 11))
    for rnd in range(ROUNDS):
        for name in (names if rnd % 2 == 0 else names[::-1]):
            setup(name, REF); nref = hf_db()
            setup(name, SIG); nsig = hf_db(); rs = rssi()
            q[name].append(nref - nsig)
            print("round %d %-10s quieting %5.1f dB  (noise %5.1f -> %5.1f, rssi %.0f)" % (rnd, name, nref - nsig, nref, nsig, rs), flush=True)
    print("mean quieting: " + "  ".join("%s %.1f" % (k, np.mean(v)) for k, v in q.items()), flush=True)
    setup("mod", REF); nref = hf_db(20)
    setup("mod", SIG)
    table = struct.unpack("<I", r.peek(CCR1, 4))[0]
    print("tracking filter, mod setup, table value %d:" % table, flush=True)
    for v in [table, 2400, 2800, 3200, 3600, 4000, 4095, table]:
        r.poke(CCR1, struct.pack("<I", v), any_addr=True); time.sleep(0.15)
        print("  pwm %4d  rssi %.0f  quieting %5.1f dB" % (v, rssi(), nref - hf_db(10)), flush=True)
  finally:
    c.w32(C.TIM1, 0); c.w32(C.TIM1 + 0x0C, 0); c.w32(C.DMA1_CH5, 0); c.w32(C.RCC_APB2ENR, apb2)
    c.w32(TF, 0)
