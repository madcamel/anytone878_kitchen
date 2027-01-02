"""eqlab.py : train the ais mod's equaliser (tools/ais_eq25k.json) and compare it live. HackRF on 145.650, TRANSMITS.

  eqlab.py --call N0CALL record [GAIN...]     PC0 snapshots of known packets with the mod's chip setup -> out/aiseq/rec-*.npz
  eqlab.py fit                                weights from all the recordings -> out/aiseq/fit.json (no radio)
  eqlab.py --call N0CALL live FIT [GAIN...]   the running mod decodes, alternating A = its own weights (with 0x40 = --a40) and
                                              B = 0x40=0031 + FIT, by poking its RAM copy of the weights
  eqlab.py --call N0CALL vectors [GAIN]       record the build test's bursts again (vectors.json), after a change of the weights

GAIN is the HackRF's TX gain; "a40" = 40 with its amplifier on. The mod runs on 145.650 through its test_freq. Packets
are shore station reports (type 4): the mod counts them but never shows or stores them. `vectors` sends ships, with the mod's
weights zeroed: anything it decodes would go to the APRS inbox.
Bursts differ in carrier error (+-600 Hz); in recordings also in level (0, -4, -8 dB). Listens before transmitting, and
every transmission ends with the callsign in Morse. The radio isn't polled while the mod is decoding."""
import argparse, base64, json, random, struct, sys, time, zlib
from pathlib import Path
ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "tools"))
import numpy as np
import ais, aiscap as C, aisrx, aistx
from kit import hackrf

F, TRIM, FS, T = 14565000, -750, 38400, 16      # TRIM: this HackRF's own carrier error, Hz
OUT = ROOT / "out" / "aiseq"
OFF_WQ, OFF_TEST, OFF_FRAMES = 1168, 1580, 1588
OLD = json.loads((ROOT / "tools" / "ais_eq25k.json").read_text())["w"]


def packets(seed):
    r = random.Random(seed)
    return [(ais.pack([(4, 6), (0, 2), (r.randrange(2000000, 7999999), 30), (r.getrandbits(130), 130)]),
             r.choice((-600, -300, 0, 300, 600)), r.choice((0, 4, 8))) for _ in range(40)]


def make_iq(path, pk, slot, secs, call, levels):
    cyc = bytearray()
    for m, err, lv in pk:
        b = np.frombuffer(bytes(aistx.burst(m, aistx.LO_OFFSET + TRIM + err)), np.int8)
        b = np.round(b * 10 ** (-lv / 20 if levels else 0)).astype(np.int8).tobytes()
        cyc += b + bytes(2 * int(slot * aistx.FS) - len(b))
    with open(path, "wb") as f:
        n = int(secs * aistx.FS) * 2
        while n > 0:
            f.write(cyc[:n]); n -= len(cyc)
        f.write(aistx.morse("DE " + call, aistx.LO_OFFSET + TRIM))


