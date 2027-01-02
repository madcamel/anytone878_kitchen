"""verify.py CALL : the flashed mod on the radio, region byte untouched: tuning, squelch with and without a signal, PTT refused."""
import signal, lib; from lib import *
call = sys.argv[1]; signal.signal(signal.SIGTERM, lambda *a: sys.exit(1)); POP = next(int(l.split()[0], 16) for l in open('annotations/globals.txt') if l.split()[1:2] == ['popup_id'])
inham = lib.ham; ok = lambda n, v: print('ok  ' if v else 'FAIL', n, flush=True)
with Band() as b:
    b.poke(REGION, b.sv[REGION]); b.poke(P220, [0]); print('region', b.r.peek(REGION, 1)[0])
    sq = lambda: sum(b.r.peek(0x2000003E, 1)[0] != 0 for _ in range(20))
    lib.ham = lambda f: None
    for f in (200.5, 222.05, 250.0, 285.9, 146.5, 446.0): b.tune(f); ok('%.2f tunes, lock, squelch shut (%d/20)' % (f, sq()), b.rd(0x0d) >> 15 == 1 and sq() == 0)
    lib.ham = inham; b.tune(223.46); print('49 = %04x' % b.rd(0x49), 'idle', b.rssi())
    sig.F = 223460000; sig.tones('out/band220/tone.iq', [(1000, 1500)])
    with sig.On('out/band220/tone.iq', 30, call): n = sq(); ok('223.46 squelch opens on a signal (%d/20), rssi %s' % (n, b.rssi()), n >= 18)
    time.sleep(1); ok('squelch shuts again', sq() == 0)
    b.keyed = True; b.r.key(0x18); tx = 0; pop = set()
    for _ in range(40): tx |= b.r.peek(C.RF_TX_ACTIVE, 1)[0]; pop.add(b.r.peek(POP, 1)[0]); time.sleep(.01)
    b.unkey(); ok('PTT on 223.46 refused (popups %s)' % sorted(pop), tx == 0); time.sleep(1.5)
    if b.r.peek(POP, 1)[0]: b.r.key(0x0E); time.sleep(.5)
