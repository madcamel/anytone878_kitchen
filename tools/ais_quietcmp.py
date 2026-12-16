"""ais_quietcmp.py RTL.cu8 AISCAP_DIR : discriminator quieting of real AIS bursts, RTL-SDR IQ (through a
25 kHz channel filter + discriminator, as the AT1846S) vs the radio's PC0 capture. Quieting = drop of the
7-15 kHz noise power (no GMSK energy there) during a burst, vs no signal. Run from tools/."""
import sys
from pathlib import Path
sys.path.insert(0, ".")
import numpy as np
import ais

def hf(x, fs=38400):
    X = np.abs(np.fft.rfft((x - x.mean()) * np.hanning(len(x)))) ** 2
    f = np.fft.rfftfreq(len(x), 1 / fs)
    return X[(f > 7000) & (f < 15000)].mean()

W = 768                                             # 20 ms windows inside a 26 ms burst

def rtl(fn, times, off=-25000):
    FS = 1536000
    raw = np.memmap(fn, np.uint8, "r")
    taps = np.sinc(np.arange(-255, 256) * 2 * 12500 / FS) * np.hamming(511); taps /= taps.sum()
    def disc(t0, dur):
        s = int(t0 * FS); n = int(dur * FS)
        x = raw[2 * s:2 * (s + n)].astype(np.float32) - 127.4
        z = (x[0::2] + 1j * x[1::2]) * np.exp(-2j * np.pi * off * np.arange(s, s + n) / FS)
        y = np.convolve(z, taps, "same")[::40]
        return np.angle(y[1:] * np.conj(y[:-1]))
    noise = np.median([hf(disc(t, 0.03)[:W]) for t in np.arange(2.0, 100, 3.7)])
    out = []
    for t in times:
        a = disc(t - 0.03, 0.06)
        q = min(hf(a[i:i + W]) for i in range(0, len(a) - W, 32))
        out.append(10 * np.log10(noise / q))
    return out

def radio(d):
    files = sorted(Path(d).glob("*.wav"))
    vals, names = [], []
    for f in files:
        s, fs = ais.read_wav(str(f)); x = np.array(s)
        vals.append([hf(x[i:i + W]) for i in range(0, len(x) - W, 64)])
        names.append(f.name)
    noise = np.median([np.median(v) for v in vals])
    q = sorted(((10 * np.log10(noise / min(v)), n) for v, n in zip(vals, names)), reverse=True)
    return q, noise

strong = [19.32, 39.32, 79.32, 99.32]
weak = [0.95, 20.95, 60.95, 80.95, 100.95]
print("RTL-SDR (IQ -> 25 kHz -> discriminator), quieting in dB:")
print("  strong station (16 dB SNR):", " ".join("%.1f" % v for v in rtl(sys.argv[1], strong)))
print("  weak station   ( 6 dB SNR):", " ".join("%.1f" % v for v in rtl(sys.argv[1], weak)))
q, _ = radio(sys.argv[2])
print("AnyTone PC0, best 12 snapshots of %d:" % len(sorted(Path(sys.argv[2]).glob('*.wav'))),
      " ".join("%.1f(%s)" % (v, n[:4]) for v, n in q[:12]))
print("  median snapshot (noise only): %.1f" % np.median([v for v, _ in q]))
