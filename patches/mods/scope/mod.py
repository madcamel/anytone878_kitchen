"""scope: signal finder. Sweeps a range in 12.5 kHz steps, lists the signals it hears, shows spectrum, peaks and
waterfall. PF key function 55 "Predicting" opens it. Keys: scope.c; how and why: OVERVIEW.md."""
import os
import struct
import sys

from unicorn import UC_HOOK_MEM_WRITE
from unicorn.arm_const import UC_ARM_REG_SP

NAME = "scope"
VERSION = 5
RAM = 2608                        # struct state (24 waterfall rows, 40 signals)
RAM_BOOT = 1088                   # struct boot: peak trace, scan task stack (see hwtest.py)
SOURCES = ["scope.c"]
HOOKS = [
    dict(site=0x080124E2, orig="fef712fd", asm="bl {scope_key}", next="scope_next_key", stock="ui_key_handler",
         why="task_p10_keys_ui -> ui_key_handler: scope owns the keys while open; installs key_fn_table[55]"),
    dict(site=0x080124CE, orig="18f0d9fa", asm="bl {scope_ptt}", next="scope_next_ptt", stock="ptt_press",
         why="task_p10_keys_ui -> ptt_press: PTT does nothing while the scope is open"),
    dict(site=0x080427E4, orig="fff7b8fb", asm="bl {scope_render}", next="scope_next_render", stock="ui_render",
         why="task_p12_display -> ui_render: draw the scope screen (0x22) under lcd_bus_sem"),
    dict(site=0x0807BDDA, orig="00db", asm=".short 0xd100",
         why="battery_monitor_step: skipped when screen_id >= 0x21 -> only at 0x21 (blt -> bne): volume knob and battery "
             "check go on in the scope"),
    # Listening: FM or DMR
    dict(site=0x080855BE, orig="90f84900", asm="b.w {scope_digi_monitor}",
         why="digi_monitor_get: both slots, calls to anyone, while the scope listens"),
    dict(site=0x08066FC4, orig="90f84900", asm="b.w {scope_digi_monitor}", why="slot_follow_option_get: the same"),
    dict(site=0x08068BCE, orig="00780b28", asm="bl {scope_call_screen}",
         why="dmr_call_screen_show: not over the scope"),
    dict(site=0x0808943A, orig="fff7caff", asm="bl {scope_tx_switch}",
         why="sct_link_request -> sct_tx_switch_digital: not for a transmission that is refused next"),
    dict(site=0x08089440, orig="fff76aff", asm="bl {scope_tx_allowed}",
         why="sct_link_request -> dmr_call_type_allowed: no automatic transmission while the scope listens"),
    # Nothing the scope borrows may reach the flash
    dict(site=0x08027138, orig="53f086fe", asm="bl {scope_settings_write}",
         why="settings_save_nand -> nand_write: dual watch and power save as the user set them"),
    dict(site=0x08023884, orig="e6f7e6fa", asm="bl {scope_chan_save}",
         why="chan_rec_save_current: skipped while cur_chan_rec is the listening record"),
    # Key function 55 "Predicting" (the scope's entry) is hidden by stock in every key picker and
    # scrubbed from the settings at load; these four byte patches make it selectable and keep it.
    dict(site=0x08050882, orig="3728", asm="cmp r0, #0xff",
         why="keyfn_menu_to_id: `if (v > 0x36) v++` skips ID 55 -> never"),
    dict(site=0x0804C0A4, orig="3728", asm="cmp r0, #0xff",
         why="keyfn_id_to_menu: inverse of the skip -> never"),
    dict(site=0x0804C0B0, orig="521e", asm="subs r2, r2, #0",
         why="keyfn_id_to_menu: list_count - 1 for the hidden entry -> keep the entry"),
    dict(site=0x080267E0, orig="fff7d8fe", asm="nop\nnop",
         why="settings_sanitize -> keyfn_predicting_fixup: clears a long key when the short is 55, resets long 55 to Off"),
]

# struct state offsets (pinned by _Static_assert in scope.c; hwtest.py and scopeview.py read them too)
O_STATE, O_DIRTY, O_STANDBY, O_ACQ, O_RANGE, O_LEVEL, O_LIST = 4, 5, 6, 7, 8, 9, 10
O_FL0 = 70
O_GEN, O_VS, O_VN, O_CURSOR, O_POS, O_PASSES, O_SEC = 16, 24, 26, 28, 60, 64, 66
TEXT_STACK = 48 + 64 + 20 + 8    # bytes lcd_text_centered needs: its frame and those of the glyph functions below it
O_CUR, O_HEAD, O_HITS, O_WF = 88, 78, 248, 568
B_HOLD, B_STK, STACK = 0, 320, 768  # struct boot: hold[], hold_t[], the stack
NHITS, WF_ROWS = 40, 24
ST_IDLE, ST_RUN, ST_STOP, ST_HALT, ST_HALTED, ST_LISTEN = range(6)
SCOPE_ID = 0x22
RANGES = [("VHF", 13100000, 3760), ("2M", 14400000, 320), ("PS-V", 15000000, 960), ("WX", 16200000, 80),
          ("220", 20000000, 6880), ("1.25M", 22200000, 240), ("UHF", 39300000, 14320), ("70CM", 42000000, 2400),
          ("PS-U", 45000000, 1600)]
BLO = lambda f: 13100000 if f < 20000000 else 20000000 if f < 30000000 else 39300000
KNOB_CW, KNOB_CCW, UP, DOWN, MENU, EXIT, P1, P2, STAR, HASH, ZERO = 0x11, 0x12, 0x0F, 0x10, 0x0D, 0x0E, 0x13, 0x14, 0x0B, 0x0C, 1


def hits(b):
    """the signal list from its bytes: [dict(f, cnt, peak, lock, last, on, now)] (f in 10 Hz units)"""
    out = []
    for i in range(NHITS):
        w, last, on, fl = struct.unpack_from("<IHBB", b, 8 * i)
        if w & 0x3FFFF:
            out.append(dict(f=(w & 0x3FFFF) * 250, cnt=w >> 18 & 127, peak=w >> 25 & 63, lock=w >> 31, last=last,
                            on=on & 1, now=on >> 1, fl=fl, i=i))
    return sorted(out, key=lambda h: h["f"])


def response(d):
    """RSSI lost d (10 Hz units) off a carrier with both 25 kHz filter bits set (measured with a HackRF)"""
    pts = [(0, 0), (400, 0), (600, 2), (800, 9), (1000, 15), (1200, 21), (1400, 40), (99999999, 99)]
    d = abs(d)
    for (a, x), (b, y) in zip(pts, pts[1:]):
        if d <= b:
            return x + (y - x) * (d - a) / (b - a)


CAL_VHF = [400 + 90 * i for i in range(39)]          # fake tracking-filter calibration tables
CAL_220 = [3000 + 50 * i for i in range(6)]
CAL_UHF = [600 + 280 * i for i in range(13)]


