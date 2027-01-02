"""band220: receive 200-286 MHz (1.25 m) in VFO and channels, in every region. Transmit there stays refused."""
import struct

NAME = "band220"
VERSION = 1
RAM = 0
SOURCES = ["band220.c"]

LO, HI = 20_000_000, 28_600_000                 # receive limits, 10 Hz units: PLL lock range less margin
STOCK_LO, STOCK_HI = 22_000_000, 22_500_000
RX220 = 0x080A0E44                              # rx_region_220: 18 x lo, 18 x hi; the baseline owns row 1


def _gate(site, orig, why):
    return dict(site=site, orig=orig, asm="nop", why="region == 14 test: " + why)


def _rows(first, n, stock, new, what):
    w = struct.pack("<I", new) * n
    return dict(site=RX220 + 4 * first, orig=(struct.pack("<I", stock) * n).hex(),
                asm=".byte " + ",".join("%#x" % b for b in w), why="rx_region_220 " + what)


HOOKS = [
    _gate(0x080167AA, "24d1", "freq_clamp_to_region"),
    # not tx_freq_region_check (0x08016BCC): PTT on 200 MHz must stay refused, see OVERVIEW.md "Transmit"
    _gate(0x08016EAC, "33d1", "vfo_step, top of UHF / bottom of VHF wrap"),
    _gate(0x08016FEC, "6ad1", "vfo_step below 300 MHz"),
    _gate(0x0802019A, "01d1", "region_allows_220 (digit 2 as first digit)"),
    _gate(0x08022DAE, "3bd1", "VFO scan limits entered in the menu"),
    _gate(0x08026AFA, "7dd1", "settings_sanitize, VFO scan limits"),
    dict(site=0x08016FF0, orig="844233d8", asm="bl {band220_split}", why="vfo_step: VHF / 200 MHz split at 190, not 200.000"),
    dict(site=0x0805FB6A, orig="04db", asm=".byte 0x04, 0xe0", why="rf_squelch_cal_apply, blt -> b: the squelch level counts on 200 MHz too"),
    _rows(0, 1, STOCK_LO, LO, "low, region 0"),
    _rows(2, 16, STOCK_LO, LO, "low, regions 2-17"),
    _rows(18, 1, STOCK_HI, HI, "high, region 0"),
    _rows(20, 16, STOCK_HI, HI, "high, regions 2-17"),
]


def test(e, m, fw):
    bcd = lambda f: bytes.fromhex("%08d" % f)
    reg, rec, out = fw["region_info"] + 3, 0x20015000, 0x20015100
    e.w8(fw["factory_test_mode"], 0)
    wide = {"vhf": (13_100_000, 17_800_000), "uhf": (39_300_000, 57_200_000)}
    stock = {"vhf": (13_600_000, 17_400_000), "uhf": (40_000_000, 48_000_000)}

    # receive limits; transmit refused on 200 MHz (flag set), allowed elsewhere
    for region, v in ((0, stock), (1, wide)):
        e.w8(reg, region)
        cases = [(v["vhf"][0] - 500, v["vhf"][0]), (14_600_000, 14_600_000), (v["vhf"][1] + 500, v["vhf"][1]),
                 (LO, LO), (22_350_000, 22_350_000), (HI, HI), (HI + 500, HI), (44_600_000, 44_600_000)]
        for f, want in cases:
            e.write(rec, bcd(f) + bytes(60))
            got = e.call(fw["freq_clamp_to_region"], rec, 0)
            assert got == want, ("rx", region, f, got)
        for f in (LO, 22_200_000, 22_350_000, 22_500_000, HI, 14_600_000, 44_600_000):
            e.write(rec, bcd(f) + bytes(60))
            e.w8(out, 0xFF)
            e.call(fw["tx_freq_region_check"], rec, out, 0)
            on220 = LO <= f < 30_000_000
            assert (e.r32(fw["tx_freq_10hz"]), e.r8(out)) == ((v["vhf"][1], 1) if on220 else (f, 0)), ("tx", region, f)
        assert e.call(fw["region_allows_220"]) == 1

    # stepping with the knob through all three bands, both ways
    for n in ("dmr_rx_quiesce", "ui_alert_close", "chan_rec_save_current", "chan_change_ui_post", "sides_reload_freqs",
              "chan_apply", "scan_dwell_reset"):
        e.stub(fw[n], lambda e: None)
    rs = fw["radio_settings"]
    e.w32(fw["cur_chan_rec"], rec)
    e.w8(fw["scan_mode"], 0)
    e.w8(fw["OSRunning"], 0)
    for a in (rs + 0x2C, fw["vfo_zone_reload"], fw["vfo_zone_reload"] + 1):
        e.w8(a, 0)
    e.w8(rs + 8, next(i for i in range(10) if e.r32(fw["freq_step_table"] + 4 * i) == 500))    # 5 kHz step
    e.w8(reg, 0)

    def step(f, up, mhz=0):
        e.write(rec, bcd(f) + bytes(60))
        e.call(fw["vfo_step"], up, mhz)
        return int(e.read(rec, 4).hex())

    ups = [step(22_350_000, d) - 22_350_000 for d in (0, 1)]
    assert sorted(ups) == [-500, 500], ups
    up = ups.index(500)
    edges = [(13_600_000, 17_400_000), (LO, HI), (40_000_000, 48_000_000)]
    for i, (lo, hi) in enumerate(edges):
        assert step(hi, up) == edges[(i + 1) % 3][0], ("up", hi, step(hi, up))
        assert step(lo, 1 - up) == edges[i - 1][1], ("down", lo, step(lo, 1 - up))
        assert step(lo, 1 - up, 1) == edges[i - 1][1], ("down 1 MHz", lo)

    # squelch: same threshold rule as VHF (base - 2 x level, table correction)
    got = {}
    e.w8(fw["cal_data"] + 0x1F, 113)                                 # SQTHV
    e.stub(fw["ana_squelch_level_get"], lambda e: got["level"])
    e.stub(fw["at1846_set_squelch_regs"], lambda e: got.update(hi=e.arg(0), lo=e.arg(1)))
    e.w32(fw["rf_chan_rec"], rec)
    thr = {}
    for f in (17_400_000, 22_350_000):
        e.write(rec, bcd(f) + bytes(60))
        e.w32(fw["rx_freq_10hz"], f)
        for level in (1, 3, 5):
            got["level"] = level
            e.call(fw["rf_squelch_cal_apply"])
            thr[f, level] = got["hi"]
    assert all(thr[17_400_000, n] == thr[22_350_000, n] for n in (1, 3, 5)), thr
    assert thr[22_350_000, 3] == thr[22_350_000, 1] + 4, thr
    return "receive limits, PTT refused on 200 MHz, knob wraps 174 <-> 200..286 <-> 400 both ways, squelch level on 220"
