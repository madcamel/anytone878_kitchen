"""g7.py CALL LNA VGA F_MHZ STEP.. : one key-up under 1.5 s, mic muted. STEP = DAC + h|l (GPIO7 level), u (GPIO5 high = UHF transmit path) or s (as stock set it).
PA drive is 0 while the pins switch. HARM=n listens on harmonic n. Ham bands only, listens first, Morse ID by the HackRF."""
import os, signal, subprocess; from lib import *
call, lna, vga, f = sys.argv[1], sys.argv[2], sys.argv[3], float(sys.argv[4])
steps = [(int(s[:-1]), s[-1]) for s in sys.argv[5:]]; ham(f); HM = int(os.environ.get('HARM', 1))
assert max(d for d, _ in steps) <= 54 and len(steps) <= 4 and all(g in 'hlsu' for _, g in steps)
DW, GAP, FS, BAT = .22, .03, 2000000, 0x20001060; p = 'out/band220/tx.iq'
signal.signal(signal.SIGTERM, lambda *a: sys.exit(1)); batt = lambda b: struct.unpack('<H', b.r.peek(BAT, 2))[0]
with Band() as b:
    b.poke(P220, [0]); b.tune(f); idle = b.rssi(40); v0 = batt(b)
    print('%.3f harmonic %d idle %s battery %.2f V' % (f, HM, idle, v0 / 100))
    if idle[1] < 45: sys.exit('channel busy')
    h = subprocess.Popen(['hackrf_transfer', '-r', p, '-f', str(round(f * HM * 1e6) - 200000), '-s', str(FS), '-n', str(int(FS * 4.5)), '-a', '0', '-l', lna, '-g', vga],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); time.sleep(1.2)
    log = []; rb = []; c = b.c; t0 = time.time(); b.keyed = True; b.r.key(0x18)
    try:
        while not b.r.peek(C.RF_TX_ACTIVE, 1)[0]:
            if time.time() - t0 > 1.5: raise RuntimeError('did not key')
            time.sleep(.005)
        if c.u32(0x200003B4) != b.f10: raise RuntimeError('wrong TX frequency')
        time.sleep(.12); c.call('apc_dac_write', 0)
        with b.c.bus():
            c.call('at1846_write_reg', 0x3a, c.call('at1846_read_reg', 0x3a) & 0x8fff); r1f = c.call('at1846_read_reg', 0x1f) & 0xffff
            pins = '%04x PC4 %d PE6 %d' % (r1f, c.u32(0x4001100C) >> 4 & 1, c.u32(0x4001180C) >> 6 & 1)
            for d, g in steps:
                v = r1f if g == 's' else (r1f | 0x0c00) if g == 'u' else r1f & 0x3fff | (0xc000 if g == 'h' else 0x8000)
                c.call('apc_dac_write', 0); c.call('at1846_write_reg', 0x1f, v); time.sleep(GAP); rb.append('%04x' % (c.call('at1846_read_reg', 0x1f) & 0xffff))
                c.call('apc_dac_write', d); a = time.time(); time.sleep(DW); log.append((d, g, a, time.time(), batt(b)))
            c.call('apc_dac_write', 0); toff = time.time(); c.call('at1846_write_reg', 0x1f, r1f)
    finally: c.call('apc_dac_write', 0); b.unkey()
    on = time.time() - t0; h.wait(15); print('keyed %.2f s, PA driven %.2f s, 1F at key-up %s, readback %s' % (on, sum(x[3] - x[2] for x in log), pins, rb))
    sig.F = round(f * 1e6); sig.morse('out/band220/id.iq', call)
    subprocess.run(sig.cmd('out/band220/id.iq', 30), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=40)
x = np.fromfile(p, np.int8).astype(np.float32); x = x[::2] + 1j * x[1::2]; n = 10000; x = x[:len(x) // n * n].reshape(-1, n)
fr = np.fft.fftfreq(n, 1 / FS); S = abs(np.fft.fft(x * np.hanning(n), axis=1)) ** 2 / n ** 2; k = abs(fr - 2e5) < 2e4 * HM
L = 10 * np.log10(S[:, k].sum(1) + 1e-9); floor = np.median(np.sort(L)[:200])      # 5 ms rows
# align the recording with the log: best correlation of the on/off pattern
T = np.arange(len(L)) * .005; best = max(((np.corrcoef(L, np.any([(T - o > a - t0) & (T - o < e - t0) for _, _, a, e, _ in log], 0))[0, 1], o) for o in np.arange(0, 2.5, .005)), key=lambda z: z[0] if z[0] == z[0] else -1)
print('floor %.1f dB, alignment %.2f at %.2f s' % (floor, *best))
for d, g, a, e, mv in log:
    m = (T - best[1] > a - t0 + .04) & (T - best[1] < e - t0 - .03)
    print('  DAC %2d pins %s  level %6.1f dB  peak adc %3d  sag %.2f V' % (d, g, np.median(L[m]), abs(x[m].real).max(), (v0 - mv) / 100))
