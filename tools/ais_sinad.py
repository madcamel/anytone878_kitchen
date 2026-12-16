"""ais_sinad.py CALL GAINS AMP : SINAD (1 kHz tone, 2.4 kHz dev) vs HackRF level, stock vs ais register set. TRANSMITS on 145.650. Run from tools/."""
import math, subprocess, sys, time
sys.path.insert(0, ".")
import numpy as np
import aiscap as C, aissweep as SW, aistx
from radio import Radio
FREQ = 14565000
OFF = aistx.LO_OFFSET + SW.ERROR
MOD = {0x32: 0x44D5, 0x33: 0x44DD, 0x34: 0x2392, 0x35: 0x50A9, 0x36: 0x50A9, 0x3C: 0x1A32,
       0x41: 0x4006, 0x3A: 0x40C3, 0x3F: 0x28D0, 0x48: 0x203E, 0x50: 0x010B, 0x56: 0x0B02,
       0x60: 0x101E, 0x58: 0x80E5, 0x0A: 0x43A0, 0x15: 0x1F00}
def wide(c):
    r30 = c.chip("at1846_read_reg", 0x30) | 0x3000
    c.chip("at1846_write_reg", 0x30, r30 & ~0x20); c.chip("at1846_write_reg", 0x30, r30)
def cfg(c, name):
    c.retune()
    if name == "mod":
        for k, v in MOD.items(): c.chip("at1846_write_reg", k, v)
    else:
        for k, v in {0x58: 0x80E5, 0x0A: 0x43A0, 0x15: 0x1F00}.items(): c.chip("at1846_write_reg", k, v)
    wide(c); time.sleep(0.3)
def noise(c, buf, n, k=6):
    p, rs = [], []
    for _ in range(k):
        s = np.array(c.snapshot(buf, n), float); x = s - s.mean()
        X = np.abs(np.fft.rfft(x * np.hanning(len(x)))) ** 2; f = np.fft.rfftfreq(len(x), 1 / 38400)
        tone = X[(f > 950) & (f < 1050)].sum(); tot = X[(f > 300) & (f < 15000)].sum()
        p.append(10 * math.log10(tot / max(tot - tone, 1e-9))); rs.append(c.chip("at1846_read_reg", 0x1B) >> 8)
    return np.median(p), np.median(rs)
call = sys.argv[1]; gains = [int(g) for g in sys.argv[2].split(",")]
r = Radio(); c = C.Cap(r)
assert c.u32(C.RX_FREQ_A) == FREQ
base = r.mods()["ais"]["ram"]; TF = base + 1580
buf, length = C.buffer_for(r.mods()); n = length // 2
amp = float(sys.argv[3]) if len(sys.argv) > 3 else 100.0
secs = 6.0
t = np.arange(int(secs * aistx.FS)) / aistx.FS
sig = amp * np.exp(1j * (2 * math.pi * OFF * t + (2400 / 1000) * np.sin(2 * math.pi * 1000 * t)))
q = np.empty(2 * len(sig), np.int8); q[0::2] = np.round(sig.real); q[1::2] = np.round(sig.imag)
iq = SW.OUT / "cw.iq"
with open(iq, "wb") as f:
    f.write(q.tobytes()); f.write(aistx.morse("DE " + call, OFF))
apb2 = c.u32(C.RCC_APB2ENR); saved = {o: r.peek(C.SETTINGS + o, 1) for o in (0x0B, 0x2D)}
try:
    for o in saved: r.poke(C.SETTINGS + o, b"\0", any_addr=True)
    c.w32(TF, 0); c.w32(C.RCC_APB2ENR, apb2 | (1 << 11))
    ref = {}
    for name in ("stock", "mod"):
        cfg(c, name); ref[name] = noise(c, buf, n, 10)
        print("no signal  %-5s sinad %5.1f dB  rssi %d" % (name, *ref[name]), flush=True)
    for g in gains:
        tx = subprocess.Popen(["hackrf_transfer", "-t", str(iq), "-f", str(FREQ * 10 - aistx.LO_OFFSET), "-s", str(aistx.FS),
                               "-a", "0", "-x", str(g)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(1.3)
        out = []
        for name in ("stock", "mod"):
            cfg(c, name); p, rs = noise(c, buf, n)
            out.append("%s SINAD %5.1f dB rssi %d" % (name, p, rs))
        tx.wait()
        print("gain %2d amp %3d  " % (g, amp) + "   ".join(out), flush=True)
finally:
    c.w32(C.TIM1, 0); c.w32(C.TIM1 + 0x0C, 0); c.w32(C.DMA1_CH5, 0); c.w32(C.RCC_APB2ENR, apb2)
    for o, v in saved.items(): r.poke(C.SETTINGS + o, v, any_addr=True)
    c.retune(); print("restored", flush=True)
