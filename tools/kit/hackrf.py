"""kit.hackrf : make test signals, transmit them with a HackRF, record with it.

TRANSMITS: only with the owner's go-ahead, and check that the frequency is clear first. tx() refuses anything outside the
amateur bands below and keeps the HackRF's amplifier off unless asked. End a test with the Morse ID (`On` does)."""
import os
import subprocess
import time
from pathlib import Path

import numpy as np

HAM = ((144.1, 147.99), (222.0, 225.0), (420.1, 449.9))              # MHz
PPM = float(os.environ.get("D878_HACKRF_PPM", "-5.15"))               # correction for the owner's HackRF
FS = 2_000_000                                                        # its lowest sample rate
LO = 100_000                                                          # tune this far below: the LO leak stays off the channel
MORSE = dict(zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789/", (
    ".- -... -.-. -.. . ..-. --. .... .. .--- -.- .-.. -- -. --- .--. --.- .-. ... - ..- ...- .-- -..- "
    "-.-- --.. ----- .---- ..--- ...-- ....- ..... -.... --... ---.. ----. -..-.").split()))
NUL = dict(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def check_ham(hz):
    """Refuse a frequency (Hz) outside the amateur bands."""
    if not any(a * 1e6 <= hz <= b * 1e6 for a, b in HAM):
        raise SystemExit("refused: %.4f MHz is not in an amateur band" % (hz / 1e6))


def offset(hz, lo=LO):
    """Where a carrier meant for `hz` belongs in the samples: above the LO, corrected for the HackRF's error."""
    return lo + PPM * hz / 1e6


# ---- signals: int8 I/Q samples

def iq(phase, amp=100):
    """Phase (radians, per sample) -> interleaved int8 I/Q."""
    o = np.empty(2 * len(phase), np.int8)
    o[::2], o[1::2] = np.round(amp * np.cos(phase)), np.round(amp * np.sin(phase))
    return o


def fm(freqs, hold, off, fs=FS, amp=100):
    """FM from deviations in Hz, each lasting `hold` output samples (may be fractional), around offset `off` Hz."""
    ends = np.floor((np.arange(len(freqs)) + 1) * hold).astype(np.int64)
    f = np.repeat(np.asarray(freqs, float) + off, np.diff(np.r_[0, ends]))
    return iq(2 * np.pi * np.r_[0, np.cumsum(f)[:-1]] / fs, amp)


def fm_loop(dev, off, fs=FS, amp=100):
    """FM from deviations in Hz at 8 kHz, smoothed and seamless when looped."""
    k = fs // 8000
    f = np.repeat(np.asarray(dev, float), k)
    f = np.convolve(np.r_[f[-k // 2:], f, f[:k // 2]], np.ones(k) / k, "same")[k // 2:-(k // 2)]
    n = len(f)
    ph = 2 * np.pi * np.cumsum(f - f.mean() + off) / fs
    return iq(ph + np.arange(n) / n * (2 * np.pi * round(ph[-1] / 2 / np.pi) - ph[-1]), amp)


def tones(parts, hz, secs=1.0):
    """A looped FM signal for carrier `hz` with audio tones: parts = [(tone Hz, deviation Hz), ...]."""
    t = np.arange(int(8000 * secs)) / 8000
    return fm_loop(sum(d * np.sin(2 * np.pi * f * t) for f, d in parts), offset(hz))


def dcs(word23, dev, hz, tone=(1000, 1000)):
    """A looped FM signal with a DCS code word (23 bits, sent LSB first) and a tone (Hz, deviation)."""
    n = int(8000 * 23 * 6 / 134.4)
    t = np.arange(n)
    b = [(word23 >> i) & 1 for i in range(23)]
    w = np.array([b[int(i * 134.4 / 8000) % 23] for i in t]) * 2. - 1
    w = np.convolve(np.r_[w[-20:], w, w[:20]], np.ones(21) / 21, "same")[20:-20]
    return fm_loop(dev * w + tone[1] * np.sin(2 * np.pi * tone[0] * t / 8000), offset(hz))


def carriers(parts, fs, secs=0.1):
    """Plain carriers: parts = [(offset Hz, dB below full scale), ...]. Loops cleanly if offset * secs is whole."""
    t = np.arange(round(fs * secs)) / fs
    z = sum(127 * 10 ** (-att / 20) * np.exp(2j * np.pi * f * t) for f, att in parts)
    if np.abs(z).max() > 127.01:
        raise ValueError("carriers add up to over full scale (%.0f)" % np.abs(z).max())
    o = np.empty(2 * len(z), np.int8)
    o[::2], o[1::2] = np.round(z.real), np.round(z.imag)
    return o


def morse(msg, off, wpm=20, fs=FS):
    """FM tone-keyed Morse (carrier stays on)."""
    dit = int(1.2 / wpm * 8000)
    keys = [0] * dit * 3
    for ch in msg.upper():
        if ch == " ":
            keys += [0] * dit * 4
            continue
        for e in MORSE[ch]:
            keys += [1] * dit * (3 if e == "-" else 1) + [0] * dit
        keys += [0] * dit * 2
    return fm(3000 * np.array(keys) * np.sin(2 * np.pi * 700 * np.arange(len(keys)) / 8000), fs / 8000, off, fs)


# ---- the HackRF

def tx_cmd(path, tune_hz, gain, carriers, fs=FS, loop=False, amp=False):
    """The hackrf_transfer command, after the checks. carriers: every frequency (Hz) the file puts on the air."""
    for f in carriers:
        check_ham(f)
    if not 0 <= int(gain) <= 47:
        raise SystemExit("HackRF gain must be 0..47")
    return ["hackrf_transfer", "-t", str(path), "-f", str(round(tune_hz)), "-s", str(fs), "-a", "1" if amp else "0",
            "-x", str(gain)] + (["-R"] if loop else [])


def tx(path, tune_hz, gain, carriers, fs=FS, loop=False, amp=False):
    """TRANSMIT a sample file. Returns the process: wait() for a file sent once, terminate() a loop."""
    cmd = tx_cmd(path, tune_hz, gain, carriers, fs, loop, amp)
    return subprocess.Popen((["timeout", "-k", "5", "540"] if loop else []) + cmd, **NUL)   # never left on the air by a killed script


def rx(path, tune_hz, n, lna, vga, fs=FS):
    """Record n samples to a file. Returns the process."""
    return subprocess.Popen(["hackrf_transfer", "-r", str(path), "-f", str(round(tune_hz)), "-s", str(fs), "-n", str(int(n)),
                             "-a", "0", "-l", str(lna), "-g", str(vga)], **NUL)


def read_iq(path):
    """A recording as complex numbers."""
    x = np.fromfile(path, np.int8).astype(np.float32)
    return x[::2] + 1j * x[1::2]


def send_id(call, hz, gain, path):
    """Transmit the Morse ID once (writes `path`)."""
    morse("DE %s TEST" % call, offset(hz)).tofile(path)
    subprocess.run(tx_cmd(path, hz - LO, gain, [hz]), timeout=40, **NUL)


class On:
    """with On(hz, samples, gain, call, dir): the looped signal is on the air; afterwards the Morse ID, if `call` is given."""
    def __init__(self, hz, samples, gain=0, call=None, dir="out/hackrf"):
        check_ham(hz)
        self.hz, self.samples, self.gain, self.call, self.dir = hz, samples, gain, call, Path(dir)

    def __enter__(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        self.samples.tofile(self.dir / "tx.iq")
        self.p, self.t = tx(self.dir / "tx.iq", self.hz - LO, self.gain, [self.hz], loop=True), time.time()
        time.sleep(1.2)
        if self.p.poll() is not None:
            raise IOError("hackrf_transfer stopped (HackRF connected?)")
        return self

    def __exit__(self, *exc):
        self.p.terminate()
        self.p.wait(10)
        time.sleep(.5)
        if self.call:
            send_id(self.call, self.hz, self.gain, self.dir / "id.iq")
        print("on air %.0f s, ID sent: %s" % (time.time() - self.t, bool(self.call)))
