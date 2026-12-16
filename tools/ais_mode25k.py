"""ais_mode25k.py GAINS CONFIGS CALL (configs X,Y1,Y2,S): cage test, mod decode at 145.650 with the mod's register set vs the RDA1846S
reference 25 kHz mode set (AGC target, AFC range, page-1 AGC gain table, ...). TRANSMITS on 145.650
(HackRF, Morse ID); the mod is pointed there with its test frequency. Run from tools/."""
import struct, subprocess, sys, time
sys.path.insert(0, ".")
import aiscap as C, aissweep as SW, aistx
from radio import Radio

F = 14565000
SECS = 8
P1_25K = {0x06: 0x0024, 0x07: 0x0214, 0x08: 0x0224, 0x09: 0x0314, 0x0A: 0x0324, 0x0B: 0x0344,
          0x0C: 0x0384, 0x0D: 0x1384, 0x0E: 0x1B84, 0x0F: 0x3F84, 0x12: 0xE0EB}
CORE = {0x32: 0x7564, 0x66: 0xFF2E}
SQ = {0x3A: 0x44C3, 0x3C: 0x172C, 0x3F: 0x29D2, 0x48: 0x2141, 0x62: 0x2346, 0x65: 0x248A}

r = Radio(); c = C.Cap(r)
base = r.mods()["ais"]["ram"]; TF = base + 1580
bursts = lambda: struct.unpack("<I", r.peek(base + 1576 + 32, 4))[0]

def locked(fn):
    sem = c.u32(C.BUS_SEM)
    for _ in range(100):
        if c.call("OSSemAccept", sem): break
        time.sleep(0.01)
    else:
        raise IOError("bus busy")
    try:
        return fn()
    finally:
        c.call("OSSemPost", sem)

def page1(regs):
    def go():
        c.call("at1846_write_reg", 0x7F, 1)
        try:
            for k, v in regs.items(): c.call("at1846_write_reg", k, v)
        finally:
            c.call("at1846_write_reg", 0x7F, 0)
    locked(go)

def tune():
    c.w32(0x200003C4, F); c.w32(0x200003C8, F)
    c.w32(TF, F); c.call("rf_freq_select_active"); c.call("rf_cmd_post", 1); time.sleep(1.5)   # mod re-applies its set
    assert c.u32(C.RX_FREQ) == F

def config(name):
    tune()                                         # back to the plain mod state every time
    if name in ("Y1", "Y2"):
        for k, v in CORE.items(): c.chip("at1846_write_reg", k, v)
        page1(P1_25K)
    if name == "S":                                # reference soft-mute value
        c.chip("at1846_write_reg", 0x47, 0x7FFF)
    if name == "Y2":
        for k, v in SQ.items(): c.chip("at1846_write_reg", k, v)
    time.sleep(0.3)

gains = [int(g) for g in sys.argv[1].split(",")]
names = sys.argv[2].split(",")
off = aistx.LO_OFFSET + round(SW.ERROR * F / 14565000)
burst = aistx.burst(SW.MSG, off)
cyc = bytearray(2 * int(0.04 * aistx.FS)); cyc[:len(burst)] = burst
iq = SW.OUT / "m25.iq"
with open(iq, "wb") as fh:
    for _ in range(int(SECS / 0.04)): fh.write(cyc)
    fh.write(aistx.morse("DE " + sys.argv[3], off))
saved = {o: r.peek(C.SETTINGS + o, 1) for o in (0x0B, 0x2D)}
res = {}
try:
    for o in saved: r.poke(C.SETTINGS + o, b"\0", any_addr=True)
    for i, g in enumerate(gains):
        for name in (names if i % 2 == 0 else names[::-1]):
            config(name)
            b0 = bursts()
            subprocess.run(["hackrf_transfer", "-t", str(iq), "-f", str(F * 10 - aistx.LO_OFFSET), "-s", str(aistx.FS),
                            "-a", "0", "-x", str(g)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(0.3)
            held = c.chip("at1846_read_reg", 0x32)
            res[(g, name)] = 100 * (bursts() - b0) / (SECS / 0.04)
            print("gain %2d %-3s decoded %3.0f%%  (0x32 now %04x)" % (g, name, res[(g, name)], held), flush=True)
finally:
    for o, v in saved.items(): r.poke(C.SETTINGS + o, v, any_addr=True)
    page1({0x06: 0x0014, 0x07: 0x020C, 0x08: 0x0214, 0x09: 0x030C, 0x0A: 0x0314, 0x0B: 0x0324,
           0x0C: 0x0344, 0x0D: 0x1344, 0x0E: 0x1B44, 0x0F: 0x3F44, 0x12: 0xE0EB})
    c.chip("at1846_write_reg", 0x47, 0x7F2F)       # the stock retune doesn't rewrite soft mute
    c.w32(TF, 0); c.retune(); print("restored to %.4f" % (c.u32(C.RX_FREQ_A) / 1e5), flush=True)
