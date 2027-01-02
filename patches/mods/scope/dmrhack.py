"""dmrhack.py MHZ [GAIN] : DMR calls from a HackRF into the scope's # mode: transmits (the radio's own DMR ID is the source), so the owner's
go-ahead, an amateur frequency, and it listens first. Handheld and repeater, colour codes, slots, group and private; # pressed before the
call and during it. Checks colour code, slot, called and calling ID, audio, and that the scope keeps the screen and nothing transmits."""
import itertools, signal, struct, subprocess, sys, time
from pathlib import Path
ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(Path(__file__).parent), str(ROOT / "tools"), str(ROOT / "patches")]
import dmrsig as D, mod as SM, scopeview
signal.signal(signal.SIGTERM, lambda *a: sys.exit(1))
f, gain = round(float(sys.argv[1]) * 1e5), sys.argv[2] if len(sys.argv) > 2 else "16"
only = sys.argv[3].split(",") if len(sys.argv) > 3 else None
assert 14410000 <= f <= 14790000 or 43000000 <= f <= 44990000, "amateur bands only"
NAMES = {n: int(a, 16) for a, n in (x.split()[:2] for p in ("names", "globals") for x in (ROOT / "annotations" / (p + ".txt")).read_text().splitlines() if x[:1] in "02")}
V = scopeview.View(); r = V.r; rd = lambda n: r.peek(NAMES[n], 1)[0]
OWN = int(r.peek(NAMES["dmr_own_id_bcd"], 4).hex()); assert OWN, "no DMR ID in the radio"
PPM, LO, IQ = -5.15, 100000, ROOT / "out" / "scopedmr.iq"
CASES = {"ms1": ("ms", 1, 1, 1, 99, 0), "ms2": ("ms", 11, 1, 0, 1234567, 0), "bs1": ("bs", 7, 1, 1, 3100, 0), "bs2": ("bs", 15, 2, 1, 9, 0),
         "msd": ("ms", 5, 1, 1, 91, 1), "bsd": ("bs", 2, 2, 0, 7654321, 1)}      # kind, CC, slot, group, called, pressed during the call


def heard():
    dst, src, mode, cc, slot, grp = struct.unpack("<IIBBBB", V.rd(SM.O_CUR + 128, 12))
    return mode, cc, slot, grp, dst, int(struct.pack("<I", src).hex())


def press():
    r.poke(V.S + SM.O_CURSOR, struct.pack("<I", f)); r.key(SM.HASH)


bad = 0
V.open(); time.sleep(.7)
try:
    for _ in SM.RANGES:
        rg = SM.RANGES[V.rd(SM.O_RANGE, 1)[0]]
        if rg[1] <= f < rg[1] + rg[2] * 1250: break
        r.key(SM.UP); time.sleep(.2)
    press(); time.sleep(1.5); assert V.state() == SM.ST_LISTEN and not rd("ana_sq_open"), "the frequency is in use"
    r.key(SM.HASH); time.sleep(.4)
    for name, (kind, cc, slot, grp, dst, during) in CASES.items():
        if only and name not in only: continue
        D.write(IQ, kind, cc, slot, D.call(kind, cc, slot, grp, dst, OWN, 5), LO + PPM * f / 1e5)
        if not during: press(); time.sleep(1.2)
        p = subprocess.Popen(["hackrf_transfer", "-t", str(IQ), "-f", str(f * 10 - LO), "-s", str(D.FS), "-a", "0", "-x", gain], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(1.5 if during else .3); t0 = time.time(); T = {}; h = None; tx = lost = 0
        if during: press(); time.sleep(.25)
        while p.poll() is None:
            time.sleep(.08)                       # polling flat out starves the scope's task
            h2 = heard(); t = time.time() - t0
            if h2[0] == 2: T.setdefault("DMR", t)
            if h2[1] == cc and h2[0] == 2: T.setdefault("CC", t)
            if h2[4]: T.setdefault("call", t); h = h2
            if rd("rx_audio_open"): T.setdefault("audio", t)
            tx |= rd("rf_tx_active"); lost |= r.peek(0x20000951, 1)[0] != SM.SCOPE_ID
        want = (2, cc, slot if kind == "bs" else h and h[2], grp, dst, OWN); ok = h == want and "audio" in T and not tx and not lost
        bad += not ok
        print("%s %s %s CC%d %s%d, # %s the call: %s%s" % ("ok  " if ok else "FAIL", name, kind, cc, "TG" if grp else "ID", dst, "during" if during else "before",
              ", ".join("%s %.1f s" % k for k in T.items()) or "nothing", "" if ok else "  got %s tx %d lost %d" % (h and h[:5], tx, lost)), flush=True)
        if lost: V.close(); V.open(); time.sleep(.7)
        elif V.state() == SM.ST_LISTEN: r.key(SM.HASH)
        time.sleep(.5)
finally:
    IQ.unlink(missing_ok=True)
    if V.state() == SM.ST_LISTEN: r.key(SM.HASH); time.sleep(.4)
    V.close()
print("%d failed" % bad if bad else "all passed")
