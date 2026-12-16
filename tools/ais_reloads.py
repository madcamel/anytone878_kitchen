"""ais_reloads.py SECONDS [GAIN CALL] : count stock profile reloads over the AIS setup (0x33 leaving 0x44DD)
and squelch transitions while the mod is active. With GAIN, the HackRF sends isolated packets (one per
600 ms) on 145.650 (TRANSMITS, Morse ID) and the mod is pointed there; without, it just watches the
current frequency (real traffic on 161.975). Polls the chip, so decoding suffers meanwhile. Run from tools/."""
import subprocess, sys, time
sys.path.insert(0, ".")
import aiscap as C, aissweep as SW, aistx
from radio import Radio

SQ = 0x2000003E
r = Radio(); c = C.Cap(r)
base = r.mods()["ais"]["ram"]; TF = base + 1580
secs = float(sys.argv[1])
tx = None
F = c.u32(C.RX_FREQ_A)
saved = {o: r.peek(C.SETTINGS + o, 1) for o in (0x0B, 0x2D)}
try:
    if len(sys.argv) > 3:
        assert F == 14565000, "main side isn't on 145.650"
        off = aistx.LO_OFFSET + SW.ERROR
        burst = aistx.burst(SW.MSG, off)
        cyc = bytearray(2 * int(0.6 * aistx.FS)); cyc[:len(burst)] = burst
        p = SW.OUT / "reload.iq"
        with open(p, "wb") as fh:
            for _ in range(int(secs / 0.6) + 2): fh.write(cyc)
            fh.write(aistx.morse("DE " + sys.argv[3], off))
        c.w32(TF, F); c.retune(); time.sleep(1.0)
        tx = subprocess.Popen(["hackrf_transfer", "-t", str(p), "-f", str(F * 10 - aistx.LO_OFFSET), "-s", str(aistx.FS),
                               "-a", "0", "-x", sys.argv[2]], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(1.2)
    n = reverts = opens = 0
    last_sq = r.peek(SQ, 1)[0]; reverted = False; gaps = []
    t_rev = None
    end = time.monotonic() + secs
    while time.monotonic() < end:
        v = c.chip("at1846_read_reg", 0x33); sq = r.peek(SQ, 1)[0]; n += 1
        now = time.monotonic()
        if v != 0x44DD and v < 0xFF00 and not reverted:
            reverted, reverts, t_rev = True, reverts + 1, now
        elif v == 0x44DD and reverted:
            reverted = False; gaps.append(now - t_rev)
        if sq and not last_sq:
            opens += 1
        last_sq = sq
    print("%d polls in %.0f s (%.1f ms each): squelch opened %d times, AIS setup overwritten %d times"
          % (n, secs, 1000 * secs / n, opens, reverts), flush=True)
    if gaps:
        print("time until the mod put it back: median %.0f ms, max %.0f ms" % (1000 * sorted(gaps)[len(gaps) // 2], 1000 * max(gaps)))
finally:
    if tx: tx.wait()
    for o, v in saved.items(): r.poke(C.SETTINGS + o, v, any_addr=True)
    if len(sys.argv) > 3:
        c.w32(TF, 0); c.retune()
    print("done", flush=True)
