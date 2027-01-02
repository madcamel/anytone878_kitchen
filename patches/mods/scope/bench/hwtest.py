"""Hardware test for the scope mod (radio running a +scope image, debug channel, never transmits):
snapshot ~580 items of radio state (settings, channel records, frequencies, key table, AT1846S config
registers, tracking filter, GPIO outputs, task states, PC-mode/power-save/squelch flags), run a scope
session with every control (ranges, knob, next signal, list, zoom, listen, Exit) while checking the OS keeps
ticking, snapshot again and print every difference. Then a session ended by a stock screen takeover while
listening (the only path that runs chan_apply on the scan task) and the scan stack's high-water mark. Dual watch
churns a few items on its own (reg 0x17/0x1F/0x2C, TIM3 CCR1, GPIOD LED bit, task 12 state): --idle runs no
scope session in between, to see that baseline.

    .venv/bin/python patches/mods/scope/hwtest.py [--idle] [LISTEN_MHZ]     (default 162.55, a NOAA channel)"""
import sys, time, struct
from pathlib import Path
ROOT = Path(__file__).resolve().parents[4]
sys.path[:0] = [str(Path(__file__).parent), str(ROOT / "patches/mods/scope"), str(ROOT / "tools"), str(ROOT / "patches")]
from radio import Radio
import mod as SM
import scopeview

IDLE = "--idle" in sys.argv
LISTEN = round(float(([a for a in sys.argv[1:] if a[0] != "-"] or ["162.55"])[0]) * 1e5)
r = Radio()
V = scopeview.View(r)
S, BOOT = V.S, r.mods()["scope"]["boot_ram"]
call = lambda a, *x: r.call(a | 1, *x)[0]
rr1 = lambda g: call(0x0807a73a, g) & 0xFFFF   # at1846_read_reg: only while holding at1846_bus_sem. Unlocked reads collide
                                               # with dual watch's profile loads: garbage, even a damaged AGC table
SEM = 0x20000C10


def bus(main=False):
    """take at1846_bus_sem; main: at a moment when RF is on the main side"""
    for _ in range(400):
        if call(0x08096988, u32(SEM)) & 0xFFFF:
            if not main or r.peek(0x20000CB8, 1)[0] == r.peek(0x20008024, 1)[0]: return
            free()
        time.sleep(0.013)
    raise SystemExit("can't get the RF chip")


free = lambda: call(0x08096C1C, u32(SEM))
u32 = lambda a: struct.unpack("<I", r.peek(a, 4))[0]
STATUS_REGS = {0x0D, 0x0F, 0x13, 0x1A, 0x1B, 0x1C, 0x1D, 0x1E, 0x20, 0x21, 0x22, 0x23, 0x29, 0x2A, 0x3B, 0x7A,
               0x70, 0x78, 0x7B}                     # reading these three leaves the receiver deaf (docs/rf.md)


def snap():
    d = {}
    bus(main=True)
    try:
        for g in range(0x7F):
            if g not in STATUS_REGS:
                d["at1846[%#04x]" % g] = rr1(g)
        rest(d)
    finally:
        free()
    return d


def rest(d):
    rs = r.peek(0x20007FF8, 256)
    for i, b in enumerate(rs):
        d["settings[%#04x]" % i] = b
    for n, a in (("chan_rec_a", 0x200049B8), ("chan_rec_b", 0x20004A38)):
        b = r.peek(a, 128)
        for i in range(0, 128, 4):
            d["%s+%#04x" % (n, i)] = b[i:i + 4].hex()
    for n, a in (("rx_freq_a", 0x200003C4), ("rx_freq_b", 0x200003C8), ("tx_freq_a", 0x200003B8),
                 ("tx_freq_10hz", 0x200003B4), ("rx_freq_10hz", 0x200003C0), ("cur_chan_rec", 0x200003DC),
                 ("other_chan_rec", 0x200003E0)):
        d[n] = u32(a)
    for n, a in (("screen_id", 0x20000951), ("pc_mode_active", 0x200010D4), ("powersave_active", 0x20000CB5),
                 ("ana_sq_open", 0x2000003E), ("rf_tx_active", 0x200001B1), ("rf_side", 0x20000CB8)):
        d[n] = r.peek(a, 1)[0]
    kt = r.peek(0x200001B4, 112 * 4)
    for i in range(112):
        if i != 55:
            d["key_fn_table[%d]" % i] = kt[4 * i:4 * i + 4].hex()
    d["TIM3_CCR1 (track filter)"] = u32(0x40000434)
    for p, base in (("A", 0x40010800), ("B", 0x40010C00), ("C", 0x40011000), ("D", 0x40011400), ("E", 0x40011800)):
        o = u32(base + 0x0C)
        if p == "E": o &= ~0x7F80          # LCD/keypad data bus
        if p == "B": o &= ~0x3C00          # LCD control
        d["GPIO%s_ODR" % p] = "%04x" % o
    for prio in list(range(16)) + [30, 62, 63]:
        t = u32(0x20013930 + 4 * prio)
        if t not in (0, 1):
            d["task%d.stat" % prio] = r.peek(t + 0x30, 1, raw=True)[0] & ~0x01 if prio in (0,) else r.peek(t + 0x30, 1, raw=True)[0]


