"""novoiceid: DMR voice goes out without the baseband's hidden per-chip ID (SCT3258 `voice_id_insert_bit`).
Patches the boot loader the MCU sends the chip at every reset; the chip's own flash is not touched."""
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools"))
import sct_fwunpack as sct  # noqa: E402
from zsp400asm import assemble  # noqa: E402

NAME = "novoiceid"
VERSION = 1
RAM = 0
SOURCES = ["novoiceid.c"]

LOADER = sct.LOADER_VA + 0x08004000             # UV address of the 1024 loader words, sent as they are
ORG, JUMP = 0xF800, 0xFA98                      # JUMP: `call r7`, starts the loaded program
PLACES = {"07BA": 0x26BA, "05NJ": 0x2718, "06PN": 0x26AE, "07B5": 0x2676}
SIG, RET = [0xB916, 0x6F7C, 0x2708, 0x6B8C], 0xBF01
# The stock bytes of the monitor's first words, which the stub replaces
MONITOR = "02bf72bc12bfe2bd711412bfd4240b3403bff2a300bf11bff2a306bf17bff2a304bf15bff2a30abf1bbff2a308bf19bff2a30ebf1fbff2a30cbf1dbff2a3d6240b34febce3bcf2a31ebcf2a3debc63bcf2a3cebcb3bcf2a3aebc93bc"


def stored(words):
    return b"".join((w ^ sct.LOADER_XOR).to_bytes(2, "little") for w in words)


def _byte(b):
    return ".byte " + ",".join("%#x" % x for x in b)


CODE, SYM = assemble((pathlib.Path(__file__).parent / "loader.s").read_text())
CODE = [w for _, w, _ in CODE]
assert SYM["install"] == 0xF81C and len(MONITOR) == 4 * len(CODE)
HOOKS = [
    dict(site=LOADER + 2 * (SYM["install"] - ORG), orig=MONITOR, asm=_byte(stored(CODE)),
         why="SCT3258 loader: our stub over its debug monitor (f81c), which nothing calls"),
    dict(site=LOADER + 2 * (JUMP - ORG), orig=stored([0xA770]).hex(),
         asm=_byte(stored([SYM["install"] - JUMP & 0xFFF])), why="SCT3258 loader: `call r7` (fa98) -> br to the stub"),
]


def _sent(e, fw, mode, out=bytearray()):
    """The words the real sct_boot_load sends the chip in this boot mode."""
    if fw["sct_boot_write_buf"] & ~1 not in e.stubs:
        e.stub(fw["sct_boot_write_buf"], lambda e: out.extend(e.read(e.arg(0), e.arg(1))))
        e.stub(fw["sct_boot_write_byte"], lambda e: out.append(e.arg(0) & 255))
    out.clear()
    e.w8(fw["g_sct_boot_mode"], mode)
    e.call(fw["sct_boot_load"])
    assert len(out) == 2048, "mode %d sends %d bytes" % (mode, len(out))
    return [out[i] | out[i + 1] << 8 for i in range(0, 2048, 2)]


def _words(sent):
    return sent[:sct.LOADER_PLAIN] + [w ^ sct.LOADER_XOR for w in sent[sct.LOADER_PLAIN:]]


def _stub_run(loader, imem):
    """Run from the loader's jump until the program starts -> code memory."""
    from zsp400emu import Zsp
    z = Zsp(imem[:ORG] + loader + imem[ORG + 1024:], [0] * 65536)
    z.r, z.c[15] = [0x1100 + k for k in range(16)], 0x0200
    z.r[7] = 0x0800
    before, pc, n = list(z.r), JUMP, 0
    while pc != 0x0800:
        pc, n = z.execute(z.i[pc], pc), n + 1
        assert n < 500
    assert z.c[15] & 0x30 == 0 and all(z.r[k] == before[k] for k in range(16) if k not in (4, 5, 6, 13))
    assert not any(z.d), "data memory changed"
    return z.i


def test(e, m, fw):
    import hcfg
    stock = sct.loader_words(hcfg.fw_path("uv"))
    ours = {JUMP} | set(range(SYM["install"], SYM["install"] + len(CODE)))
    new = _words(_sent(e, fw, 0))
    assert {ORG + i for i in range(1024) if new[i] != stock[i]} <= ours
    for mode in (1, 2, 3):                      # updater, host records, dPMR: the stock variations stay in place
        w = _words(_sent(e, fw, mode))
        assert all(w[a - ORG] == new[a - ORG] for a in ours), "mode %d" % mode

    base = [0] * 65536
    for a in [None, *PLACES.values()]:
        im = list(base)
        if a: im[a:a + 4] = SIG
        got = _stub_run(new, im)
        diff = {k for k in range(ORG) if got[k] != im[k]}
        assert diff == ({a} if a else set()) and (not a or got[a] == RET), a
    for k in range(4):                          # almost the signature: hands off
        im = list(base)
        im[0x26BA:0x26BE] = [w ^ (i == k) for i, w in enumerate(SIG)]
        assert _stub_run(new, im)[:ORG] == im[:ORG]

    note = "no baseband image, so without the full chip boot"
    if hcfg.sct_fw_path().exists():
        import sct_run
        a, b = sct_run.Emulated(stock).z, sct_run.Emulated(new).z
        diff = [k for k in range(65536) if a.i[k] != b.i[k] and k not in ours]
        assert diff == [0x26BA] and b.i[0x26BA] == RET and a.d[:0x7A00] == b.d[:0x7A00], diff
        import random

        def frames(z, n=1600, chip_id=0x00ABCDEF):
            """voice_id_insert_frame on n random frames -> {frame: changed bits}"""
            z.d[0x2A3E], z.d[0x2A3F] = chip_id & 0xFFFF, chip_id >> 16
            z.call(0x2668)                      # voice_id_insert_init
            rnd, out = random.Random(1), {}
            for k in range(n):
                f = [rnd.randrange(256) for _ in range(9)]
                z.d[0:9] = f
                z.steps = 0
                z.call(0x202E)
                if z.d[0:9] != f: out[k] = [x ^ y for x, y in zip(f, z.d[0:9])]
            return out
        s, o = frames(a), frames(b)
        assert len(s) > 30 and len({k % 16 for k in s}) == 1 and all(v == [0] * 6 + [1, 0, 0] for v in s.values()), s
        assert o == {}, o
        note = "07BA boots with one word changed; stock marks %d of 1600 frames, ours none" % len(s)
    return "stub finds the routine in %s, leaves others alone; %s" % (" ".join(PLACES), note)
