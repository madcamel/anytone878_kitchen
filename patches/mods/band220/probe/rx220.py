"""rx220.py CALL GAIN F_MHZ.. : RX tracking filter sweep, HackRF as source (ham bands, listens first, Morse ID)."""
import signal; from lib import *
call, gain, freqs = sys.argv[1], int(sys.argv[2]), [float(x) for x in sys.argv[3:]]
for f in freqs: ham(f)
signal.signal(signal.SIGTERM, lambda *a: sys.exit(1))
with Band() as b:
    for f in freqs:
        b.tune(f); p0 = b.pwm(); idle = b.rssi(40)
        print('\n%.3f lock %d readback %04x %04x stock pwm %d idle %s' % (f, b.rd(0x0d) >> 15, b.rd(0x29), b.rd(0x2a), p0, idle), flush=True)
        if idle[1] < 45: print('busy, skipped'); continue
        PW = [400, 800, 1000, 1200, 1600, 2400] if f < 200 else [800, 2400, 3200, 3600, 3900, 4000, 4095]
        sig.F = round(f * 1e6); sig.tones('out/band220/tone.iq', [(1000, 1500)])
        with sig.On('out/band220/tone.iq', gain, call):
            print('  stock %4d' % p0, *b.rssi())
            for p in PW: b.pwm(p); print('  pwm   %4d' % p, *b.rssi(), flush=True)
            b.pwm(p0); print('  stock again', *b.rssi())
