"""HackRF side: start a looped FM signal on 145.650, stop it, send the Morse ID. Set F first; amateur frequencies only."""
import subprocess, sys, time
import numpy as np
sys.path.insert(0, 'tools')
from aistx import MORSE
FS, F, LO, ERR = 2000000, 145650000, 100000, -750
def write(path, freq_hz):                 # instantaneous deviation at 8 kHz steps -> int8 IQ
    f = np.repeat(freq_hz, FS // 8000); f = np.convolve(np.r_[f[-125:], f, f[:125]], np.ones(250) / 250, 'same')[125:-125]
    n = len(f); ph = 2 * np.pi * np.cumsum(f - f.mean() + LO + ERR) / FS
    ph += np.arange(n) / n * (2 * np.pi * round(ph[-1] / 2 / np.pi) - ph[-1])        # seamless loop
    o = np.empty(2 * n, np.int8); o[::2] = np.round(100 * np.cos(ph)); o[1::2] = np.round(100 * np.sin(ph)); o.tofile(path)
def tones(path, parts, secs=1.0):
    t = np.arange(int(8000 * secs)) / 8000; write(path, sum(d * np.sin(2 * np.pi * f * t) for f, d in parts))
def dcs(path, word23, dev, tone=(1000, 1000)):
    n = 8000 * 23 * 6 / 134.4; t = np.arange(int(n)); b = [(word23 >> i) & 1 for i in range(23)]
    w = np.array([b[int(i * 134.4 / 8000) % 23] for i in t]) * 2. - 1; w = np.convolve(np.r_[w[-20:], w, w[:20]], np.ones(21) / 21, 'same')[20:-20]
    write(path, dev * w + tone[1] * np.sin(2 * np.pi * tone[0] * t / 8000))
def morse(path, call):
    k = []; d = 480
    for ch in 'DE ' + call + ' TEST':
        if ch == ' ': k += [0] * d * 4; continue
        for e in MORSE[ch]: k += [1] * d * (3 if e == '-' else 1) + [0] * d
        k += [0] * d * 2
    k = np.array([0] * 2400 + k + [0] * 2400); write(path, 2500 * k * np.sin(2 * np.pi * 700 * np.arange(len(k)) / 8000))
def cmd(path, gain=0): return ['hackrf_transfer', '-t', path, '-f', str(F - LO), '-s', str(FS), '-a', '0', '-x', str(gain)]
class On:
    def __init__(s, path, gain=0, call=None): s.a = (path, gain); s.call = call
    def __enter__(s):
        s.p = subprocess.Popen(cmd(*s.a) + ['-R'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); s.t = time.time(); time.sleep(1.2); return s
    def __exit__(s, *a):
        s.p.terminate(); s.p.wait(10); time.sleep(.5)
        if s.call: morse('out/band220/id.iq', s.call); subprocess.run(cmd('out/regtest/id.iq', s.a[1]), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=40)
        print('on air %.0f s, ID sent: %s' % (time.time() - s.t, bool(s.call)))
