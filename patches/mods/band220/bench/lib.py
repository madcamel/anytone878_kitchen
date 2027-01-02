"""lib.py : shared by the band220 scripts; recordings go to out/band220/. Borrow the main VFO/channel record in RAM (analog, simplex, no tone, LOW power), region 14 = tri-band. Restores all."""
import sys, time, struct
from pathlib import Path
ROOT = Path(__file__).resolve().parents[4]; sys.path[:0] = [str(ROOT / 'tools')]
import numpy as np, aiscap as C
from kit import hackrf
from radio import Radio, names
HAM = ((144.1, 147.99), (222.0, 225.0))
OUT = ROOT / 'out/band220'; OUT.mkdir(parents=True, exist_ok=True)
PWM = 0x40000434; REGION = 0x2000A33F; P220 = 0x20009F3D
def on(f, gain, call=None):
    """a 1 kHz tone (1.5 kHz deviation) from the HackRF on f MHz while the `with` block runs, then the Morse ID if call is given"""
    ham(f); return hackrf.On(round(f * 1e6), hackrf.tones([(1000, 1500)], f * 1e6), gain, call, OUT)
def ham(f): assert any(a + .01 <= f <= b - .01 for a, b in HAM), f
class Band:
    def __init__(s):
        s.r = Radio(); s.c = C.Cap(s.r); s.keyed = False
        if s.r.peek(C.SCREEN_ID, 1)[0] or s.r.peek(C.RF_TX_ACTIVE, 1)[0]: sys.exit('radio not idle on standby')
        s.rec = s.c.u32(0x200003DC)
        if s.rec not in (0x200049B8, 0x20004A38): sys.exit('unexpected record %x' % s.rec)
    def poke(s, a, b): s.r.poke(a, bytes(b), any_addr=True)
    def rd(s, a): return s.c.chip('at1846_read_reg', a)
    def apply(s): s.c.call('sides_reload_freqs'); s.c.call('chan_apply'); s.c.call('rf_cmd_post', 1); time.sleep(.6)
    def __enter__(s):
        s.old = s.r.peek(s.rec, 64); s.sv = {a: s.r.peek(a, 1) for a in (C.SETTINGS + 0x0B, C.SETTINGS + 0x2D, REGION, P220)}
        s.poke(C.SETTINGS + 0x0B, b'\0'); s.poke(C.SETTINGS + 0x2D, b'\0'); s.poke(REGION, [14]); return s
    def tune(s, f, power=0):
        ham(f); n = bytearray(64); n[0:4] = bytes.fromhex('%08d' % round(f * 1e5)); n[8] = power << 2; n[28] = 0xff
        n[12:20] = s.old[12:20]; n[35:51] = s.old[35:51]
        for i in (0, 32): s.poke(s.rec + i, n[i:i + 32])
        s.apply(); q = struct.unpack('<6I', s.r.peek(0x200003B4, 24)); s.f10 = round(f * 1e5)
        if q[1] != s.f10 or q[4] != s.f10: raise RuntimeError('not tuned: %s' % (q,))
    def rssi(s, n=15):
        v = [s.rd(0x1b) for _ in range(n)]; return float(np.median([x >> 8 for x in v])), float(np.median([x & 255 for x in v]))
    def pwm(s, p=None):
        if p is not None: s.c.call('frontend_tune_pwm_write', p); time.sleep(.06)
        return s.c.u32(PWM) & 0xffff
    def __exit__(s, *a):
        if s.keyed: s.unkey()
        for i in (0, 32): s.poke(s.rec + i, s.old[i:i + 32])
        for a, v in s.sv.items(): s.poke(a, v)
        s.apply(); print('restored: rx %.4f region %d' % (s.c.u32(0x200003C4) / 1e5, s.r.peek(REGION, 1)[0]))
    def unkey(s):
        for _ in range(4):
            s.r.key(0x19); e = time.time() + 2
            while s.r.peek(C.RF_TX_ACTIVE, 1)[0] and time.time() < e: time.sleep(.02)
            if not s.r.peek(C.RF_TX_ACTIVE, 1)[0]: break
        else: print('WARNING STILL KEYED', flush=True)
        s.keyed = False