class Rig:
    def __enter__(self):
        from radio import Radio
        self.r = r = Radio(); self.c = c = C.Cap(r); mods = r.mods(); self.tx = None
        assert not r.peek(C.SCREEN_ID, 1)[0] and not r.peek(C.RF_TX_ACTIVE, 1)[0], "radio not idle"
        assert not c.u32(C.PRIO_TBL + 4 * C.SCOPE_PRIO), "scope was opened: restart the radio"
        self.base = mods["ais"]["ram"]; self.buf, ln = C.buffer_for(mods); self.n = ln // 2
        self.apb2 = c.u32(C.RCC_APB2ENR)
        self.saved = {o: r.peek(C.SETTINGS + o, 1) for o in (0x0B, 0x2D, 0x3D)}
        self.wq = r.peek(self.base + OFF_WQ, 66)
        try:
            for o in (0x0B, 0x2D): r.poke(C.SETTINGS + o, b"\0", any_addr=True)
            r.poke(self.base + OFF_TEST, struct.pack("<I", F), any_addr=True)
            c.w32(C.RX_FREQ_A, F); c.w32(C.RX_FREQ_A + 4, F)
            c.call("rf_freq_select_active"); c.call("rf_cmd_post", 1); time.sleep(1.2)
            assert c.u32(C.RX_FREQ) == F
            assert c.chip("at1846_read_reg", 0x33) == 0x44DD and c.chip("at1846_read_reg", 0x30) & 0x3000 == 0x3000, "mod setup not active"
            noise = [c.chip("at1846_read_reg", 0x1B) & 0xFF for _ in range(15)]
            assert min(noise) > 40, "channel in use, not transmitting: %s" % noise
        except BaseException:
            self.__exit__(); raise
        return self

    def __exit__(self, *exc):
        r, c = self.r, self.c
        if self.tx and self.tx.poll() is None: self.tx.wait()       # let the Morse ID finish
        for reg in (C.TIM1, C.TIM1 + 12, C.DMA1_CH5): c.w32(reg, 0)
        c.w32(C.RCC_APB2ENR, self.apb2)
        r.poke(self.base + OFF_WQ, self.wq, any_addr=True)
        r.poke(self.base + OFF_TEST, bytes(4), any_addr=True)
        c.retune(); time.sleep(.5)
        for o, v in self.saved.items(): r.poke(C.SETTINGS + o, v, any_addr=True)
        c.retune(); print("restored to %.5f MHz" % (c.u32(C.RX_FREQ_A) / 1e5))

    def send(self, iq, gain):
        amp, x = ("1", gain[1:]) if gain[0] == "a" else ("0", gain)
        assert 0 <= int(x) <= 47
        if self.tx: self.tx.wait()
        self.tx = hackrf.tx(iq, F * 10 - aistx.LO_OFFSET, x, [F * 10], aistx.FS, amp=amp == "1")
        print("TRANSMITTING on 145.650, gain " + gain, flush=True); time.sleep(1.5)


def wq(w): return struct.pack("<33h", *(round(v * 4096) for v in w[:33]))


def record(call, gains, count=130, slot=0.04):
    seed = int(time.time()) % 100000; pk = packets(seed); iq = OUT / "tx.iq"
    make_iq(iq, pk, slot, count * 0.2 + 6, call, True)
    with Rig() as g:
        g.c.w32(C.RCC_APB2ENR, g.apb2 | 1 << 11)
        for gain in gains:
            g.send(iq, gain); g.c.chip("at1846_write_reg", 0x40, 0x31)
            x = [g.c.snapshot(g.buf, g.n) for _ in range(count)]
            assert g.tx.poll() is None and g.c.chip("at1846_read_reg", 0x40) == 0x31
            print("  rssi", g.c.chip("at1846_read_reg", 0x1B) >> 8)
            np.savez_compressed(OUT / ("rec-%d-%s.npz" % (seed, gain)), x=np.array(x, np.int16), seed=seed, slot=slot)
    iq.unlink()


class Track:
    """The transmitted cycle at 38.4 kHz: find where an equalised snapshot belongs in it."""
    def __init__(self, seed, slot):
        ref = []
        for m, _, _ in packets(seed):
            s = np.array(ais.shape(ais.line_symbols(m), FS)); ref += [s, np.full(int(slot * FS) - len(s), np.nan)]
        ref = np.concatenate(ref); self.mask = ~np.isnan(ref); self.R = np.where(self.mask, ref, 0); self.N = len(ref)
        self.f, self.f2 = np.fft.rfft(self.R), np.fft.rfft(self.R ** 2)

    def loc(self, z):
        z = z - z.mean(); k = lambda v: np.conj(np.fft.rfft(v, self.N))
        cc = np.fft.irfft(self.f * k(z), self.N); en = np.fft.irfft(self.f2 * k(np.ones(len(z))), self.N)
        q = cc / np.sqrt(np.maximum(en, 100) * (z * z).sum()); i = int(q.argmax()); return i, q[i]

    def target(self, i, n):
        k = (i + np.arange(n)) % self.N; return self.mask[k], self.R[k]


