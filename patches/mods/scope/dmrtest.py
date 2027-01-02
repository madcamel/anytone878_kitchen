"""dmrtest.py [--save] SECONDS MHZ..: listening (#) on real signals, receive only: what the scope says it hears, how fast, and that
stock neither opens its call screen over it nor transmits. --save: then, still listening, run both of stock's save functions, restart
the radio as if switched off and on, and compare settings, channel records and frequencies with those before."""
import struct, sys, time
from pathlib import Path
ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(Path(__file__).parent), str(ROOT / "tools"), str(ROOT / "patches")]
from radio import Radio
import mod as SM, scopeview
NAMES = {n: int(a, 16) for a, n in (x.split()[:2] for f in ("names", "globals") for x in (ROOT / "annotations" / (f + ".txt")).read_text().splitlines() if x[:1] in "02")}
SCREEN, TX, AUDIO = 0x20000951, 0x200001B1, NAMES["rx_audio_open"]
MODE = ("nothing", "FM", "DMR")
args = [a for a in sys.argv[1:] if a[0] != "-"]
sec, freqs = float(args[0]), [round(float(a) * 1e5) for a in args[1:]]
V = scopeview.View(); r = V.r


def kept():
    rs = b"".join(r.peek(0x20007FF8 + i, 128) for i in (0, 128))
    d = {"settings[%#04x]" % i: b for i, b in enumerate(rs)}
    for n, a in (("chan_rec_a", 0x200049B8), ("chan_rec_b", 0x20004A38)):
        b = r.peek(a, 128); d.update({"%s+%#04x" % (n, i): b[i:i + 4].hex() for i in range(0, 128, 4)})
    d.update({n: V.u32(a) for n, a in (("rx_freq_a", 0x200003C4), ("rx_freq_b", 0x200003C8), ("tx_freq_a", 0x200003B8))})
    return d


def heard():
    dst, src, mode, cc, slot, grp, n = struct.unpack("<IIBBBBB", V.rd(SM.O_CUR + 128, 13))
    return mode, cc, dst, struct.pack("<I", src).hex().lstrip("0"), slot, grp


def listen(f):
    for _ in SM.RANGES:
        rg = SM.RANGES[V.rd(SM.O_RANGE, 1)[0]]
        if rg[1] <= f < rg[1] + rg[2] * 1250: break
        r.key(SM.UP); time.sleep(.2)
    r.poke(V.S + SM.O_CURSOR, struct.pack("<I", f)); t0 = time.time(); r.key(SM.HASH); time.sleep(.2)
    assert V.state() == SM.ST_LISTEN, "not listening"
    seen, t_audio = [], None
    while time.time() - t0 < sec:
        time.sleep(.08)                           # polling flat out starves the scope's task
        h, t = heard(), time.time() - t0
        if h[0] and (not seen or seen[-1][1] != h): seen.append((t, h))
        if t_audio is None and t > .3 and r.peek(AUDIO, 1)[0]: t_audio = t
        assert not r.peek(TX, 1)[0], "TRANSMITTING"
        assert r.peek(SCREEN, 1)[0] == SM.SCOPE_ID, "screen %d took over after %.1f s" % (r.peek(SCREEN, 1)[0], t)
    print("%.4f  audio %s" % (V.u32(V.S + SM.O_CURSOR) / 1e5, "%.1f s" % t_audio if t_audio else "-"), end="")
    for t, (m, cc, dst, src, slot, grp) in seen[:5]:
        print(" | %.1f s %s%s%s" % (t, MODE[m], " CC%d" % cc if m == 2 and cc < 16 else "", " TS%d %s%d from %s" % (slot, "TG" if grp else "ID", dst, src) if dst else ""), end="")
    print("" if seen else " | nothing", flush=True)


assert r.peek(SCREEN, 1)[0] == 0 and not r.peek(TX, 1)[0], "not on standby"
before = kept()
V.open(); time.sleep(.8)
for i, f in enumerate(freqs):
    if i: r.key(SM.HASH); time.sleep(.4)
    listen(f)
if "--save" in sys.argv:
    assert V.state() == SM.ST_LISTEN
    for n in ("settings_save_nand", "chan_rec_save_current"): r.call(NAMES[n] | 1); time.sleep(.5)
    print("saved while listening (dual watch / power save in RAM: %d %d), restarting" % (r.peek(0x20007FF8 + 0x2D, 1)[0], r.peek(0x20007FF8 + 0x0B, 1)[0]), flush=True)
    import selfflash
    try: r.poke(0xE000ED0C, struct.pack("<I", 0x05FA0004), any_addr=True)      # system reset: the radio boots from its flash
    except (OSError, IOError): pass
    try: r.s.close(); r.lock.close()
    except Exception: pass
    time.sleep(3); assert selfflash.wait_app(), "the radio did not come back"
    time.sleep(3); V = scopeview.View(); r = V.r
    # RAM survives the restart: what the session left there must not act on the stock radio
    call = lambda n, *x: r.call(NAMES[n] | 1, *x)[0] & 0xFF
    dw, dm = 0x20007FF8 + 0x2D, 0x20007FF8 + 0x49
    d0, m0 = r.peek(dw, 1), r.peek(dm, 1)
    r.poke(dm, b"\0"); assert call("digi_monitor_get") == 0, "still acts as if listening after the restart"; r.poke(dm, m0)
    r.poke(dw, bytes([1 - d0[0]])); r.call(NAMES["settings_save_nand"] | 1); time.sleep(.5)
    page = 0x2500000 if call("nand_blk_is_active", 0x2500000) else 0x2520000
    r.call(NAMES["spiflash_read_span"] | 1, page, V.S + SM.O_CUR, 128)
    stored = V.rd(SM.O_CUR, 128)[0x2D]
    assert stored == 1 - d0[0], "a later save stored the session's old dual watch setting"
    r.poke(dw, d0); r.call(NAMES["settings_save_nand"] | 1); time.sleep(.5); print("nothing left over from the session")
else:
    r.key(SM.HASH); time.sleep(.5); V.close()
time.sleep(1); after = kept()
diff = ["%s %s -> %s" % (k, before[k], after[k]) for k in before if before[k] != after[k]]
print("%d settings, channel and frequency items compared: %s" % (len(before), diff or "all as before"))