def os_ok():
    a, c = u32(0x20001328), u32(0x200012E4)
    time.sleep(0.4)
    return u32(0x20001328) - a > 40 and u32(0x200012E4) - c > 40 and r.peek(0x200010D4, 1)[0] == 0


def wait_idle():
    for _ in range(40):
        if r.peek(S + 4, 1)[0] == 0:
            return True
        time.sleep(0.1)
    return False


assert r.peek(0x20000951, 1)[0] == 0 and not r.peek(0x200001B1, 1)[0]
assert os_ok(), "OS not healthy before the test"
call(0x08062994); time.sleep(1.0)             # same wake a key press does, then let it settle
before = snap()
KEYS = (SM.DOWN, SM.UP, SM.KNOB_CW, SM.KNOB_CW, SM.KNOB_CCW, SM.MENU, SM.STAR, SM.STAR, SM.P2, SM.P1)


def listen(f):
    """put the cursor on f (it must be in the range) and listen; what the radio does meanwhile"""
    for _ in SM.RANGES:
        rg = SM.RANGES[V.rd(SM.O_RANGE, 1)[0]]
        if rg[1] <= f < rg[1] + rg[2] * 1250: break
        r.key(SM.UP); time.sleep(.2)
    r.poke(S + SM.O_CURSOR, struct.pack("<I", f))
    r.key(SM.HASH); time.sleep(1.5)
    assert V.state() == SM.ST_LISTEN, "not listening"
    assert u32(0x200003DC) == S + SM.O_CUR, "not on the private channel record"
    bus(); rssi = rr1(0x1B) >> 8; free()
    print("listening on %.4f: rx %.4f, squelch %s, RSSI %d" % (f / 1e5, u32(0x200003C0) / 1e5,
          "open" if r.peek(0x2000003E, 1)[0] else "closed", rssi), flush=True)
    assert u32(0x200003C0) == f, "receiving elsewhere"


if not IDLE:
    call(0x08062994); time.sleep(0.2)
    call(u32(scopeview.FN55))
    time.sleep(3)
    assert os_ok(), "OS frozen while scope open"
    for k in KEYS:
        r.key(k); time.sleep(0.3)
    assert V.state() == SM.ST_RUN, "scope not scanning"
    p = V.progress(); time.sleep(1); assert V.progress()[:2] != p[:2], "sweep stopped"
    listen(LISTEN)
    r.key(SM.HASH); time.sleep(2)
    assert V.state() == SM.ST_RUN and r.peek(0x20000951, 1)[0] == SM.SCOPE_ID, "not back to scanning"
    p = V.progress(); time.sleep(1); assert V.progress()[:2] != p[:2], "sweep stopped after listening"
    r.key(SM.EXIT); time.sleep(0.4)
assert wait_idle(), "scope did not return to idle"
time.sleep(1.5)
assert os_ok(), "OS frozen after exit"
call(0x08062994); time.sleep(1.0)
after = snap()
diff = [(k, before[k], after.get(k)) for k in before if before[k] != after.get(k)]
print("%d items compared, %d differ" % (len(before), len(diff)))
for k, a, b in diff:
    print("  %-28s %s -> %s" % (k, a, b))

if IDLE: sys.exit()
call(u32(scopeview.FN55)); time.sleep(3)
listen(LISTEN)
r.poke(0x20000951, b"\0", any_addr=True)      # "stock took the screen": the scan task restores
assert wait_idle(), "scope did not return to idle after the screen takeover"
time.sleep(1.5)
assert os_ok(), "OS frozen after the task-side exit"
time.sleep(1); again = snap()
print("after the takeover: %s" % (["%s %s -> %s" % (k, before[k], again[k]) for k in before if before[k] != again[k]] or "no differences"))
STACK, WORDS = BOOT + SM.B_STK, SM.STACK // 4                      # scan stack in the boot-RAM slice (painted at task creation)
st = b"".join(r.peek(STACK + i, 128) for i in range(0, 4 * WORDS, 128))
unused = next((i for i in range(WORDS) if st[4 * i:4 * i + 4] != b"\xa5" * 4), WORDS)
print("scan stack: %d of %d bytes used" % (4 * (WORDS - unused), 4 * WORDS))
assert 4 * unused >= 256, "scan stack margin below 256 bytes"
