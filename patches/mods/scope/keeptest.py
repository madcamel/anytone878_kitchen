"""keeptest.py MHZ [GAIN]: P2 in # mode, on the radio, with DMR calls from a HackRF (transmits: owner's go-ahead, an amateur frequency).
Heard in the scope -> P2 -> VFO A holds it and plays it with Digi Monitor off, also after a restart, and not once the mark is gone.
VFO A and the settings are saved first (also to out/keeptest.json) and put back at the end."""
import json, signal, struct, subprocess, sys, time
from pathlib import Path
ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(Path(__file__).parent), str(ROOT / "tools"), str(ROOT / "patches")]
import dmrsig as D, mod as SM, scopeview, selfflash
signal.signal(signal.SIGTERM, lambda *a: sys.exit(1))
f, gain = round(float(sys.argv[1]) * 1e5), sys.argv[2] if len(sys.argv) > 2 else "16"
assert 14410000 <= f <= 14790000 or 43000000 <= f <= 44990000, "amateur bands only"
N = {n: int(a, 16) for a, n in (x.split()[:2] for p in ("names", "globals") for x in (ROOT / "annotations" / (p + ".txt")).read_text().splitlines() if x[:1] in "02")}
RS, A, PPM, LO, IQ, CC, TG = N["radio_settings"], N["chan_rec_a"], -5.15, 100000, ROOT / "out" / "keeptest.iq", 7, 3100
V = scopeview.View(); r = V.r
rd = lambda n: r.peek(N[n], 1)[0]
rec = lambda: r.peek(A, 128)
rx_main = lambda: V.u32(N["rx_freq_a"])
bad = []


def check(what, ok):
    print("%s %s" % ("ok  " if ok else "FAIL", what), flush=True)
    if not ok: bad.append(what)


def restart():
    global r, V
    try: r.poke(0xE000ED0C, struct.pack("<I", 0x05FA0004), any_addr=True)
    except (OSError, IOError): pass
    try: r.s.close(); r.lock.close()
    except Exception: pass
    time.sleep(3); assert selfflash.wait_app(log=lambda *a: None), "the radio did not come back"
    time.sleep(3); V = scopeview.View(); r = V.r


def stored():
    """VFO A as the flash has it (read through the scope's buffer, free while it is closed)"""
    assert r.peek(N["screen_id"], 1)[0] != SM.SCOPE_ID      # not V.state(): a leftover after a restart
    r.call(N["vfo_rec_read_nand"] | 1, 0, V.S + SM.O_CUR); return V.rd(SM.O_CUR, 128)


def heard_then_p2(on_air, before=lambda: None):
    """open the scope, # on f (with the call on the air or not), P2"""
    V.open(); time.sleep(.7)
    for _ in SM.RANGES:
        rg = SM.RANGES[V.rd(SM.O_RANGE, 1)[0]]
        if rg[1] <= f < rg[1] + rg[2] * 1250: break
        r.key(SM.UP); time.sleep(.2)
    r.poke(V.S + SM.O_CURSOR, struct.pack("<I", f)); r.key(SM.HASH); time.sleep(1.5)
    assert V.state() == SM.ST_LISTEN and not rd("ana_sq_open"), "the frequency is in use"
    p = air() if on_air else None
    if p: time.sleep(2.2)
    before(); r.key(SM.P2)
    if p: p.wait()
    time.sleep(1)


