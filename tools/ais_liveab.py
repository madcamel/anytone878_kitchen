"""ais_liveab.py ROUNDS SECONDS : live A/B on 161.975 (receive only): A = the mod's setup, B = mod + fixed
max-gain AGC table + tracking filter PWM 3600. Counts the mod's decoded bursts and shore-station (type 4)
reports per block; reads the radio only at block switches. Run from tools/."""
import struct, sys, time
sys.path.insert(0, ".")
import aiscap as C
from radio import Radio

CCR1 = 0x40000434
F = 16197500
r = Radio(); c = C.Cap(r)
base = r.mods()["ais"]["ram"]
FIXED = {k: 0x3F44 for k in range(0x00, 0x10)}; FIXED[0x12] = 0xE0EB
STOCK = {0x06: 0x0014, 0x07: 0x020C, 0x08: 0x0214, 0x09: 0x030C, 0x0A: 0x0314, 0x0B: 0x0324,
         0x0C: 0x0344, 0x0D: 0x1344, 0x0E: 0x1B44, 0x0F: 0x3F44, 0x12: 0xE0EB}

def ctr():
    s = r.peek(base + 1576, 40)
    t4, = struct.unpack_from("<H", s, 0)
    frames, rep = struct.unpack_from("<2I", s, 12)
    b, = struct.unpack_from("<I", s, 32)
    return dict(bursts=b, t4=t4, frames=frames, repaired=rep)

def page1(regs):
    sem = c.u32(C.BUS_SEM)
    for _ in range(200):
        if c.call("OSSemAccept", sem): break
        time.sleep(0.01)
    else:
        raise IOError("bus busy")
    try:
        c.call("at1846_write_reg", 0x7F, 1)
        try:
            for k, v in regs.items(): c.call("at1846_write_reg", k, v)
        finally:
            c.call("at1846_write_reg", 0x7F, 0)
    finally:
        c.call("OSSemPost", sem)

rounds, secs = int(sys.argv[1]), float(sys.argv[2])
c.w32(0x200003C4, F); c.w32(0x200003C8, F)
c.call("rf_freq_select_active"); c.call("rf_cmd_post", 1); time.sleep(1.0)
assert c.u32(C.RX_FREQ) == F
tot = {"A": dict(bursts=0, t4=0, frames=0, repaired=0), "B": dict(bursts=0, t4=0, frames=0, repaired=0)}
try:
    for i in range(2 * rounds):
        name = "AB"[i % 2] if (i // 2) % 2 == 0 else "BA"[i % 2]
        c.call("rf_cmd_post", 1); time.sleep(0.6)          # clean stock + mod state
        if name == "B":
            page1(FIXED); r.poke(CCR1, struct.pack("<I", 3600), any_addr=True)
        c0 = ctr(); time.sleep(secs); c1 = ctr()
        held = struct.unpack("<I", r.peek(CCR1, 4))[0]
        d = {k: c1[k] - c0[k] for k in c0}
        for k in d: tot[name][k] += d[k]
        print("%2d %s %s  pwm now %d" % (i, name, d, held), flush=True)
    print("totals", tot, flush=True)
finally:
    page1(STOCK)
    c.retune()                                         # back to the radio's own channel
    print("restored to %.4f MHz" % (c.u32(C.RX_FREQ_A) / 1e5), flush=True)
