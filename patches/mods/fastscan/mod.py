"""fastscan: memory-channel scan skips quiet channels after a fast RSSI probe instead of a full
channel switch per channel. Active whenever a memory scan runs; the stock scan decides on every
channel the probe can't rule out."""
import struct

NAME = "fastscan"
VERSION = 1
RAM = 280                        # struct state (fastscan.c): settings, stats, floors, diagnostics
RAM_BOOT = 312                   # frequency cache, after scope's stack in the boot pool (zeroed every boot)
SOURCES = ["fastscan.c"]
# the three stock step sequences in scan_mem_step: ... scan_advance, scan_step_nop, scan_rec_load,
# sides_reload_freqs, chan_apply, chan_change_ui_post, scan_step_delay, scan_dwell_reset
HOOKS = [
    dict(site=0x0806493C, orig="fef7f1fe", asm="bl {fastscan_load}",
         why="scan_mem_step, nothing heard -> scan_rec_load: probe from the advanced index, skip quiet channels; no load if the scan stopped meanwhile"),
    dict(site=0x080648FE, orig="fef710ff", asm="bl {fastscan_load}",
         why="scan_mem_step, resume after a hit -> scan_rec_load: same"),
    dict(site=0x08064774, orig="fef7d5ff", asm="bl {fastscan_load}",
         why="scan_mem_step, dwell over with squelch open -> scan_rec_load: same"),
    dict(site=0x08064950, orig="fff791f8", asm="bl {fastscan_dwell}",
         why="scan_mem_step -> scan_dwell_reset: 1-tick dwell when the applied channel was measured quiet"),
    dict(site=0x08064912, orig="fff7b0f8", asm="bl {fastscan_dwell}", why="same, resume sequence"),
    dict(site=0x0806478C, orig="fff773f9", asm="bl {fastscan_dwell}", why="same, squelch-open sequence"),
    dict(site=0x080171BA, orig="fff791fd", asm="bl {fastscan_vfo}",
         why="vfo_step -> freq_10hz_to_bcd(next, cur_chan_rec): probe ahead, write the first hot frequency"),
    dict(site=0x08017252, orig="4cf010fc", asm="bl {fastscan_dwell}", why="vfo_step -> scan_dwell_reset"),
    dict(site=0x0803E7BA, orig="f1f712ff", asm="bl {fastscan_draw_name}",
         why="standby painter -> ui_draw_text_centered(.., cur_chan_rec + 0x23): walking display (name)"),
    dict(site=0x0803EBC4, orig="f1f70dfd", asm="bl {fastscan_draw_name}", why="same, the other name branch"),
    dict(site=0x0803E62A, orig="d8f759fb", asm="bl {fastscan_fmt_freq}",
         why="standby painter -> freq_10hz_to_bcd(rx_freq_a, buf): walking display (frequency, VFO)"),
    dict(site=0x0803E236, orig="d8f753fd", asm="bl {fastscan_fmt_freq}", why="same, frequency-mode painter"),
]

# struct state offsets (pinned by _Static_assert in fastscan.c)
O_ENABLED, O_MARGIN, O_BUDGET, O_COLD = 4, 5, 6, 8
O_STEPS, O_PROBES, O_SKIPPED, O_HOT, O_UNSURE, O_BUDGET_OUT, O_CYC = 16, 20, 24, 28, 32, 36, 40
O_LAST_DB, O_LAST_FLOOR, O_RING, O_FL_N = 44, 45, 48, 168
O_RACES = 248                    # stop_races (after ev[16], last_step, disp_t)
O_DISP_ON, O_DISP_F, O_DISP_NAME = 254, 256, 260
MAGIC = 0x38537346
STATS = ("steps", "probes", "skipped", "hot", "unsure", "budget_out", "probe_cyc")

STEP_GATES = ("scan_prio_hold", "scan_step_hold", "scan_sel_in_list", "scan_prio_sel", "ana_scan_activity",
              "scan_step_gate")                  # u8, zero = plain step
STEP_GATES16 = ("scan_step_timer16",)
STEP_GATES32 = ("scan_step_timer32",)