def rows(x):
    """Snapshot -> the mod's 33-sample windows after its DC removal, in ADC counts."""
    x = x.astype(float); s = np.concatenate([[0], np.cumsum(x)]); y = x[47:-48] - (s[96:] - s[:-96])[:len(x) - 95] / 96
    return np.stack([y[j:len(y) - 32 + j] for j in range(33)], 1)


def fit():
    bias = OLD[33]; data = []
    for p in sorted(OUT.glob("rec-*.npz")):
        z = np.load(p); t = Track(int(z["seed"]), float(z["slot"])); data += [(p.stem.split("-")[-1], t, rows(x)) for x in z["x"]]
    w = np.array(OLD[:33]) / 2048
    def solve(sel):
        A = b = 0
        for (_, t, X), i in sel:
            m, r = t.target(i, len(X)); X = X[m]; A = A + X.T @ X; b = b + X.T @ (r[m] - bias)
        return np.linalg.solve(A + 1e-4 * np.trace(A) / 33 * np.eye(33), b)
    for it in range(6):
        L = [t.loc(X @ w) for _, t, X in data]; q = np.array([a[1] for a in L])
        keep = np.argsort(-q)[:int(len(q) * (.5 + .08 * it))]; w = solve([(data[k], L[k][0]) for k in keep])
    good = [k for k in range(len(data)) if q[k] > .3]; err = {}
    for f in range(4):
        ww = solve([(data[k], L[k][0]) for k in good if k % 4 != f])
        for k in good:
            if k % 4 == f:
                g, t, X = data[k]; m, r = t.target(L[k][0], len(X)); m = m & (abs(r) > .6)
                err.setdefault(g, []).append((((X[m] @ ww + bias) > 0) != (r[m] > 0)).mean())
    for g, e in err.items(): print("gain %-4s %3d snapshots, %.2f%% bit errors, %d error-free" % (g, len(e), 100 * np.mean(e), sum(v == 0 for v in e)))
    w = [round(float(v) * 2048, 5) for v in w] + [bias]
    print("sum |w| %.1f, max %.2f (shipped %.1f, %.2f)" % (sum(map(abs, w[:33])), max(map(abs, w)), sum(map(abs, OLD[:33])), max(map(abs, OLD))))
    (OUT / "fit.json").write_text(json.dumps(w))


def live(call, path, gains, a40, block=6.0, slot=0.15):
    new = json.loads(Path(path).read_text()); pk = packets(7); iq = OUT / "tx.iq"; order = "ABBAAB"
    make_iq(iq, pk, slot, len(order) * (block + .6) + 5, call, False)
    with Rig() as g:
        cfg = dict(A=(a40, g.wq), B=(0x31, wq(new)))
        ctr = lambda: struct.unpack("<7I", g.r.peek(g.base + OFF_FRAMES - 4, 28))
        for gain in gains:
            tot = {k: [0, 0, 0] for k in cfg}; g.send(iq, gain); t0 = time.monotonic()
            for k in order:
                g.c.chip("at1846_write_reg", 0x40, cfg[k][0]); g.r.poke(g.base + OFF_WQ, cfg[k][1], any_addr=True)
                time.sleep(.3); a = ctr(); time.sleep(block); b = ctr()
                assert g.c.chip("at1846_read_reg", 0x40) == cfg[k][0], "0x40 was overwritten"
                for i, j in enumerate((6, 1, 2)): tot[k][i] += b[j] - a[j]
            assert g.tx.poll() is None
            rssi = g.c.chip("at1846_read_reg", 0x1B) >> 8; sent = order.count("A") * block / slot
            for k, (n, fr, rep) in tot.items():
                print("  gain %-4s rssi %d  %s: %3d of %d bursts decoded (%.0f%%); %d frames, %d of them repaired" % (
                    gain, rssi, k, n, sent, 100 * n / sent, fr, rep), flush=True)
    iq.unlink()


