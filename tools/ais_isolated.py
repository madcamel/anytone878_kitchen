"""ais_isolated.py GAINS CALL [SPACINGS_MS] : mod decode rate for packets every 40 ms (bench habit: the
squelch stays open) vs isolated packets (like real traffic: squelch opens per burst). TRANSMITS on 145.650
(HackRF, Morse ID); the mod is pointed there with its test frequency. Run from tools/."""
import struct, subprocess, sys, time
sys.path.insert(0, ".")
import aiscap as C, aissweep as SW, aistx
from radio import Radio

F = 14565000
r = Radio(); c = C.Cap(r)
assert c.u32(C.RX_FREQ_A) == F, "main side isn't on 145.650"
base = r.mods()["ais"]["ram"]; TF = base + 1580
bursts = lambda: struct.unpack("<I", r.peek(base + 1576 + 32, 4))[0]
gains = [int(g) for g in sys.argv[1].split(",")]
call = sys.argv[2]
spacings = [int(s) for s in sys.argv[3].split(",")] if len(sys.argv) > 3 else [40, 600]
off = aistx.LO_OFFSET + SW.ERROR
burst = aistx.burst(SW.MSG, off)
files = {}
for sp in spacings:
    n = 250 if sp <= 100 else 30
    cyc = bytearray(2 * int(sp / 1000 * aistx.FS)); cyc[:len(burst)] = burst
    p = SW.OUT / ("iso%d.iq" % sp)
    with open(p, "wb") as fh:
        for _ in range(n): fh.write(cyc)
        fh.write(aistx.morse("DE " + call, off))
    files[sp] = (p, n)
saved = {o: r.peek(C.SETTINGS + o, 1) for o in (0x0B, 0x2D)}
try:
    for o in saved: r.poke(C.SETTINGS + o, b"\0", any_addr=True)
    c.w32(TF, F); c.retune(); time.sleep(1.0)
    for i, g in enumerate(gains):
        for sp in (spacings if i % 2 == 0 else spacings[::-1]):
            p, n = files[sp]
            b0 = bursts()
            subprocess.run(["hackrf_transfer", "-t", str(p), "-f", str(F * 10 - aistx.LO_OFFSET), "-s", str(aistx.FS),
                            "-a", "0", "-x", str(g)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(0.5)
            print("gain %2d  every %4d ms  decoded %3.0f%%  (%d of %d)" % (g, sp, 100 * (bursts() - b0) / n, bursts() - b0, n), flush=True)
finally:
    for o, v in saved.items(): r.poke(C.SETTINGS + o, v, any_addr=True)
    c.w32(TF, 0); c.retune(); print("restored", flush=True)