def bcd(f):
    s = "%08d" % f
    return bytes(int(s[i:i + 2], 16) for i in range(0, 8, 2))


def test(e, m, fw):
    global SCAN_MODE, SCAN_IDX, SCAN_DIR, SCAN_LIST, SCAN_DWELL
    SCAN_MODE, SCAN_IDX, SCAN_DIR, SCAN_LIST, SCAN_DWELL = (fw[n] for n in (
        "scan_mode", "scan_idx", "scan_dir", "scan_list", "scan_dwell_10ms"))
    S = m["ram"]
    e.write(S, bytes(m["ram_len"]))
    e.write(m["boot_ram"], bytes(m["boot_len"]))  # boot RAM: zeroed by the stock startup
    REC = 0x20010000
    e.write(REC, bytes(0x80))                     # cur_chan_rec: analog channel
    e.w32(fw["cur_chan_rec"], REC)
    for name, n in (("rf_tune_cal_vhf", 39), ("rf_tune_cal_220", 6), ("rf_tune_cal_uhf", 13)):
        e.write(fw[name], struct.pack("<%dH" % n, *range(500, 500 + 10 * n, 10)))
    e.write(fw["scan_del_bits_a"], bytes(32)); e.write(fw["scan_del_bits_b"], bytes(32))   # no channel deleted

    # scan list: 10 channels; NAND records at channel numbers 100.., two of them carry a signal
    # channel 110 is the selected channel: not in the list, stock visits it as slot 0x32 (zone list)
    freqs = [14152000, 14155000, 14158000, 44600625, 44601875, 44603125, 14161000, 43850000, 14164000, 14167000,
             14170000]
    hot_f = {44601875, 14164000}
    chans = [100 + i for i in range(10)]
    e.write(SCAN_LIST, struct.pack("<50H", *(chans + [0xFFFF] * 40)))
    e.w8(fw["scan_list_count"], 10)
    e.write(fw["zone_chans_a"], struct.pack("<250H", *([0xFFFF] * 5 + [110] + [0xFFFF] * 244)))
    e.w16(fw["scan_sel_pos"], 5)
    e.w8(fw["radio_settings"] + 0x2C, 0)
    log = dict(badsetup=0, apply=[], rec=[], dly=[], sem=0, prof=0, pwm=[], fe=[])
    chip = dict(word=0, regs={0x30: 0x3026, 0x5A: 0x0CDD, 0x33: 0x4493})

    def rd(e):
        r = e.arg(0)
        if r in (0x29, 0x2A):
            f_khz = chip["word"] / 16.0
            div = 6 if f_khz < 200000 else 4 if f_khz < 300000 else 2
            rb = int(round(f_khz * div / 6 * 4424.6))
            return rb >> 16 if r == 0x29 else rb & 0xFFFF
        if r == 0x1B:
            if chip["regs"].get(0x33) != 0x44DD or chip["regs"].get(0x49) != 0x3FFF or chip["regs"].get(0x5A) != 0x08DD:
                log["badsetup"] += 1
            return (55 if chip["word"] * 100 // 16 in hot_f else 30) << 8
        return chip["regs"].get(r, 0)

    def wr(e):
        r, v = e.arg(0), e.arg(1)
        chip["regs"][r] = v
        if r == 0x29: chip["word"] = (v << 16) | (chip["word"] & 0xFFFF)
        if r == 0x2A: chip["word"] = (chip["word"] & ~0xFFFF) | v

    reads = []

    names = []

    def rec_read(e):                              # spiflash_read_span(addr, dst, n) on the active bank
        a = e.arg(0) - 0x800000
        ch = (a // 0x40000) * 128 + (a % 0x40000) // 0x40
        if a % 0x40 == 0x23 and e.arg(2) == 16:   # channel name (display)
            names.append(ch)
            e.write(e.arg(1), (b"CH%d" % ch).ljust(16, b"\0"))
            return
        reads.append(a // 0x40)
        assert a % 0x40 == 0 and e.arg(2) == 4, (hex(e.arg(0)), e.arg(2))
        e.write(e.arg(1), bcd(freqs[ch - 100]))

    def apply(e):                                 # stock channel switch: profile reload undoes the probe setup
        log["apply"].append(e.r8(SCAN_IDX))
        chip["regs"][0x33] = 0x4493; chip["regs"][0x49] = 0x0E19

    kp = dict(calls=0, stop_at=0)                 # keypad_scan: stop_at = n stops the scan on the n-th poll

    def keys(e):
        kp["calls"] += 1
        if kp["calls"] == kp["stop_at"]:
            e.w8(SCAN_MODE, 0); e.w8(SCAN_IDX, 36)   # Scan key -> scan_stop: idx = zone position

    def sem(d):
        def f(e):
            log["sem"] += d
        return f

    for n, fn in (("at1846_read_reg", rd), ("at1846_write_reg", wr), ("spiflash_read_span", rec_read),
                  ("nand_blk_is_active", lambda e: 1),
                  ("scan_rec_load", lambda e: log["rec"].append(e.r8(SCAN_IDX))),
                  ("sides_reload_freqs", lambda e: None), ("chan_apply", apply),
                  ("chan_change_ui_post", lambda e: None), ("ui_alert_close", lambda e: None),
                  ("keypad_scan", keys),
                  ("scan_step_delay", lambda e: None), ("OSTimeDly", lambda e: log["dly"].append(e.arg(0))),
                  ("OSSemPend", sem(1)), ("OSSemPost", sem(-1)),
                  ("at1846_profile_analog", lambda e: log.__setitem__("prof", log["prof"] + 1)),
                  ("at1846_vhf_frontend_set", lambda e: log["fe"].append(("V", e.arg(0)))),
                  ("at1846_uhf_frontend_set", lambda e: log["fe"].append(("U", e.arg(0)))),
                  ("frontend_tune_pwm_write", lambda e: log["pwm"].append(e.arg(0)))):
        e.stub(fw[n], fn)

    def step():
        """one pass through the real stock scan_mem_step on its 'nothing heard' path"""
        e.w8(SCAN_MODE, 2); e.w8(SCAN_DIR, 1); e.w8(fw["ana_sq_open"], 0); e.w8(fw["rf_tx_active"], 0)
        for a in STEP_GATES: e.w8(fw[a], 0)
        for a in STEP_GATES16: e.write(fw[a], bytes(2))
        for a in STEP_GATES32: e.w32(fw[a], 0)
        e.write(SCAN_DWELL, bytes(2))
        log["apply"].clear(); log["rec"].clear()
        e.call(fw["scan_mem_step"])
        return log["apply"][:]

    rd16 = lambda a: struct.unpack("<H", e.read(a, 2))[0]
    stat = lambda o: e.r32(S + o)

    # 1. first steps: floor unknown in each band -> stock decides; the readings build the floors
    e.w8(SCAN_IDX, 0)
    for _ in range(12):
        step()
    assert e.r32(S) == MAGIC and e.r8(S + O_ENABLED) == 1 and e.r8(S + O_MARGIN) == 6
    assert stat(O_STEPS) == 12 and stat(O_PROBES) >= 12, (stat(O_STEPS), stat(O_PROBES))
    assert log["sem"] == 0, "bus semaphore unbalanced"
    assert chip["regs"][0x5A] == 0x0CDD, "RSSI averaging not restored after probing"

    # 2. with floors known: every step stops on a hot channel; quiet ones are never applied, the
    # selected-channel slot 0x32 included (probed through the zone list like the rest)
    applied = []
    for _ in range(9):
        applied += step()
    applied_f = [freqs[i] for i in applied if i != 0x32]
    assert set(applied_f) == hot_f and 0x32 not in applied, ("applied", applied)
    assert stat(O_SKIPPED) > 0 and stat(O_HOT) >= 8, (stat(O_SKIPPED), stat(O_HOT))
    assert rd16(SCAN_DWELL) == 4, "hot channel must keep the stock 40 ms dwell, got %d" % rd16(SCAN_DWELL)
    assert ("U", 1) in log["fe"] and ("V", 1) in log["fe"], "front end not switched with the band"
    assert log["badsetup"] == 0, "RSSI read without the probe setup (AGC, squelch max, averaging 2)"
    assert log["sem"] == 0 and chip["regs"][0x5A] == 0x0CDD

    # 2b. a signal on the selected channel: stock gets the 0x32 slot
    hot_f.add(14170000)
    got = []
    for _ in range(4):
        got += step()
    assert 0x32 in got, got
    hot_f.discard(14170000)

    # 3. nothing on the air, small budget: the step ends on a quiet channel after the budget,
    # applies it (display, keys) and cuts the dwell to one tick
    hot_f.clear()
    DWT = 0xE0001004
    e.w16(S + O_BUDGET, 30)                       # ms
    ticks = [0]

    def dly(e):                                   # each OS sleep advances the cycle counter by 15 ms
        ticks[0] += 1
        e.w32(DWT, (e.r32(DWT) + 15 * 120000) & 0xFFFFFFFF)
    e.stub(fw["OSTimeDly"], dly)
    e.w32(DWT, 1)
    b0 = stat(O_BUDGET_OUT)
    got = step()
    assert len(got) == 1 and stat(O_BUDGET_OUT) == b0 + 1, (got, stat(O_BUDGET_OUT))
    assert rd16(SCAN_DWELL) == 1, "quiet apply: dwell %d, want 1" % rd16(SCAN_DWELL)
    assert ticks[0] >= 2, "budget ended before two probes"
    # display: rate-limited redraw posts carry the probed channel in disp_*; the radio's own record and
    # rx_freq_a are never touched (stock may save cur_chan_rec to NAND meanwhile)
    shown = []

    def post(e):
        if e.r8(S + O_DISP_ON):
            shown.append((e.r8(S + O_DISP_ON), e.r32(S + O_DISP_F), e.read(S + O_DISP_NAME, 16).rstrip(b"\0")))
    e.stub(fw["chan_change_ui_post"], post)
    e.w8(fw["backlight_lit"], 0)                 # backlight off: no display updates at all
    names.clear(); e.write(REC + 0x23, bytes(16)); e.w16(S + O_BUDGET, 400)
    step()
    assert not names and not shown, (names, shown)
    e.w8(fw["backlight_lit"], 1)
    e.w32(fw["rx_freq_a"], 0x1234)
    step()
    assert names and shown and all(on == 3 and n == b"CH%d" % (100 + freqs.index(f)) for on, f, n in shown), shown
    assert len(names) < stat(O_PROBES), "a name read per probe: must be rate-limited"
    assert e.read(REC + 0x23, 16) == bytes(16) and e.r32(fw["rx_freq_a"]) == 0x1234, "radio state touched"
    assert e.r8(S + O_DISP_ON) == 0, "display substitution must end with the probe run"
    # frequency display mode: no name read
    e.w8(fw["radio_settings"] + 1, 1); names.clear(); shown.clear()
    step()
    assert not names and shown and all(on == 1 and f in freqs for on, f, n in shown), (names, shown)
    e.stub(fw["chan_change_ui_post"], lambda e: None)
    e.w8(fw["radio_settings"] + 1, 0)
    e.w16(S + O_BUDGET, 30)

    # 4. disabled: stock step untouched (one channel applied, no probing)
    e.w8(S + O_ENABLED, 0)
    p0 = stat(O_PROBES)
    got = step()
    assert len(got) == 1 and stat(O_PROBES) == p0 and rd16(SCAN_DWELL) == 4
    e.w8(S + O_ENABLED, 1)

    # 5. a priority / selected-channel slot or an out-of-range frequency is left to stock
    e.w32(DWT, 0)
    freqs[2] = 12000000                           # 120 MHz: outside the lock range
    e.w32(fw["OSTime"], e.r32(fw["OSTime"]) + 401) # edited after a scan stop: > 2 s gap flushes the cache
    e.w8(SCAN_IDX, 1)
    u0 = stat(O_UNSURE)
    got = step()
    assert got == [2] and stat(O_UNSURE) == u0 + 1, (got, stat(O_UNSURE))
    assert log["sem"] == 0
    # 6. the frequency cache: steady scanning reads each list entry from NAND once (modemu: re-stubbing
    # a function adds a second hook, so the counting lives in the original stub)
    freqs[2] = 14158000
    e.stub(fw["OSTimeDly"], lambda e: None); e.w32(DWT, 0)    # counter stopped: no budget, whole laps
    e.w32(fw["OSTime"], e.r32(fw["OSTime"]) + 401)
    p0 = stat(O_PROBES)
    reads.clear()
    for _ in range(3):
        step()
    assert stat(O_PROBES) - p0 > 25 and len(reads) == len(set(reads)) <= 11, (stat(O_PROBES) - p0, reads)
    # 7. the scan stopped while probing (scan_stop in p10 during a probe's sleep): it puts the zone
    # position back into scan_idx and loads the zone channel; the hook must not load scan_list[position]
    hot_f.add(14167000)                          # something to stop on, in case the stop didn't land
    fired = [0]
    def stop_mid_probe(e):
        if not fired[0]:
            fired[0] = 1
            e.w8(SCAN_MODE, 0); e.w8(SCAN_IDX, 36)
    e.stub(fw["OSTimeDly"], stop_mid_probe)
    e.w8(SCAN_MODE, 2); e.w8(SCAN_DIR, 1); e.w8(fw["ana_sq_open"], 0)
    for a in STEP_GATES: e.w8(fw[a], 0)
    for a in STEP_GATES16: e.write(fw[a], bytes(2))
    for a in STEP_GATES32: e.w32(fw[a], 0)
    e.write(SCAN_DWELL, bytes(2)); e.w8(SCAN_IDX, 3)
    log["rec"].clear(); log["apply"].clear()
    races = e.r32(S + O_RACES)
    e.call(fw["scan_mem_step"])
    assert fired[0] and log["rec"] == [] and e.r8(SCAN_IDX) == 36, (fired, log["rec"], e.r8(SCAN_IDX))
    assert e.r32(S + O_RACES) == races + 1 and log["apply"] == [36], "chan_apply must still re-apply"
    # the keypad is polled between probes (p14 can't reach its own poll meanwhile): a Scan press there
    # stops the scan the same way
    e.stub(fw["OSTimeDly"], lambda e: None)
    kp["calls"], kp["stop_at"] = 0, 2
    e.w8(SCAN_MODE, 2); e.write(SCAN_DWELL, bytes(2)); e.w8(SCAN_IDX, 3)
    log["rec"].clear(); log["apply"].clear()
    e.call(fw["scan_mem_step"])
    assert kp["calls"] == 2 and log["rec"] == [] and e.r8(SCAN_IDX) == 36 and e.r32(S + O_RACES) == races + 2, (
        kp, log["rec"], e.r8(SCAN_IDX))
    kp["stop_at"] = 0
    assert log["sem"] == 0

    # VFO scan: the real vfo_step(up, 0); 5 kHz steps; 14.664 MHz carries a signal
    e.stub(fw["OSTimeDly"], dly)                                # the cycle counter moves again
    e.stub(fw["dmr_rx_quiesce"], lambda e: None)
    e.stub(fw["chan_rec_load"], lambda e: None)                 # (zone-channel side: stock reloads it)
    rs = fw["radio_settings"]
    e.w8(rs + 8, 1); e.w8(rs + 0x21, 0); e.write(fw["vfo_zone_reload"], bytes(2))
    e.w16(S + O_BUDGET, 5000)                                   # (emulated sleeps jump the clock 15 ms)
    hot_f.clear(); hot_f.add(14164000)

    def vstep(f0, rng=None):
        e.w8(SCAN_MODE, 1); e.w8(SCAN_DIR, 1); e.w8(fw["rf_tx_active"], 0)
        e.write(REC, bcd(f0)); e.write(REC + 8, b"\0")
        e.w8(fw["vfo_scan_range_on"], 1 if rng else 0)
        if rng:
            e.w32(fw["vfo_scan_lo"], rng[0]); e.w32(fw["vfo_scan_hi"], rng[1])
        log["apply"].clear(); e.write(SCAN_DWELL, bytes(2))
        sk = stat(O_SKIPPED)
        e.call(fw["vfo_step"], 1, 0)
        return int(e.read(REC, 4).hex()), stat(O_SKIPPED) - sk, e.r16(SCAN_DWELL), len(log["apply"])

    f, sk, dw, ap = vstep(14199000, (14160000, 14200000))     # up past hi: wraps to lo, then 5 kHz steps
    assert f == 14164000 and ap == 1 and dw == 4, (f, sk, dw, ap)
    assert sk == 3 + 8 - 1, sk                                  # 14699.5, 14700, 14660 .. 14663.5 skipped
    f, sk, dw, ap = vstep(14150000)                             # band-wide
    assert f == 14164000 and dw == 4, (f, dw)
    f, sk, dw, ap = vstep(17398000)                             # band-wide up to the VHF edge: stock jumps
    assert f == 17400000 and dw == 1 and ap == 1, (f, dw, ap)
    e.w16(S + O_BUDGET, 30)                                     # budget: quiet frequency, 1-tick dwell
    f, sk, dw, ap = vstep(14100000, (14100000, 14150000))
    assert 14100500 <= f <= 14150000 and dw == 1 and ap == 1, (f, dw)
    e.w8(fw["vfo_zone_reload"], 1)                                         # side shows a zone channel: stock only
    f, sk, dw, ap = vstep(14150000)
    assert f == 14150500 and sk == 0, (f, sk)
    e.w8(fw["vfo_zone_reload"], 0)
    e.w8(S + O_ENABLED, 0)                                      # disabled: stock's single step
    f, sk, dw, ap = vstep(14150000)
    assert f == 14150500 and sk == 0 and dw == 4, (f, sk, dw)
    e.w8(S + O_ENABLED, 1)
    # a key stop between VFO probes: scan_stop saved the VFO at the current frequency; it stays there
    saved = []
    e.stub(fw["chan_rec_save_current"], lambda e: saved.append(int(e.read(REC, 4).hex())))   # stock vfo_step
    kp["calls"], kp["stop_at"] = 0, 3                       # saves when not scanning, like after a knob step
    e.w16(S + O_BUDGET, 5000)
    f, sk, dw, ap = vstep(14150000)
    assert f == 14150000 and kp["calls"] == 3 and saved == [14150000], (f, kp, saved)
    kp["stop_at"] = 0
    assert log["sem"] == 0
    # the painter hooks: substitute only while disp_on and scanning
    sy = m["syms"]
    got = []
    e.stub(fw["freq_10hz_to_bcd"], lambda e: got.append(e.arg(0)))
    import unicorn.arm_const as A
    import modemu
    e.stub(fw["ui_draw_text_centered"], lambda e: got.append(e.read(e.r32(e.u.reg_read(A.UC_ARM_REG_SP) + 8), 4)))
    e.w8(S + O_DISP_ON, 3); e.w32(S + O_DISP_F, 14100000); e.write(S + O_DISP_NAME, b"PROBE\0")
    e.write(0x20011000, b"REAL\0"); e.w8(SCAN_MODE, 2)
    e.call(sy["fastscan_fmt_freq"], 14112500, 0x20011100)
    e.write(modemu.SP, struct.pack("<3I", 0, 0x10, 0x20011000))   # stack args 5..7
    e.call(sy["fastscan_draw_name"], 2, 0, 0x9B, 0x10)
    e.w8(SCAN_MODE, 0)
    e.call(sy["fastscan_fmt_freq"], 14112500, 0x20011100)
    e.write(modemu.SP, struct.pack("<3I", 0, 0x10, 0x20011000))
    e.call(sy["fastscan_draw_name"], 2, 0, 0x9B, 0x10)
    assert got == [14100000, b"PROB", 14112500, b"REAL"], got
    e.w8(S + O_DISP_ON, 0)
    return "key polls between probes stop the scan (memory: no record load; VFO: frequency kept), walking display via painter hooks (radio state untouched, off with the backlight), VFO scan (range wrap, band-wide, region edge handed back, budget, zone-channel side and disabled = stock), stop while probing (no record load, index left alone), frequency cache (one NAND read per entry, flushed after a 2 s gap), real scan_mem_step: floors learnt, only hot channels applied, band front ends, probe setup + 0x5A restore, budget -> quiet apply with 1-tick dwell, disabled = stock, out-of-range -> stock"