def stream(c, buf, n, count):
    """`count` gapless samples, more than the buffer holds: circular DMA, read behind the write position."""
    c.w32(C.TIM1, 0); c.w32(C.DMA1_CH5, 0)
    for o, v in ((8, C.PC0), (12, buf), (4, n), (0, 0x25A1)): c.w32(C.DMA1_CH5 + o, v)
    for o, v in ((0x28, 0), (0x2C, 120_000_000 // C.RATE - 1), (0x30, 0), (0x14, 1), (0x10, 0), (0x0C, 0x100), (0, 1)): c.w32(C.TIM1 + o, v)
    out, head = [], 0
    where = lambda: (n - (c.u32(C.DMA1_CH5 + 4) & 0xFFFF)) % n
    while len(out) < count:
        head += (where() - head) % n
        k = min(120, head - len(out), n - len(out) % n)
        if k > 0:
            raw = c.r.peek(buf + 2 * (len(out) % n), 2 * k); head += (where() - head) % n
            if head - len(out) >= n - 60: raise IOError("USB too slow")
            out += struct.unpack("<%dH" % k, raw)
    c.w32(C.TIM1, 0); c.w32(C.DMA1_CH5, 0)
    return out


def vectors(call, gain, secs=45):
    path = ROOT / "patches/mods/ais/vectors.json"; want = [(v["msg"], v["repaired"]) for v in json.loads(path.read_text())]
    pk = [(bytes.fromhex(m), 0, lv) for lv in (0, 4, 8) for m in dict.fromkeys(m for m, _ in want)]; got = {}
    iq = OUT / "tx.iq"; make_iq(iq, pk, 0.08, secs + 3, call, True)
    with Rig() as g:
        g.r.poke(g.base + OFF_WQ, bytes(66), any_addr=True); g.c.w32(C.RCC_APB2ENR, g.apb2 | 1 << 11)
        g.send(iq, gain); g.c.chip("at1846_write_reg", 0x40, 0x31); t0 = time.monotonic(); blocks = []
        while time.monotonic() - t0 < secs - 1: blocks.append(stream(g.c, g.buf, g.n, 5400))
    iq.unlink()
    for x in blocks:
        rx = aisrx.Receiver()
        for i, v in enumerate(x):
            m = rx.sample(v)
            if m and i >= 8 * len(m) * 4 + 420:
                cut = x[i - 8 * len(m) * 4 - 420:i + 20]; one = aisrx.Receiver()
                if aisrx.decode(cut + [2048] * 100, one) == [m]:
                    got.setdefault((m.hex(), one.stats["plain"] == 0), []).append(cut)
    print("%d blocks; bursts per vector: %s" % (len(blocks), [len(got.get(w, ())) for w in want]))
    if any(w not in got for w in want): sys.exit("not all of them received: vectors.json not changed")
    path.write_text(json.dumps([dict(msg=m, repaired=rep, samples=base64.b64encode(zlib.compress(struct.pack(
        "<%dH" % len(got[m, rep][0]), *got[m, rep][0]), 9)).decode()) for m, rep in want], indent=1) + "\n")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--call"); ap.add_argument("mode", choices=("record", "fit", "live", "vectors")); ap.add_argument("args", nargs="*")
    ap.add_argument("--a40", type=lambda v: int(v, 16), default=0x31, help="A's 0x40, hex (30 for a mod that doesn't set it)")
    a = ap.parse_args(); OUT.mkdir(parents=True, exist_ok=True)
    if a.mode != "fit" and (a.call or "N0CALL").upper() == "N0CALL": ap.error("--call: your callsign")
    if a.mode == "record": record(a.call.upper(), a.args or ["47", "a40"])
    elif a.mode == "fit": fit()
    elif a.mode == "vectors": vectors(a.call.upper(), (a.args or ["a40"])[0])
    else: live(a.call.upper(), a.args[0], a.args[1:] or ["47"], a.a40)