def air():
    return subprocess.Popen(["hackrf_transfer", "-t", str(IQ), "-f", str(f * 10 - LO), "-s", str(D.FS), "-a", "0", "-x", gain], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def plays():
    """a call: does the radio, on standby, open its speaker?"""
    p, audio = air(), 0
    while p.poll() is None: time.sleep(.1); audio |= rd("rx_audio_open"); assert not rd("rf_tx_active"), "TRANSMITTING"
    time.sleep(.7); return bool(audio)


assert r.peek(N["screen_id"], 1)[0] == 0 and not rd("rf_tx_active"), "not on standby"
settings = r.peek(RS, 128) + r.peek(RS + 128, 112)
vfo = stored()
(ROOT / "out" / "keeptest.json").write_text(json.dumps({"settings": settings.hex(), "vfo_a": vfo.hex()}))
assert len(vfo) == 128 and all(x >> 4 < 10 and x & 15 < 10 for x in vfo[:4]), "VFO A's record not read"
D.write(IQ, "bs", CC, 1, D.call("bs", CC, 1, 1, TG, int(r.peek(N["dmr_own_id_bcd"], 4).hex()), 3), LO + PPM * f / 1e5)
changed = False
try:
    changed = True; heard_then_p2(True)
    a = rec(); rs = r.peek(RS, 128)
    check("P2: standby, VFO A selected", r.peek(N["screen_id"], 1)[0] in (0, 9) and rs[0x2C] == 0 and rs[0x15] == 1)
    check("VFO A: frequency, DMR, colour code, slot, mark", a[:4].hex() == "%08d" % f and a[8] & 3 == 1 and a[0x20] == CC and a[0x21] & 0x11 == 0x10 and any(a[0x7C:]))
    r.poke(RS + 0x49, b"\0"); check("Digi Monitor off: the call is heard", plays())
    restart(); b = rec(); rs = r.peek(RS, 128)
    check("after a restart: the same record, VFO A selected", b == a and rs[0x2C] == 0 and rs[0x15] == 1)
    r.poke(RS + 0x49, b"\0"); check("after a restart, Digi Monitor off: heard", plays())
    r.poke(A + 0x7C, bytes(4)); r.call(N["chan_apply"] | 1); time.sleep(.5)
    check("without the mark: not heard", not plays())
    for side, mode in ((1, 1), (1, 0), (0, 0)):   # from side B, from a memory channel, with the volume popup still up
        r.poke(RS + 0x2C, bytes([side])); r.poke(RS + 0x15, bytes([mode])); r.call(N["sides_reload_freqs"] | 1); r.call(N["chan_apply"] | 1)
        m = rx_main(); V.open(); time.sleep(.5); rg = SM.RANGES[V.rd(SM.O_RANGE, 1)[0]]; V.close(); time.sleep(.5)
        check("side %s: the scope opens on the range of that side's frequency" % "AB"[side], rg[1] <= m < rg[1] + rg[2] * 1250)
        b0 = r.peek(N["chan_rec_b"], 128)
        heard_then_p2(False, lambda: (r.key(SM.VOL) if hasattr(SM, "VOL") else r.poke(N["popup_id"], b"\1")))
        c, rs, now = rec(), r.peek(RS, 128), stored()
        check("from side %s, %s, nothing heard, volume popup: VFO A, FM or DMR, saved; side B untouched" % ("AB"[side], "VFO" if mode else "memory"),
              rs[0x2C] == 0 and rs[0x15] == 1 and c[:4].hex() == "%08d" % f and c[8] & 3 == 2 and now == c and r.peek(N["chan_rec_b"], 128) == b0)
finally:
    IQ.unlink(missing_ok=True)
    if r.peek(N["screen_id"], 1)[0] == SM.SCOPE_ID: V.close()
    if changed:                                   # VFO A back through stock's own save, then the settings, then load it all again
        r.poke(RS + 0x2C, b"\0"); r.poke(RS + 0x15, b"\1"); r.call(N["sides_reload_freqs"] | 1)
        r.poke(A, vfo); r.call(N["chan_rec_save_current"] | 1); time.sleep(.5)
        for i in range(0, 240, 120): r.poke(RS + i, settings[i:i + 120])
        r.call(N["settings_save_nand"] | 1); time.sleep(.5); restart()
        now = stored()
        s2 = r.peek(RS, 128) + r.peek(RS + 128, 112)
        check("put back: VFO A and settings as before", now == vfo and s2 == settings)
        if s2 != settings: print("  settings", [(hex(i), settings[i], s2[i]) for i in range(240) if settings[i] != s2[i]])
print("%d failed" % len(bad) if bad else "all passed")