def track_pwm(f):
    """stock rf_frontend_tune_from_tables maths with edge clamps (reference for the mod's C)"""
    ip = lambda t, i, fr: (t[i] + ((((t[i + 1] - t[i]) & 0xFFFF) * fr) & 0xFFFF) // 10) & 0xFFFF
    if f < 31000000:
        if f <= 17400000:
            g = max(f, 13600000) - 13600000; i = g // 100000
            return ip(CAL_VHF, i, g // 10000 % 10) if i < 38 else CAL_VHF[38]
        g = max(f, 22000000) - 22000000; i = g // 100000
        return ip(CAL_220, i, g // 10000 % 10) if i < 5 else CAL_220[5]
    g = max(f, 40000000) - 40000000; i = g // 1000000
    return ip(CAL_UHF, i, g // 100000 % 10) if i < 12 else CAL_UHF[12]


def bcd(f):
    s = "%08d" % f
    return bytes(int(s[i:i + 2], 16) for i in range(0, 8, 2))


def test(e, m, fw):
    S, sy = m["ram"], m["syms"]
    RS, CHA, CHB = fw["radio_settings"], fw["chan_rec_a"], fw["chan_rec_b"]
    e.write(S, bytes(m["ram_len"]))
    for name, t in (("rf_tune_cal_vhf", CAL_VHF), ("rf_tune_cal_220", CAL_220), ("rf_tune_cal_uhf", CAL_UHF)):
        e.write(fw[name], struct.pack("<%dH" % len(t), *t))
    e.write(fw["key_fn_table"], bytes(4 * 112))
    e.write(fw["OSTCBPrioTbl"], bytes(4 * 64))
    e.w32(fw["cur_chan_rec"], CHA)
    rec = bytearray(range(128)); rec[:4] = bcd(14552000); rec[8] = 0x11; rec[9] = 0x0F; rec[0x19] = rec[0x1A] = 0x35
    e.write(CHA, rec)                                    # main side: a digital 25 kHz channel with tones
    e.w8(fw["screen_id"], 0); e.w8(fw["rf_tx_active"], 0); e.w8(fw["key_long_press"], 0)
    e.w8(RS + 0x2C, 0); e.w8(RS + 0x15, 1); e.w8(RS + 0x2D, 1); e.w8(RS + 0x0B, 1)
    clock = [200 * 1000.0]                               # OSTime, 5 ms ticks
    e.w32(fw["OSTime"], int(clock[0]))

    log = {k: [] for k in ("ukh", "render", "ptt", "wake", "post", "text", "reload", "apply", "cmd", "task", "dly", "vhf",
                           "uhf", "sem", "pwm", "vm", "prof", "word", "sel")}
    chip = dict(word=0, wrong=0, regs={0x30: 0x7026, 0x5A: 0x0CDD, 0x33: 0x4495})
    deep = []                                            # stack pointer at every text drawn
    texts = set()                                        # every (font height, text) drawn, checked for width at the end
    tv = []                                              # [first, last, dB]: a block of raised noise
    air = {}                                             # carriers: frequency (10 Hz units) -> dB over the floor
    floor = lambda f: 30 + (f - BLO(f)) // 1000000       # tilted 1 dB per 10 MHz
    noise = [0, 2, -1, 1, 3, -2, 0, -1, 1, -3, 2, 0]
    nn = [0]

    def rssi():
        f = chip["word"] * 100 / 16
        nn[0] += 1
        v = max([noise[nn[0] // 3 % 12]] + [a - response(f - c) for c, a in air.items()])
        if tv and tv[0] <= f <= tv[1]: v = max(v, tv[2] + 2 * noise[nn[0] // 3 * 5 % 12])
        return int(round(floor(int(f)) + v))

    def rd(e):
        r = e.arg(0)
        if r in (0x29, 0x2A):
            f_khz = chip["word"] / 16.0
            div = 6 if f_khz < 200000 else 4 if f_khz < 300000 else 2
            rb = int(round(f_khz * div / 6 * 4424.6)) + (5_000_000 if chip["wrong"] else 0)
            return rb >> 16 if r == 0x29 else rb & 0xFFFF
        return rssi() << 8 if r == 0x1B else chip["regs"].get(r, 0)

    key_after, wrote = [-1], []                          # a packet keys the transmitter at the n-th lock from now

    def pend(e):
        log["sem"].append(1)
        if key_after[0] >= 0:
            key_after[0] -= 1
            if key_after[0] < 0: e.w8(fw["rf_tx_active"], 1); e.w8(fw["aprs_tx_on"], 1); wrote.clear()

    def wr(e):
        r, v = e.arg(0), e.arg(1)
        wrote.append(r)
        chip["regs"][r] = v
        if r == 0x29: chip["word"] = (v << 16) | (chip["word"] & 0xFFFF)
        if r == 0x2A:
            chip["word"] = (chip["word"] & ~0xFFFF) | v
            log["word"].append(chip["word"])
            clock[0] += 0.45                             # a step takes 2.25 ms
            e.w32(fw["OSTime"], int(clock[0]))

    def cstr(a):
        b = e.read(a, 40)
        return b[:b.index(0)].decode()

    def task(e):
        log["task"].append((e.arg(0), e.arg(2), e.arg(3)))
        e.w32(fw["OSTCBPrioTbl"] + 4 * e.arg(3), 1)

    def dly(e):
        log["dly"].append(e.arg(0))
        if e.r8(S + O_STATE) == ST_HALT: e.w8(S + O_STATE, ST_HALTED)   # the scan task acknowledges

    vm_works = [True]

    def vfo_mr(e):
        log["vm"].append(1)
        if vm_works[0] and not e.r8(fw["popup_id"]) and not e.r8(RS + 0x21): e.w8(RS + 0x15, 1 - e.r8(RS + 0x15))

    def reload(e):
        log["reload"].append(1)
        e.w32(fw["cur_chan_rec"], CHA)

    # the LCD: windows and the WR strobe on GPIOB, data on PE7-14
    fb = {}
    lcd = dict(win=(0, 0, 0, 0), n=0, hi=0)

    def window(e):
        lcd.update(win=tuple(e.arg(i) for i in range(4)), n=0)
        x0, y0, x1, y1 = lcd["win"]
        assert x0 <= x1 < 160 and y0 <= y1 < 128, lcd["win"]

    def strobe(u, acc, addr, size, val, _):
        if val != 1 << 13: return
        b = e.r32(0x4001180C) >> 7 & 0xFF
        x0, y0, x1, y1 = lcd["win"]
        n, lcd["n"] = lcd["n"], lcd["n"] + 1
        if n & 1 == 0: lcd["hi"] = b; return
        n >>= 1; h = y1 - y0 + 1
        assert n < h * (x1 - x0 + 1), "more pixels than the window holds"
        fb[x0 + n // h, y0 + n % h] = lcd["hi"] << 8 | b
    e.u.hook_add(UC_HOOK_MEM_WRITE, strobe, begin=0x40010C14, end=0x40010C14)

    def fe(sh, on):                                       # front-end switch: the chip's 0x1F and the stock shadow
        v = e.r16(fw["at1846_reg1f_shadow"]) & ~(3 << sh) | (3 if on else 2) << sh
        e.w16(fw["at1846_reg1f_shadow"], v); chip["regs"][0x1F] = v
    for n, fn in (("at1846_read_reg", rd), ("at1846_write_reg", wr),
                  ("ui_key_handler", lambda e: log["ukh"].append(1)), ("ui_render", lambda e: log["render"].append(1)),
                  ("ptt_press", lambda e: log["ptt"].append((e.r8(S + O_STATE), e.r32(fw["cur_chan_rec"])))),
                  ("ui_activity_wake", lambda e: log["wake"].append(1)), ("app_event_post", lambda e: log["post"].append(e.arg(0))),
                  ("lcd_text_centered", lambda e: (deep.append(e.u.reg_read(UC_ARM_REG_SP)), log["text"].append((e.arg(2), e.arg(3), cstr(e.r32(e.u.reg_read(UC_ARM_REG_SP))))), texts.add(log["text"][-1][1:]))[2]),
                  ("lcd_set_window", window), ("lcd_write_cmd", lambda e: None),
                  ("sides_reload_freqs", reload), ("chan_apply", lambda e: log["apply"].append(e.r32(fw["cur_chan_rec"]))),
                  ("rf_cmd_post", lambda e: log["cmd"].append(e.arg(0))), ("OSTaskCreate", task), ("OSTimeDly", dly),
                  ("OSSemPend", pend), ("OSSemPost", lambda e: log["sem"].append(-1)),
                  ("OSSchedLock", lambda e: None), ("OSSchedUnlock", lambda e: None),
                  ("at1846_profile_analog", lambda e: log["prof"].append(sum(log["sem"]))),
                  ("at1846_vhf_frontend_set", lambda e: (log["vhf"].append(e.arg(0)), fe(8, e.arg(0)))[1]),
                  ("at1846_uhf_frontend_set", lambda e: (log["uhf"].append(e.arg(0)), fe(0, e.arg(0)))[1]),
                  ("freq_10hz_to_bcd", lambda e: e.write(e.arg(1), bcd(e.arg(0)))), ("key_pf_vfo_mr", vfo_mr),
                  ("rf_chan_rec_select", lambda e: log["sel"].append(1)), ("rf_freq_select_active", lambda e: log["sel"].append(2)),
                  ("frontend_tune_pwm_write", lambda e: log["pwm"].append(e.arg(0)))):
        e.stub(fw[n], fn)

    call = lambda name: e.call(sy[name])
    st = lambda: e.r8(S + O_STATE)
    listed = lambda: hits(e.read(S + O_HITS, 8 * NHITS))
    view = lambda: (BLO(cursor()) + e.r16(S + O_VS) * 1250, e.r16(S + O_VN))
    cursor = lambda: e.r32(S + O_CURSOR)

    def key(k, long=0):
        e.w8(fw["key_code"], k); e.w8(fw["key_long_press"], long); call("scope_key"); e.w8(fw["key_long_press"], 0)

    def passes(n=1):
        """run the sweep to the end of the n-th pass from here; returns the measurements it took"""
        end, a = (e.r16(S + O_PASSES) + n) & 0xFFFF, len(log["word"])
        for _ in range(40000):
            call("scope_scan_step")
            if e.r16(S + O_PASSES) == end: return len(log["word"]) - a
        raise AssertionError("the pass doesn't end")

    def render(full=True):
        log["text"].clear()
        if full: e.w32(fw["disp_dirty_bits"], 0x80000000)
        deep.clear(); call("scope_render"); top = sys.modules[type(e).__module__].SP
        # p12 has 512 bytes: 16 for its loop, 64 for a task switch, TEXT_STACK for stock's text drawing
        assert not deep or top - min(deep) <= 512 - 16 - 64 - TEXT_STACK, "p12's stack: %d bytes" % (top - min(deep))
        assert sum(log["sem"]) == 0, "semaphore unbalanced"
        return [t for _, _, t in log["text"]]

    def shot(name):
        """D878_SCOPE_SHOTS=dir: the screen as a PPM plus its text lines"""
        d = os.environ.get("D878_SCOPE_SHOTS")
        if not d: return
        rgb = b"".join(bytes(((c >> 11) * 255 // 31, (c >> 5 & 63) * 255 // 63, (c & 31) * 255 // 31))
                       for y in range(128) for x in range(160) for c in [fb.get((x, y), 0)])
        open(os.path.join(d, name + ".ppm"), "wb").write(b"P6 160 128 255\n" + rgb)
        open(os.path.join(d, name + ".txt"), "w").write("".join("%d %d %s\n" % t for t in log["text"]))

    # 0. key pickers: ID 55 selectable for short and long keys, round trip consistent
    e.w8(fw["aprs_board_present"], 1)
    for k, n in ((1, 57), (6, 53)):                      # PF1 short (no skips), PF1 long (4 momentary skipped)
        ids = [e.call(fw["keyfn_menu_to_id"], v, k) for v in range(n)]
        assert 55 in ids and ids[-1] == 56 and len(set(ids)) == n, (k, ids[-4:])
        e.w32(fw["list_count"], 57)
        assert e.call(fw["keyfn_id_to_menu"], 55, k) == ids.index(55) and e.r32(fw["list_count"]) == n, (k, e.r32(fw["list_count"]))

    # 1. closed: everything passes through, and table[55] gets installed
    e.w8(fw["key_code"], 0x0D)
    call("scope_key"); call("scope_render")
    assert log["ukh"] == [1] and log["render"] == [1], log
    assert e.r32(fw["key_fn_table"] + 4 * 55) & ~1 == sy["scope_open"] & ~1, "key_fn_table[55] not installed"

    # 1a. the volume knob and the battery are read on the scope's screen too, still not in stock's mode 0x21
    for scr, runs in ((0, 1), (SCOPE_ID, 1), (0x21, 0)):
        e.w8(fw["screen_id"], scr); e.w32(fw["vol_knob_avg"], 0); e.w16(fw["adc_pc2_volume_knob"], 100)
        e.call(fw["battery_monitor_step"])
        assert e.r32(fw["vol_knob_avg"]) == 100 * runs, (scr, e.r32(fw["vol_knob_avg"]))
    e.w8(fw["screen_id"], 0)

    # 1b. refuses while the ais mod is receiving, with a message drawn by the stock popup painter
    drawn = []
    e.stub(fw["ui_popup_show"], lambda e: e.w8(fw["popup_id"], e.arg(0)))
    e.stub(fw["ui_draw_text_centered"], lambda e: drawn.append(cstr(e.r32(e.u.reg_read(UC_ARM_REG_SP) + 8))))
    e.w8(fw["tim6_audio_mode"], 6); call("scope_open")
    assert e.r8(fw["screen_id"]) == 0 and st() == ST_IDLE and not log["task"] and e.r8(fw["popup_id"]) == 0x12
    e.w32(fw["disp_dirty_bits"], 0x20000000); e.call(0x0804179A | 1)
    assert drawn == ["AIS is on:", "no scope"], drawn
    e.w8(fw["tim6_audio_mode"], 0); e.w8(fw["popup_id"], 0); e.w32(fw["disp_dirty_bits"], 0)
    # same in TNC mode, but a settings byte left behind by an image that had the mod doesn't count
    hdr, e_ = e.read(0x080E7800, 128), lambda *n: b"D878MODS" + struct.pack("<HHI", 1, len(n), 0) + b"".join(x.ljust(32, b"\0") for x in n)
    e.w8(RS + 0x54, 0x81); e.write(0x080E7800, e_(b"ais", b"tnc")); drawn.clear(); call("scope_open")
    assert e.r8(fw["screen_id"]) == 0 and st() == ST_IDLE and e.r8(fw["popup_id"]) == 0x12
    e.w32(fw["disp_dirty_bits"], 0x20000000); e.call(0x0804179A | 1); assert drawn == ["TNC is on:", "no scope"], drawn
    e.w8(fw["popup_id"], 0); e.w32(fw["disp_dirty_bits"], 0)
    e.write(0x080E7800, e_(b"tncx", b"scope")); call("scope_open"); assert st() == ST_RUN and not e.r8(fw["popup_id"])
    e.w8(RS + 0x54, 0); e.write(0x080E7800, hdr); log["task"].clear(); e.w32(fw["OSTCBPrioTbl"] + 4 * 15, 0)

    # 2. opens on the narrowest range that holds the main side's frequency; out of every range: full VHF
    for f, r in ((14552000, 1), (15100000, 2), (16255000, 3), (17000000, 0), (21000000, 4), (22350000, 5), (39500000, 6),
                 (44600000, 7), (46256250, 8), (10000000, 0)):
        e.w32(fw["rx_freq_a"], f); e.w8(fw["screen_id"], 0); e.w8(S + O_STATE, ST_IDLE)
        call("scope_open")
        assert e.r8(fw["screen_id"]) == SCOPE_ID and st() == ST_RUN and e.r8(S + O_RANGE) == r, (f, e.r8(S + O_RANGE))
        assert view() == RANGES[r][1:] and (cursor() == f or r == 0), (f, view(), cursor())
    assert len(log["task"]) == 1 and log["task"][0][2] == 15, "scan task created once at prio 15"
    assert log["task"][0][1] == m["boot_ram"] + m["boot_len"] - 4, "task stack top in the boot-RAM slice"

    def reopen(f):
        e.w8(S + O_STATE, ST_IDLE); e.w8(fw["screen_id"], 0); e.w32(fw["rx_freq_a"], f); call("scope_open")

    # 3. a pass over 2 m: chip setup, every 12.5 kHz step measured, tracking filter as stock sets it, only real signals
    # listed, at their real frequency whatever the 12.5 kHz grid
    reopen(14552000)
    air.update({14439000: 30, 14552000: 14, 14694000: 40, 14712750: 20, 14600000: 5})
    log["word"].clear(); log["pwm"].clear(); log["prof"].clear()
    n = passes()
    assert e.r8(RS + 0x2D) == 0 and e.r8(RS + 0x0B) == 0, "dual watch / power save not paused"
    R = chip["regs"]
    assert (R[0x49], R[0x05], R[0x33], R[0x5A], R[0x30]) == (0x3FFF, 0x8763, 0x44DD, 0x04DD, 0x7026), R
    assert log["prof"] == [1], "analog profile once, under the bus semaphore"
    assert log["vhf"][-1] == 1 and log["uhf"][-1] == 0
    words = {round(w * 100 / 16) for w in log["word"]}
    assert words >= {14400000 + 1250 * i for i in range(320)}, "steps not measured"
    assert all(v == track_pwm(w * 100 // 16) for v, w in zip(log["pwm"], log["word"])), "tracking filter"
    H = listed()
    assert [h["f"] for h in H] == [14439000, 14552000, 14694000, 14712750], H
    assert all(h["on"] and h["cnt"] == 1 for h in H) and abs(H[2]["peak"] - 40) <= 4, H
    assert n < 320 * 1.5, "%d measurements for 320 steps" % n
    # still there a pass later: no duplicates, still one transmission each, few extra measurements
    n = passes(3)
    assert [h["cnt"] for h in listed()] == [1] * 4 and n <= 320 * 3 + 6, (n, listed())

    # 3b. it stops: off, but listed, held in the peak trace, and in the waterfall; back again: heard twice
    col = lambda f: (f - view()[0]) * 160 // (view()[1] * 1250)
    del air[14694000]
    passes(2)
    h = [h for h in listed() if h["f"] == 14694000][0]
    assert not h["on"] and e.r8(S + O_CUR + col(14694000)) - 1 < 6 and e.r8(m["boot_ram"] + B_HOLD + col(14694000)) >= 36, h
    air[14694000] = 25
    passes(2)
    h = [h for h in listed() if h["f"] == 14694000][0]
    assert h["on"] and h["cnt"] == 2 and h["peak"] >= 36, h

    # 3c. stock RF re-entry mid-scan (task_p7 reloads a channel profile): seen on 0x33, set up again, step repeated
    np = len(log["prof"]); R[0x33] = 0x4495; R[0x49] = 0x0E19; R[0x5A] = 0x0CDD
    pos = e.r16(S + O_POS); call("scope_scan_step")
    assert R[0x33] == 0x44DD and R[0x49] == 0x3FFF and R[0x5A] == 0x04DD and len(log["prof"]) == np + 1
    assert e.r16(S + O_POS) == pos, "a disturbed step must be measured again"
    # ... and a 2 m DMR profile, whose 0x33 is the scope's own value: the front end went to the other band and the scope
    # swept deaf. Told by the stock shadow at once, by the registers within 16 steps
    for shadow, regs in ((1, {}), (0, {0x1F: 0x0203}), (0, {0x49: 0x0E19})):
        np = len(log["prof"]); R.update(regs)
        if shadow: e.w16(fw["at1846_reg1f_shadow"], 0x0203)
        for _ in range(1 if shadow else 18): call("scope_scan_step")
        assert len(log["prof"]) == np + 1 and R[0x1F] & 0x303 == 0x302 and R[0x49] == 0x3FFF, (shadow, regs, len(log["prof"]) - np)
    # 3c2. a packet is keyed while the sweep waits for the chip: not one register written until it is over, then
    # everything set up again and the sweep goes on where it was
    for skip in range(4):
        key_after[0] = skip
        for _ in range(4): call("scope_service")
        assert key_after[0] < 0 and not wrote and st() == ST_RUN and sum(log["sem"]) == 0, (skip, key_after, wrote, st(), sum(log["sem"]))
        R[0x33] = 0x4495; R[0x30] = 0x4046; pos = e.r16(S + O_POS)
        e.w8(fw["rf_tx_active"], 0); e.w8(fw["aprs_tx_on"], 0)
        for _ in range(3): call("scope_service")
        assert R[0x33] == 0x44DD and R[0x30] == 0x7026 and 0 < e.r16(S + O_POS) - pos <= 3 and e.r8(fw["screen_id"]) == SCOPE_ID
    # 3d. off frequency (synthesizer readback wrong): nothing is ever listed from it
    air[14500000] = 30; chip["wrong"] = 1
    passes()
    assert not [h for h in listed() if h["f"] == 14500000]
    chip["wrong"] = 0; del air[14500000]
    assert sum(log["sem"]) == 0

    # 4. screen: range in the header, labelled scale, bars at the signals, noise stays black
    passes(2)
    t = render(); shot("1_2m")
    assert t[0] == "2M  144.00-148.00" and "145.5200" in t[1] and "heard x1  on air" in t[2], t
    bar = lambda f, y=16: [fb.get((col(f) + dx, y), 0) for dx in (-1, 0, 1)]
    height = lambda c: sum(fb.get((c, y), 0) not in (0, 0xF81F) for y in range(17, 46))
    assert height(col(14439000)) >= 20 and max(height(c) for c in range(col(14400000), col(14430000))) <= 3
    quiet = [fb.get((c, 45), 0) for c in range(160) if min(abs(c - col(f)) for f in air) > 2 and abs(c - col(cursor())) > 4]
    assert sum(v != 0 for v in quiet) <= 4, "noise drawn as signal"
    assert any(fb.get((x, y)) == 0xC618 for x in range(160) for y in range(49, 54)), "no scale labels"
    assert fb[col(14439000), 56] and fb[col(14439000), 58], "carrier not a line in the waterfall"
    # turning the volume knob: stock's popup isn't painted in here, the bottom line says it, then goes back
    e.w8(fw["vol_level_cur"], 23); e.w8(fw["popup_id"], 1); assert "volume 23" in render(False)
    e.w8(fw["popup_id"], 0); assert any("heard x" in q for q in render(False))
    # the cursor is on a signal: its line covers the bar, only the signal's mark stays on top
    assert cursor() == 14552000 and [fb[col(14552000), y] for y in range(14, 46)] == [0x07E0] * 3 + [0xF81F] * 29
    # smoked glass around it: lighter than what is behind, brighter at the edges, nothing beyond
    cc = col(14552000); x = [fb[cc + d, 20] for d in (-5, -4, -3, -2, 2, 3, 4, 5)]
    assert x == [0, 0x6B6D, 0x39E7, 0x39E7, 0x39E7, 0x39E7, 0x6B6D, 0], [hex(v) for v in x]
    # text that hasn't changed isn't drawn again, neither on the clock nor on a key
    e.w8(S + O_DIRTY, 16 | 8); e.w32(fw["disp_dirty_bits"], 0); assert render(False) == [], "same text drawn again"
    h1 = [h for h in listed() if h["f"] == 14552000][0]; q = S + O_HITS + 8 * h1["i"] + 6; v0 = e.r8(q)
    for v in range(8, 50): e.w8(q, 1 | v << 1); e.w8(S + O_DIRTY, 16); assert len(render(False)) == 1, "changed level not drawn"
    e.w8(q, v0); e.w8(S + O_DIRTY, 16); render(False)
    # live update: only what was just measured is drawn
    for _ in range(40): call("scope_scan_step")
    render(False); fb.clear()
    for _ in range(16): call("scope_scan_step")
    e.w8(S + O_DIRTY, 2); e.w32(fw["disp_dirty_bits"], 0)
    render(False)
    assert fb and len({x for x, _ in fb}) <= 24 and not log["text"], len({x for x, _ in fb})

    # 5. Menu walks the signals upwards and wraps; ignored ones are skipped; zoom keeps cursor, peaks and waterfall
    e.w32(S + O_CURSOR, 14400000)
    seen = []
    for _ in range(5): key(MENU); seen.append(cursor())
    assert seen == [14439000, 14552000, 14694000, 14712750, 14439000], seen
    key(ZERO); assert [h["lock"] for h in listed()] == [1, 0, 0, 0]
    for _ in range(4): key(MENU)
    assert cursor() == 14552000, cursor()
    e.w32(S + O_CURSOR, 14439000); key(ZERO); assert not any(h["lock"] for h in listed())
    passes(4)
    e.w32(S + O_CURSOR, 14552000); wf0 = e.read(S + O_WF, 84 * WF_ROWS)
    key(P2)
    assert view()[1] == 80 and view()[0] <= 14552000 < view()[0] + 100000 and cursor() == 14552000, view()
    assert e.read(S + O_WF, 84 * WF_ROWS) == wf0, "zoom touched the waterfall"
    one = lambda f: [h for h in listed() if h["f"] == f][0]
    # zoomed in, the count, the list and Menu know only what is in view; the others are kept for zooming out
    e.w32(S + O_CURSOR, 14530000); vw = view(); assert len(listed()) == 4 and any(t.startswith("1 heard") for t in render()), log["text"]
    key(MENU); assert cursor() == 14552000; key(MENU); assert cursor() == 14552000 and view() == vw, "Menu left the view"
    key(STAR); t = render(); assert sum(" +" in x and "." in x for x in t) == 1 and any(x.startswith("145.5200") for x in t), t
    key(KNOB_CW); assert cursor() == 14552000 and view() == vw; key(STAR)
    air[14530000] = 25; passes(3); e.w32(S + O_CURSOR, 14520000)
    assert any(t.startswith("2 heard") for t in render()), "a new signal in the zoom isn't counted: %s" % log["text"]
    key(MENU); assert cursor() == 14530000; key(P1); passes(1); e.w32(S + O_CURSOR, 14420000)
    assert len(listed()) == 5 and any(t.startswith("5 heard") for t in render()), log["text"]
    del air[14530000]; e.write(S + O_HITS + 8 * one(14530000)["i"], bytes(8))
    e.w32(S + O_CURSOR, 14552000); key(P2)
    assert e.r8(m["boot_ram"] + B_HOLD + col(14552000)) >= 8, "peaks lost in the zoom"
    near = {col(h["f"]) for h in listed()}
    slab = [c for c in range(160) if e.r8(m["boot_ram"] + B_HOLD + c) and c not in near]
    assert not slab and not any(e.read(S + O_CUR, 160)), "zooming in stretched the old columns into blocks: %s" % slab
    render()
    old = [fb.get((c, 60), 0) for c in range(160)]
    assert old[col(14552000)] not in (0, 0x18C3) and sum(v not in (0, 0x18C3) for v in old) <= 12, "old rows not redrawn to scale"
    passes(8); render(); shot("2_zoom")
    assert fb[col(14552000), 56] not in (0, 0x18C3)
    # a fade shorter than a second: off and on again, but the same transmission
    n = one(14552000)["cnt"]; a = air.pop(14552000); passes(2); assert not one(14552000)["on"]
    air[14552000] = a; passes(2)
    assert one(14552000)["on"] and one(14552000)["cnt"] == n, "a short fade is not another transmission"
    key(P1); assert view() == RANGES[1][1:]
    render(); shot("3_back")
    assert fb[159, 56] == 0x18C3 and fb[col(14552000), 56] not in (0, 0x18C3), "a zoomed row covers only its part"

    # 6. Up/Down change the range (a held key's repeats don't); the other band's front end; signals are kept
    key(UP); assert e.r8(S + O_RANGE) == 2
    key(UP, 1); assert e.r8(S + O_RANGE) == 2
    key(DOWN); key(DOWN); key(DOWN); assert e.r8(S + O_RANGE) == 8 and view() == RANGES[8][1:]
    air.update({46256250: 28, 46017500: 12}); passes()
    assert log["uhf"][-1] == 1 and log["vhf"][-1] == 0
    assert [h["f"] for h in listed()][-2:] == [46017500, 46256250] and len(listed()) == 6, listed()
    # a range with long passes looks at recent signals in between
    a = len(log["word"]); n = passes()
    extra = [round(w * 100 / 16) for w in log["word"][a:]].count(46256250)
    assert extra >= 10 and n <= 1600 * 1.08, (extra, n)
    # and notices the end of one before the pass gets back to it
    for _ in range(1000): call("scope_scan_step")
    del air[46017500]
    for _ in range(120): call("scope_scan_step")
    assert [h["on"] for h in listed()][-2:] == [0, 1], listed()
    # a steady carrier stays one transmission, also when only the 3.6 s pass looks at it (ignored: no revisits)
    e.w32(S + O_CURSOR, 46256250); key(ZERO); passes(3)
    assert one(46256250)["on"] and one(46256250)["cnt"] == 1, "steady carrier counted again: %s" % one(46256250)
    key(ZERO)

    # a steady carrier on the first frequency of the view (PS-U starts on a 450.000 spur) doesn't raise the noise floor
    # pass by pass until the weaker signals above it are gone
    save = e.read(S, RAM); vs0 = e.r16(S + O_VS); lo = BLO(RANGES[e.r8(S + O_RANGE)][1]) + vs0 * 1250
    e.w16(S + O_VN, 80); e.w32(S + O_GEN, e.r32(S + O_GEN) + 1); air[lo] = 30
    for _ in range(16 + 80): call("scope_scan_step")
    f1 = e.r16(S + O_FL0)
    for _ in range(80 * 60): call("scope_scan_step")
    assert abs(e.r16(S + O_FL0) - f1) <= 16, "floor climbs: %.1f -> %.1f dB" % (f1 / 8, e.r16(S + O_FL0) / 8)
    del air[lo]; e.write(S, save)

    # 7. the list: by frequency, and no row moves when a signal comes back; its selection is the cursor; long Menu forgets everything
    for _ in range(3000): call("scope_scan_step")
    key(STAR); t = render(); shot("4_list")
    assert t[1].startswith("460.1750 +") and t[1][-1] in "smh" and t[2].startswith("462.5625 +") and t[2].endswith("now"), t
    air[46017500] = 12; passes(2); u = [x[:8] for x in render()]; del air[46017500]; assert u == [x[:8] for x in t], "rows moved: %s" % u
    key(STAR); render(); shot("5_ups")

    DWT = 0xE0001004
    # 8. listening: the stock path gets a private plain-FM record, the channel record stays as it was
    e.w32(S + O_CURSOR, 46256250); before = e.read(CHA, 128); log["apply"].clear(); log["cmd"].clear()
    key(HASH)
    tmp = e.r32(fw["cur_chan_rec"])
    assert st() == ST_LISTEN and tmp == S + O_CUR and tmp % 4 == 0 and log["apply"] == [tmp] and log["cmd"] == [1]
    r = e.read(tmp, 128)
    assert r[:4] == bcd(46256250) and r[8] == 2 and r[9] == 0 and r[0x19] == 5 and r[0x1A] == 5 and r[0x21] == before[0x21] & ~0x2C | 0x10 and before[0x21] & 0x20 and r[0x23:] == before[0x23:]
    assert e.read(CHA, 128) == before and R[0x5A] == 0x0CDD
    assert (e.r32(fw["rx_freq_a"]), e.r32(fw["rx_freq_b"])) == (46256250,) * 2 and log["sel"][-2:] == [1, 2]
    # the APRS board (UVII) finishes a packet meanwhile: stock's own gate drops it, so no popup takes the screen
    def packet():
        e.w8(fw["aprs_rx_frame_ready"], 0); e.w8(fw["ana_rx_audio_open"], 1); e.write(fw["aprs_tx_holdoff"], bytes(2))
        e.w8(fw["aprs_rx_hdr_state"], 2); e.w8(fw["bt_rx_len"], 40); e.w8(fw["bt_rxbuf"] + -1 + 40, 0x7E)
        e.w32(fw["rf_chan_rec"], tmp); e.call(fw["aprs_rx_frame_byte"])
        return e.r8(fw["aprs_rx_frame_ready"])
    assert packet() == 0, "an APRS packet gets through while listening"
    e.w8(tmp + 0x21, r[0x21] | 0x20); assert packet() == 1, "the packet test tests nothing"
    e.w8(tmp + 0x21, r[0x21]); e.w8(fw["aprs_rx_frame_ready"], 0)
    call("scope_service"); t = render(); shot("6_listen")
    assert "462.5625  RSSI" in t[1] and t[2].startswith("#:scan"), t
    # the noise squelch: stock's 25 kHz threshold for the user's level, at most 56; again after stock writes its own
    for lvl, up in ((3, 56), (1, 56), (5, 52), (0, None)):
        e.write(RS + 9, bytes([lvl, lvl])); R[0x48] = stock = 46 << 7 | 43; call("scope_service")
        assert R[0x48] == (up << 7 | up - 3 if up else stock), (lvl, hex(R[0x48]))
    # 8b. FM or DMR, as the baseband reports it
    LINK, EVS, EVC = fw["dmr_link_state"], fw["sct_ev_slot_found"], fw["sct_ev_dmr_cc"]
    dig = [0]; e.stub(fw["chan_is_digital"], lambda e: dig[0])
    look = lambda n=1: ([call("scope_service") for _ in range(n)], render())[1]
    def dmr_call(cc, typ, grp, dst, src, slot):
        st_ = bytearray(20); st_[0], st_[3], st_[4], st_[17] = 1, 1, typ, (slot - 1) << 6; st_[5:9] = bytes.fromhex("%08d" % src)
        e.write(LINK, st_); e.w8(fw["dmr_rx_dst_group"], grp); e.write(fw["dmr_rx_dst_be24"], dst.to_bytes(3, "big")); e.w8(EVC, cc); e.w8(EVS, 0x8F)
    e.w8(EVS, 0x8F); e.w8(EVC, 9); key(KNOB_CW); key(KNOB_CCW)     # reports of the frequency before: not believed
    assert "RSSI" in look(6)[1] and e.r8(EVS) == 0 and e.r8(EVC) == 0xFF
    e.w8(EVS, 0x83); t = look(); assert t[1].endswith("DMR") and "#:scan" in t[2], t
    e.w8(fw["dmr_cc_rx"], 1); e.w8(EVC, 6); t = look()
    assert t[1].endswith("DMR CC6") and "#:scan" in t[2] and e.r8(fw["dmr_cc_rx"]) == 6, t
    dmr_call(6, 2, 1, 2631, 3112345, 2); t = look(); shot("6_dmr"); assert t[2] == "TS2 TG2631 3112345", t
    dmr_call(15, 0x13, 0, 16777215, 16777215, 1); t = look(); assert t[1].endswith("DMR CC15") and t[2] == "ID16777215 16777215", t
    dmr_call(6, 4, 1, 99, 99, 1); assert look()[2] == "ID16777215 16777215", "a data call taken for a voice call"
    dig[0] = 0; e.w8(fw["rx_audio_open"], 1); t = look(); assert t[1].endswith("FM") and "#:scan" in t[2], t
    dig[0] = 1; e.w8(EVC, 3); assert look()[1].endswith("DMR CC3"); e.w8(fw["rx_audio_open"], 0); e.write(LINK, bytes(20))
    assert e.read(tmp, 128) == r, "the record was written over"
    # 8c. stock while listening, and the same with the scope in any other state: both slots and every call heard, no
    # transmission by itself, no call screen, nothing borrowed saved
    e.w32(fw["rf_chan_rec"], tmp); sent, page = [], []
    for n_ in ("sct_link_enter", "sct_leave_standby"): e.stub(fw[n_], lambda e: sent.append("enter"))
    e.stub(fw["sct_tx_switch_digital"], lambda e: sent.append("switch")); e.stub(fw["sct_tx_admit_check"], lambda e: 0)
    e.stub(fw["slot_follow_tx_pick"], lambda e: 0)
    e.stub(fw["nand_write"], lambda e: page.append((e.arg(0), e.read(e.arg(1), min(e.arg(2), 256)))))
    for n_ in ("nand_blk_is_active", "nand_erase_block", "spiflash_read_span", "nand_blk_active_set", "nand_blk_stale_set", "tone_mbox_flush_pending"):
        e.stub(fw[n_], lambda e: 0)
    def stock():
        out = [e.call(fw["digi_monitor_get"]), e.call(fw["slot_follow_option_get"])]
        sent.clear(); e.write(LINK, bytes(20)); out += [e.call(fw["sct_link_request"], 2, 7) & 0xFFFFFFFF, list(sent)]
        sent.clear(); e.write(LINK, bytes(20)); e.call(fw["sct_link_request"], 1, 2); out.append("enter" in sent)
        scr = e.r8(fw["screen_id"]); e.call(fw["dmr_call_screen_show"], 1); out.append(e.r8(fw["screen_id"]) == scr); e.w8(fw["screen_id"], scr)
        page.clear(); e.call(fw["settings_save_nand"]); s_ = page[0][1]; out.append((s_[0x2D], s_[0x0B]))
        page.clear(); e.call(fw["chan_rec_save_current"]); out.append(len(page) > 0)
        return out
    e.w8(RS + 0x34, 0); e.w8(RS + 0x49, 0); e.w8(fw["factory_test_mode"], 0); held = (e.r8(RS + 0x2D), e.r8(RS + 0x0B))
    assert held == (0, 0) and stock() == [2, 2, 0xFFFFFFFF, [], True, True, (1, 1), False], stock()
    assert (e.r8(RS + 0x2D), e.r8(RS + 0x0B)) == held and e.read(tmp, 128) == r
    # restarted while listening: RAM kept, no task, so all of it is stock's again
    prio = e.r32(fw["OSTCBPrioTbl"] + 60); e.w32(fw["OSTCBPrioTbl"] + 60, 0); e.w8(fw["screen_id"], 0); e.w32(fw["cur_chan_rec"], CHA)
    got = stock(); assert got[:2] == [0, 0] and got[2] != 0xFFFFFFFF and "enter" in got[3] and got[4:] == [True, False, (0, 0), True], got
    call("scope_ptt"); assert log["ptt"], "PTT dead after a restart"; log["ptt"].clear()
    e.w8(RS + 0x2D, 1); page.clear(); e.call(fw["settings_save_nand"]); assert page[0][1][0x2D] == 1; e.w8(RS + 0x2D, 0)
    e.w32(fw["OSTCBPrioTbl"] + 60, prio); e.w8(fw["screen_id"], SCOPE_ID); e.w32(fw["cur_chan_rec"], tmp)
    keep = e.r8(S + O_STATE), e.r8(S + O_ACQ); e.w8(S + O_STATE, ST_IDLE); e.w8(S + O_ACQ, 0); e.w8(fw["screen_id"], 0); e.w32(fw["cur_chan_rec"], CHA)
    got = stock(); assert got[:2] == [0, 0] and got[2] != 0xFFFFFFFF and "enter" in got[3] and got[4:] == [True, False, (0, 0), True], got
    e.w8(S + O_STATE, keep[0]); e.w8(S + O_ACQ, keep[1]); e.w8(fw["screen_id"], SCOPE_ID); e.w32(fw["cur_chan_rec"], tmp)
    for k_ in ("post", "apply", "cmd", "dly"): log[k_].clear()
    # the knob: 2.5 kHz clicks that move only the synthesizer (no channel change = no gap in the audio)
    log["apply"].clear(); log["cmd"].clear(); r30 = R[0x30]
    key(KNOB_CW); f = 46256500
    assert cursor() == f and st() == ST_LISTEN and e.r32(fw["rx_freq_a"]) == f and e.read(tmp, 4) == bcd(f), cursor()
    assert not log["apply"] and not log["cmd"] and R[0x29] << 16 | R[0x2A] == (f << 4) // 100 and R[0x30] == r30 | 0x20
    key(KNOB_CW); key(KNOB_CW); assert cursor() == 46257000
    for _ in range(3): key(KNOB_CCW)
    assert cursor() == 46256250, cursor()
    # a fast click would jump over the listed signal: it stops there, the next one goes on
    e.w32(S + O_CURSOR, 46255500); e.w32(DWT, 1000000); key(KNOB_CW); e.w32(DWT, 1000000 + 120000 * 20); key(KNOB_CW)
    assert cursor() == 46256250, "skipped the signal: %d" % cursor()
    # ... and it holds the knob for a quarter of a second, then lets the spin through, past further signals as well
    at = lambda ms: (e.w32(DWT, 1000000 + 120000 * ms), key(KNOB_CW), cursor())[2]
    assert [at(100), at(200), at(300)] == [46256250, 46256250, 46256750]
    e.w32(S + O_CURSOR, 46256000); assert at(340) == 46257000, "one spin caught twice"
    e.w32(S + O_CURSOR, 46256000); assert at(700) == 46256250 and at(850) == 46256500, "slow clicks: every signal, no hold"
    e.w32(DWT, 0)
    # far from where the channel was set up: the full way, for the squelch calibration
    e.w32(S + O_CURSOR, 46500000); key(KNOB_CW); assert log["apply"] == [tmp] and e.r32(fw["rx_freq_a"]) == 46500250
    # from the sweep, # goes to the measured centre, not to the cursor's grid position
    key(HASH); e.w32(S + O_CURSOR, 46256250 + 500); key(HASH); assert cursor() == 46256250 and st() == ST_LISTEN
    key(MENU); assert cursor() == 46017500 and e.read(tmp, 4) == bcd(46017500)
    log["apply"].clear(); log["cmd"].clear(); key(HASH)
    assert st() == ST_RUN and e.r32(fw["cur_chan_rec"]) == CHA and e.read(CHA, 128) == before
    assert log["apply"] == [CHA] and log["cmd"] == [1], "the channel must be applied again before scanning"
    passes(); assert R[0x33] == 0x44DD and R[0x30] == 0x7026, "scan setup not back after listening"
    # PTT does nothing, listening or scanning; Exit twice (back to the scan, out) leaves the radio as it was
    key(HASH); call("scope_ptt"); assert not log["ptt"] and st() == ST_LISTEN
    key(EXIT); call("scope_ptt"); assert not log["ptt"] and st() == ST_RUN and e.r8(fw["screen_id"]) == SCOPE_ID
    key(EXIT); assert st() == ST_IDLE and e.r8(fw["screen_id"]) == 0 and e.read(CHA, 128) == before
    assert e.r8(RS + 0x2D) == 1 and e.r8(RS + 0x0B) == 1 and R[0x5A] == 0x0CDD
    call("scope_ptt"); assert log["ptt"] == [(ST_IDLE, CHA)], "PTT dead after leaving"

    # 8b. zoomed out, the knob lands on the signal in the column, and leaves the column on the next click both ways
    e.w8(fw["screen_id"], 0); e.w32(fw["rx_freq_a"], 45500000); call("scope_open"); call("scope_scan_step")
    while e.r16(S + O_VN) < 1600: key(P1)
    cw = e.r16(S + O_VN) * 1250 // 160; vlo = lambda: BLO(RANGES[e.r8(S + O_RANGE)][1]) + e.r16(S + O_VS) * 1250
    inc = lambda f: (f - vlo()) // cw
    for k, side in ((KNOB_CW, -1), (KNOB_CCW, 1)):
        e.w32(S + O_CURSOR, vlo() + (inc(46256250) + side) * cw + cw // 2 // 1250 * 1250); key(k)
        assert cursor() == 46256250, "knob beside the signal: %d" % cursor()
        key(k); assert inc(cursor()) == inc(46256250) - side, "knob stuck on the signal"
    e.w32(S + O_CURSOR, 46256250 + (2500 if inc(46258750) == inc(46256250) else -2500)); key(HASH)
    assert cursor() == 46256250 and st() == ST_LISTEN, "# listens beside the bar: %d" % cursor()
    key(HASH); key(EXIT); assert st() == ST_IDLE

    # 9. signals survive closing; Exit leaves, without a tune nothing changes
    e.w8(fw["screen_id"], 0); e.w32(fw["rx_freq_a"], 14552000); n = len(listed()); call("scope_open")
    assert len(listed()) == n and not any(h["on"] for h in listed())
    passes(); log["cmd"].clear()
    for k in (P1, P1, P2, P2, P2, P2): key(k); assert st() == ST_RUN, "a zoom press too many does something else"
    assert e.r16(S + O_VN) == 80
    key(EXIT)
    assert st() == ST_IDLE and e.r8(fw["screen_id"]) == 0 and log["cmd"][-1] == 1 and not log["vm"] and e.read(CHA, 128) == before
    # 9b. left alone for 10 minutes it closes as Exit does, listening too unless there is something to hear
    def left(sec, sq=0):
        """state after sec seconds without a key"""
        for _ in range(4):
            clock[0] += 200 * sec / 4; e.w32(fw["OSTime"], int(clock[0])); e.w8(fw["ana_sq_open"], sq); call("scope_service"); call("scope_service")
        return st(), e.r8(fw["screen_id"])
    reopen(14552000); passes(); n = len(listed())
    assert left(590) == (ST_RUN, SCOPE_ID); key(KNOB_CW); assert left(590) == (ST_RUN, SCOPE_ID), "the knob is use"
    e.w8(fw["popup_id"], 1); render(False); e.w8(fw["popup_id"], 0); render(False); assert left(590)[0] == ST_RUN, "so is the volume"
    assert left(20) == (ST_IDLE, 0) and len(listed()) == n and e.r8(RS + 0x0B) == 1 and e.r8(RS + 0x2D) == 1
    reopen(14552000); passes(); key(HASH); assert left(2000, 1)[0] == ST_LISTEN, "closed while someone listens"
    assert left(620, 0) == (ST_IDLE, 0) and e.read(CHA, 128) == before and e.r32(fw["cur_chan_rec"]) == CHA

    # P2 while listening = what is heard into VFO A, selected and saved, and out. From side B or a memory channel stock's
    # own switches run first; where they refuse nothing is written
    def ab(e):
        log["vm"].append(2)
        if vm_works[0] and not e.r8(RS + 0x21): e.w8(RS + 0x2C, 1 - e.r8(RS + 0x2C))
    e.stub(fw["key_pf_main_ch_switch"], ab)
    e.stub(fw["ui_popup_close"], lambda e: e.w8(fw["popup_id"], 0))
    KEEP = [0, 1, 2, 3, 8, 9, 0x19, 0x1A, 0x20, 0x21, 0x7C, 0x7D, 0x7E, 0x7F]
    old = bytearray(before); old[8] = 0x54; old[9] = 0x11; old[0x19] |= 0x10; old[0x1A] |= 0x10; old[0x20] = 1; old[0x21] = 0x2D; old = bytes(old)
    getters = lambda: (e.call(fw["digi_monitor_get"]), e.call(fw["slot_follow_option_get"]))
    other = e.read(CHB, 128); e.w8(RS + 0x49, 0); dig[0] = 0
    H_FM, H_DMR = 1, 2
    for side, mode, works, vm, (hm, cc, slot, dst), typ in (
            (0, 1, True, [], (H_FM, 0, 0, 0), 0), (0, 0, True, [1], (H_DMR, 6, 2, 2631), 1), (1, 1, True, [2], (H_DMR, 11, 1, 99), 1),
            (1, 0, True, [2, 1], (H_DMR, 255, 0, 0), 1), (0, 1, True, [], (0, 0, 0, 0), 2), (0, 0, False, [1], (H_DMR, 6, 1, 9), None),
            (1, 1, False, [2], (H_DMR, 6, 1, 9), None)):
        e.write(CHA, old); e.w8(RS + 0x15, mode); e.w8(RS + 0x16, 1); vm_works[0] = works
        reopen(14552000); passes(); e.w8(RS + 0x2C, side); e.w32(S + O_CURSOR, 14694000); key(HASH)
        e.write(S + O_CUR + 128, struct.pack("<IIBBBB", dst, 0x3112345, hm, cc, slot, 1))
        e.w8(fw["popup_id"], 1); e.w8(RS + 0x21, 1); e.write(fw["vfo_zone_reload"], b"\1\1")    # volume popup, FM radio on, a repeater search before
        log["vm"].clear(); page.clear(); key(P2); new = e.read(CHA, 128); assert e.r8(RS + 0x21) == 0
        assert st() == ST_IDLE and e.r8(fw["screen_id"]) == 0 and log["vm"] == vm and e.read(CHB, 128) == other
        assert (e.r8(RS + 0x2D), e.r8(RS + 0x0B)) == (1, 1)
        if typ is None:
            assert new == old and not page, "written although stock refused to switch"; e.w8(RS + 0x2C, 0); continue
        assert (e.r8(RS + 0x2C), e.r8(RS + 0x15)) == (0, 1)
        assert new[:4] == bcd(14694000) and new[8] == old[8] & 0x0C | typ and new[9] == 0 and new[0x19] < 16 and new[0x1A] < 16
        assert new[0x20] == (cc if hm == H_DMR and cc < 16 else 1) and new[0x21] == 0x10 | (slot == 2 if dst else 1), new[0x21]
        assert any(new[i] != 0 for i in range(0x7C, 128)) == (hm != H_FM) and all(new[i] == old[i] for i in range(128) if i not in KEEP)
        assert any(a >> 18 == 0xFC0000 >> 18 and new[:64] in d for a, d in page) and any(new[64:] in d for a, d in page), "VFO A not saved"
        on, off = (2, 2), (0, 0)
        e.w32(fw["rf_chan_rec"], CHA); assert getters() == (off if hm == H_FM else on)
        magic = e.r32(S); e.w32(S, 0); assert getters() == (off if hm == H_FM else on), "after a restart"; e.w32(S, magic)
        if hm == H_FM: e.w8(RS + 0x49, 1); assert getters() == (1, 1), "the user's setting"; e.w8(RS + 0x49, 0)
        e.w32(fw["rf_chan_rec"], CHB); assert getters() == off, "side B"; e.w32(fw["rf_chan_rec"], CHA)
        e.w8(RS + 0x15, 0); assert getters() == off, "a memory channel"; e.w8(RS + 0x15, 1)
        e.write(CHA, bcd(14694500)); assert getters() == off, "another frequency"
    for f_, t_ in ((16202500, 0), (16197500, 0), (16200000, 2)):    # nothing heard: AIS channels analog, others open
        e.write(CHA, old); reopen(16240000); e.w32(S + O_CURSOR, f_); key(HASH); key(P2); assert e.r8(CHA + 8) & 3 == t_ and e.read(CHA, 4) == bcd(f_)
    e.write(CHA, bytes(128)); assert getters() == (0, 0), "an empty record"
    e.w8(RS + 0x2C, 1); e.w32(fw["rx_freq_b"], 15500000); reopen(14552000); assert 14400000 <= cursor() <= 14800000, "opened at the other side's frequency"
    key(EXIT); e.w8(RS + 0x2C, 0)
    assert e.r8(RS + 0x49) == 0
    e.write(CHA, before); e.w8(RS + 0x15, 1); vm_works[0] = True

    # 10. knob: a column per detent, faster when spun, clamped to the view
    def knob(k, ms):
        e.w32(DWT, (e.r32(DWT) + ms * 120000) & 0xFFFFFFFF); key(k); return (cursor() - 14400000) // 1250
    reopen(14552000); e.w32(S + O_CURSOR, 14400000 + 1250 * 100); e.w32(DWT, 1)
    assert [knob(KNOB_CW, x) for x in (500, 20, 45, 90, 200)] == [102, 118, 126, 130, 132]
    assert knob(KNOB_CCW, 20) == 130
    for _ in range(20): knob(KNOB_CCW, 10)
    assert cursor() == 14400000
    for _ in range(30): knob(KNOB_CW, 10)
    assert cursor() == 14400000 + 319 * 1250
    e.w32(DWT, 0)

    # 11. more signals than the list holds: the longest silent makes room, ignored ones stay
    e.write(S + O_HITS, bytes(8 * NHITS)); air.clear()
    air.update({14402500 + 5000 * i: 20 for i in range(40)}); passes(2)
    assert len(listed()) == 40, len(listed())
    e.w32(S + O_CURSOR, 14402500); key(ZERO)
    air.clear(); passes(8); air[14700000] = 25; passes(2)
    L = [h["f"] for h in listed()]
    assert len(L) == 40 and 14700000 in L and 14402500 in L
    key(MENU, 1); assert not listed()

    # more than it holds all on the air: it says so, keeps the strong ones, measures none over and over, and zooming in helps
    reopen(14552000); key(MENU, 1); weak = [14407500 + 5000 * i for i in range(50)]; strong = [14670000 + 10000 * i for i in range(12)]
    air.update({f: 14 for f in weak}); air.update({f: 30 for f in strong}); passes(6); e.w32(S + O_CURSOR, 14790000)
    L = [h["f"] for h in listed()]; a = passes(4) / 4
    assert len(L) == 40 and all(min(abs(f - q) for f in L) <= 500 for q in strong), "strong signals not on the full list: %s" % L
    assert L == [h["f"] for h in listed()] and a < 320 * 1.15, "a full list keeps changing: %.0f readings a pass" % a
    assert any("40+ heard, zoom in" in t for t in render()), log["text"]
    e.w32(S + O_CURSOR, 14630000); key(P2); passes(5); lo, n = view(); L = [h["f"] for h in listed()]
    seen = [q for q in weak + strong if lo + 2500 < q < lo + n * 1250 - 2500]
    assert len(seen) > 8 and all(min(abs(f - q) for f in L) <= 500 for q in seen), "zoomed in, but still missing: %s" % seen
    assert not any("zoom in" in t for t in render()), log["text"]
    air.clear(); reopen(14552000); key(MENU, 1)

    # a strong TV channel (6 MHz wide, in the 220 range) is no signal: nothing of it on the list, hardly any time lost,
    # and a signal close above, below or strong enough inside it is found
    air.clear(); tv[:] = [21000000, 21600000, 20]; reopen(14552000)
    while e.r8(S + O_RANGE) != [x[0] for x in RANGES].index("220"): key(UP)
    key(MENU, 1); passes(1); quiet = [20980000, 21640000, 21300000]; air.update({quiet[0]: 20, quiet[1]: 20, quiet[2]: 38})
    n = passes(3) / 3; L = [h["f"] for h in listed()]
    fake = [f for f in L if min(abs(f - q) for q in quiet) > 500]
    assert all(min(abs(f - q) for f in L) <= 500 for q in quiet), "signals beside the TV channel missed: %s" % L
    assert len(fake) <= 2 and n < 6880 * 1.1, "TV channel taken for signals: %d listed, %.0f readings a pass" % (len(fake), n)
    c0, c1 = (((f - 20000000) // 1250) * 160 // 6880 for f in (21010000, 21590000))     # ... and the whole block shows
    cur = [x - 1 for x in e.read(S + O_CUR, 160)]
    assert min(cur[c0 + 1:c1]) >= 12 and max(cur[c1 + 8:c1 + 40]) < 8, "TV channel not drawn as a block: %s" % cur[c0 - 3:c1 + 12]
    # ... it goes off in the middle of the sweep over it, and comes back: what is above it is found, no false signals
    air.clear(); air[21400000] = 20; key(MENU, 1); passes(1); key(MENU, 1)
    while e.r16(S + O_POS) < (21300000 - 20000000) // 1250: call("scope_scan_step")
    off = list(tv); tv.clear(); passes(1)
    L = [h["f"] for h in listed()]; assert any(abs(f - 21400000) <= 500 for f in L) and len(L) <= 3, "block gone: %s" % L
    air.clear(); key(MENU, 1)
    while e.r16(S + O_POS) < (21300000 - 20000000) // 1250: call("scope_scan_step")
    tv[:] = off; passes(1); assert len(listed()) <= 2, "block back: %s" % listed()
    tv.clear(); air.clear(); reopen(14552000)

    # the widest list rows there can be (their width is checked at the end): every age, a three-digit age, ignored, on air
    while e.r8(S + O_RANGE) != [x[0] for x in RANGES].index("70CM"): key(UP)
    sec = e.r16(S + O_SEC); ages = [(s, 0, 0) for s in (99, 100, 5999, 6000, 65000)] + [(0, 1, 0), (0, 0, 1)]
    e.write(S + O_HITS, b"".join(struct.pack("<IHBB", 44444400 // 250 + 4 * i | 127 << 18 | 44 << 25 | lock << 31, sec - a & 0xFFFF, on | 44 << 1, 30)
                                 for i, (a, lock, on) in enumerate(ages)) + bytes(8 * (NHITS - len(ages))))
    key(STAR); t = render(); rows = [x.split(" ", 1)[1] for x in t[1:8]]; key(STAR)
    assert rows == ["+44 99s", "+44 1m", "+44 99m", "+44 1h", "+44 18h", " ignored", "+44 now"], t
    texts |= {(12, "444.4444 +44 %s" % a) for a in ("44s", "99s", "44m", "99m", "44h", "now")}
    e.write(S + O_HITS, bytes(8 * NHITS)); reopen(14552000)

    # 12. a pending task-side exit: the next key restores; stock takes the screen: the task restores, no forced standby
    e.w8(S + O_STATE, ST_STOP); e.w8(S + O_STANDBY, 1); key(KNOB_CW)
    assert st() == ST_IDLE and e.r8(fw["screen_id"]) == 0
    for lis in (0, 1):
        reopen(14552000)
        if lis: key(HASH)
        log["render"].clear(); e.w8(fw["screen_id"], 7); call("scope_render")
        assert st() == ST_STOP and e.r8(S + O_STANDBY) == 0 and log["render"] == [1]
        call("scope_service")
        assert st() == ST_IDLE and e.r8(fw["screen_id"]) == 7 and e.r32(fw["cur_chan_rec"]) == CHA and e.read(CHA, 128) == before
    # 13. every range draws and sweeps within bounds at every zoom level
    for r in range(len(RANGES)):
        reopen(14552000)
        for _ in range((r - 1) % 9): key(UP)
        while True:
            for _ in range(40): call("scope_scan_step")
            render()
            if view()[1] == 80: break
            key(P2)
    # 14. every text fits the screen in the stock fonts (one pixel too wide and stock draws nothing), worst cases included
    texts |= {(h, t) for h in (12,) for t in ("40 heard  Menu:next", "40+ heard, zoom in", "heard x127  99m ago", "heard x127  on air",
                                           "ignored x127  99m", "ignored x127  now", "444.4444  +44dB", "444.4444  RSSI 144")}
    wide = []
    for h, t in sorted(texts):
        e.write(S + O_CUR, t.encode() + b"\0")
        w = e.call(fw["lcd_text_width"], S + O_CUR, h, 0xFF, 0) & 0xFFFF
        if w > 160: wide.append((t, h, w))
    assert not wide, "too wide, stock drops them: %s" % wide
    return ("Predicting selectable, passthrough, range by frequency, full coverage, signals listed at their frequency, on/off/heard, "
            "re-arm, readback reject, screen pixels, zoom keeps peaks and waterfall, revisits, list, listening on a private record, "
            "PTT, into VFO A (FM / DMR / unknown, side B, channel, refused, saved), knob, eviction, stuck exit, screen loss, all ranges")
