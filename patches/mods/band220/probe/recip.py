"""recip.py CALL : weak HackRF carrier, in band, same HackRF gains; the radio's signal and idle noise -> S/N at 147.9 and 222.05."""
import signal; from lib import *
call = sys.argv[1]; signal.signal(signal.SIGTERM, lambda *a: sys.exit(1))
with Band() as b:
    for f in (147.9, 222.05):
        b.tune(f); idle = b.rssi(40)
        if idle[1] < 45: print(f, 'busy'); continue
        sig.F = round(f * 1e6); sig.tones('out/band220/tone.iq', [(1000, 1500)]); r = []
        for g in (10, 20, 30):
            with sig.On('out/band220/tone.iq', g, call if g == 30 else None): r.append((g, *b.rssi()))
        print('%.2f idle %s ' % (f, idle), ' '.join('gain %d: rssi %.0f (+%.0f) noise %.0f' % (g, a, a - idle[0], n) for g, a, n in r), flush=True)
