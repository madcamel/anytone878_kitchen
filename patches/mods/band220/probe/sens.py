"""sens.py CALL F_MHZ.. : receive sensitivity, band against band. HackRF power (its gain setting, dB) at which the FM noise reading falls
to 45 and 30: independent of the RSSI scale. Lower = more sensitive, antennas included. ~15 s per frequency."""
import signal; from lib import *
call = sys.argv[1]; signal.signal(signal.SIGTERM, lambda *a: sys.exit(1)); G = (6, 10, 14, 18, 22)
with Band() as b:
    for f in [float(x) for x in sys.argv[2:]]:
        b.tune(f); idle = b.rssi(30)
        if idle[1] < 45: print(f, 'busy'); continue
        sig.F = round(f * 1e6); sig.tones('out/band220/tone.iq', [(1000, 1500)]); v = []
        for g in G:
            with sig.On('out/band220/tone.iq', g, call if g == G[-1] else None): v.append(b.rssi(25))
        n = [x[1] for x in v]; at = lambda t: float(np.interp(-t, [-x for x in n], G)) if min(n) <= t <= max(n) else float('nan')
        print('%.2f idle rssi %.0f noise %.0f | noise at gain %s: %s | needs %.1f dB for 45, %.1f dB for 30' % (f, *idle, G, n, at(45), at(30)), flush=True)
