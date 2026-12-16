"""ais: AIS receive on 161.975/162.025 MHz (ships, shown in the stock APRS popup and inbox).
Chains with aprs_rx / tnc (TIM6 mode 6 to their 5); either/or with capture."""
import base64
import json
import struct
import sys
import zlib
from pathlib import Path

NAME = "ais"
VERSION = 1
RAM = 3424
SOURCES = ["ais.c"]
HOOKS = [
    dict(site=0x08004A4C, orig="032801d106f092f8", asm="nop\nnop\nbl {ais_tim6}", next="ais_next_tim6", stock="tim6_audio_zero_cross_period",
         why="TIM6_IRQHandler: every mode except 1/2 reaches ais_tim6(mode); 6 = demod, others go down the chain"),
    dict(site=0x08029D64, orig="4ef05cfc", asm="bl {ais_p14}", next="ais_next_p14", stock="aprs_rx_frame_process",
         why="task_p14_housekeeping_loop -> aprs_rx_frame_process"),
    dict(site=0x08078672, orig="fef793f9", asm="bl {ais_fcs}", next="ais_next_fcs", stock="ax25_fcs_check",
         why="aprs_rx_frame_process -> ax25_fcs_check: our frames are ours"),
    dict(site=0x08079312, orig="fdf7c7fc", asm="bl {ais_rx_show}",
         why="aprs_rx_frame_process -> aprs_rx_show: inbox updates of known ships don't pop up"),
    dict(site=0x0807455C, orig="0020", asm="movs r0, #1",
         why="bt_board_probe: aprs_board_present starts as 1 (unhides Ana APRS Info)"),
    dict(site=0x080424EA, orig="fdf7a1f9", asm="bl {ais_paint}", why="-> paint_standby: the AIS label"),
    dict(site=0x0802F77E, orig="fdf77efd", asm="bl {ais_text_spd}", why="paint_screen_0c: speed line, knots"),
    dict(site=0x0802F9AC, orig="fdf767fc", asm="bl {ais_text_mmsi}", why="paint_screen_0c: altitude line -> MMSI"),
    dict(site=0x0802FBBA, orig="fdf742f8", asm="bl {ais_text_name}", why="paint_screen_0c: ID line -> full name"),
    dict(site=0x0802AB7A, orig="ddf754fd", asm="bl {ais_forbid}", why="ptt_press -> ptt_forbidden"),
    dict(site=0x0802AB8A, orig="ddf780fc", asm="bl {ais_forbid_other}", why="ptt_press -> ptt_forbidden_other"),
    dict(site=0x0806172A, orig="fff795fb", asm="bl {ais_apply_hi}", why="task_p7_rf_cmd -> rf_cmd_apply_hi (TX)"),
    dict(site=0x08061730, orig="fef7a8fd", asm="bl {ais_apply_lo}",
         why="task_p7_rf_cmd -> rf_cmd_apply_lo: our chip setup back right after the stock profile load"),
    dict(site=0x080847A2, orig="dcf759fb", asm="bl {ais_apply_hi}", why="DMR stack -> rf_cmd_apply_hi (TX)"),
]

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tools"))
import ais as A  # noqa: E402
import aisrx  # noqa: E402

# struct state offsets (ais.c) the host uses: test_freq, then frames/repaired/injected/dropped
OFF_TEST_FREQ, OFF_STATS, OFF_TRIPPED = 1580, 1588, 1164
OFF_BASE, OFF_BASE_MMSI, OFF_CAND, OFF_REAPPLIED = 1576, 3396, 2176, 3400
RAMCODE = 1152
DW_SAVED = 0x3D                     # ais.c: spare radio_settings byte, 1 = AIS paused dual watch
AIS_HZ = 16197500


def prebuild(gen):
    (gen / "ais_eq.h").write_text("#define EQ_WEIGHTS %s\n#define EQ_BIAS (%d)\n"
                                  % (", ".join(map(str, aisrx.WQ)), aisrx.BIAS))


def vectors():
    for v in json.loads((Path(__file__).with_name("vectors.json")).read_text()):
        raw = zlib.decompress(base64.b64decode(v["samples"]))
        yield bytes.fromhex(v["msg"]), v["repaired"], struct.unpack("<%dH" % (len(raw) // 2), raw)


def test(e, m, fw):
    import unicorn.arm_const as U
    s = m["syms"]
    chip = {0x30: 0x4026, 0x33: 0x4493, 0x58: 0x8085}
    BOOT1 = {0: 0xB, 1: 0xB, 2: 0xB, 3: 0xB, 4: 0xC, 5: 0xC, 6: 0x14}   # page-1 0x00-0x06 as the radio boots
    page1, page, pwm = dict(BOOT1), [0], []
    tim, frames, shows, texts, tx = [], [], [], [], []
    def wreg(e):
        k, v = e.arg(0), e.arg(1)
        if k == 0x7F:
            page[0] = v
        (page1 if page[0] else chip)[k] = v
    e.stub(fw["at1846_read_reg"], lambda e: (page1 if page[0] else chip).get(e.arg(0), 0))
    e.stub(fw["at1846_write_reg"], wreg)
    e.stub(fw["frontend_tune_pwm_write"], lambda e: pwm.append(e.arg(0)))
    posts = []
    e.stub(fw["app_event_post"], lambda e: posts.append(e.arg(0)))
    for f in ("OSSemPend", "OSSemPost", "standby_sub_layout", "sides_reload_freqs", "rf_cmd_post", "tim6_audio_zero_cross_period"):
        e.stub(fw[f], lambda e: 0)
    e.stub(fw["tim6_set_rate"], lambda e: tim.append(("rate", e.arg(0))))
    e.stub(fw["TIM_Cmd"], lambda e: tim.append(("cmd", e.arg(1))))

    def parser(e):
        if e.r8(fw["aprs_rx_frame_ready"]):
            n = e.r8(fw["aprs_rx_frame_len"])
            raw = e.read(fw["aprs_rx_frame"], 300)
            frames.append(raw[7:n + 3])                        # body + FCS
            assert raw[n + 3:n + 5] == b"~\0"
            assert e.call(s["ais_fcs"], 0x20000000, 0) == 1
            e.call(s["ais_rx_show"])
            e.w8(fw["aprs_rx_frame_ready"], 0)
    # aprs_rx_frame_process is stubbed by a function that calls back into the mod: run it at a lower stack
    pending = []
    e.stub(fw["aprs_rx_frame_process"], lambda e: pending.append(1) and None)
    e.stub(fw["aprs_rx_show"], lambda e: shows.append(1))
    e.stub(fw["ax25_fcs_check"], lambda e: 0)
    e.stub(fw["ptt_forbidden"], lambda e: 0)
    e.stub(fw["ptt_forbidden_other"], lambda e: 0)
    e.stub(fw["rf_cmd_apply_hi"], lambda e: tx.append(e.arg(0)))
    def text(e):
        sp = e.u.reg_read(U.UC_ARM_REG_SP)
        a = e.r32(sp + 12)
        texts.append(e.read(a, 32).split(b"\0")[0].decode())
    e.stub(fw["ui_text_field"], text)
    e.stub(fw["ui_text_field_mid"], text)

    def paint(fn, default):
        e.write(0x20010100, default.encode() + b"\0")
        u = e.u
        sp = 0x20015600
        u.mem_write(sp, struct.pack("<5I", 0x12, 0x12, 0xC, 0x20010100, 0xFF))
        u.reg_write(U.UC_ARM_REG_SP, sp)
        u.reg_write(U.UC_ARM_REG_LR, 0x08000101)
        u.emu_start(s[fn] | 1, 0x08000100, count=100000)
        return texts.pop()

    def p14():
        e.call(s["ais_p14"], count=20_000_000)
        if pending:
            pending.clear()
            parser(e)
            if not e.r8(fw["aprs_rx_frame_ready"]):
                e.call(s["ais_p14"], count=20_000_000)          # clears ours/quiet as the next loop does
                pending.clear()

    def feed(samples):
        adc = fw["adc_pc0_rx_audio"]
        for x in list(samples) + [2048] * 100:
            e.w16(adc, x)
            e.call(s["ais_tim6"], 6)

    now = [1000]

    def later(ticks):
        now[0] += ticks
        e.w32(fw["OSTime"], now[0])

    e.write(m["ram"], b"\xA5" * m["ram_len"])
    later(0)
    e.w8(fw["screen_id"], 0)
    e.w8(fw["rf_tx_active"], 0)
    e.w8(fw["radio_settings"] + 0x2D, 0)
    e.w8(fw["radio_settings"] + DW_SAVED, 0)
    for f in ("rx_freq_10hz", "rx_freq_a", "tx_freq_10hz", "tx_freq_a", "rx_freq_b"):
        e.w32(fw[f], 14565000)
    p14()
    assert not tim and chip[0x33] == 0x4493 and not frames, "active off the AIS channels"
    assert not e.call(s["ais_forbid"]) and not e.call(s["ais_forbid_other"])
    e.call(s["ais_apply_hi"], 0x0E)
    assert tx == [0x0E], tx

    e.calls.clear()
    e.call(s["ais_tim6"], 3)                                   # not ours: down the chain
    assert e.calls == [fw["tim6_audio_zero_cross_period"]], e.calls

    # .ramtext runs from its RAM copy and must be self-contained: break the flash original
    begin, end = s["ram_begin"] & ~1, s["ram_end"] & ~1
    assert 0 < end - begin <= RAMCODE, "ramtext is %d bytes, room for %d" % (end - begin, RAMCODE)
    assert e.read(m["ram"], end - begin) == e.read(begin, end - begin), "RAM copy"
    e.write(begin, b"\x00\xde" * ((end - begin) // 2))            # udf
    assert not e.r32(m["ram"] + OFF_TRIPPED)

    # host test frequency: active there too
    e.w32(m["ram"] + OFF_TEST_FREQ, 14565000)
    e.w8(fw["radio_settings"] + 0x2D, 1)
    p14()
    assert e.r8(fw["tim6_audio_mode"]) == 6 and tim == [("rate", 3124), ("cmd", 1)], tim
    assert e.r8(fw["radio_settings"] + 0x2D) == 0, "dual watch not paused"
    assert e.r8(fw["radio_settings"] + DW_SAVED) == 1, "pause not recorded in the settings page"
    assert posts == [0x7FFFFFFF], "screen not redrawn: %s" % posts
    assert chip[0x30] == 0x7026 and chip[0x33] == 0x44DD and chip[0x58] == 0x80E5 and chip[0x15] == 0x1F00, chip
    assert all(page1[k] == 0x3F44 for k in range(16)) and page1[0x12] == 0xE0EB and page[0] == 0, page1
    assert chip[0x0A] == 0x43A0, "page-1 table landed on page 0"
    assert not pwm, "tracking filter moved off 162 MHz"
    e.w32(m["ram"] + OFF_TEST_FREQ, 0)
    p14()
    assert e.r8(fw["tim6_audio_mode"]) == 0 and e.r8(fw["radio_settings"] + 0x2D) == 1 and len(posts) == 2
    assert e.r8(fw["radio_settings"] + DW_SAVED) == 0

    # the real channel: no transmit, chip profile put back after a retune
    for f in ("rx_freq_10hz", "rx_freq_a", "tx_freq_10hz", "tx_freq_a"):
        e.w32(fw[f], AIS_HZ)
    # receiving AIS: no TX of any kind, also when a repeater offset moves the TX frequency away
    for txf in (AIS_HZ, AIS_HZ + 500000):
        for f in ("tx_freq_10hz", "tx_freq_a"):
            e.w32(fw[f], txf)
        tx.clear()
        assert e.call(s["ais_forbid"]) and e.call(s["ais_forbid_other"]), "PTT allowed on AIS"
        for cmd in (0x0E, 0x14, 0x16):
            e.call(s["ais_apply_hi"], cmd)
        assert not tx, "TX in AIS mode: %s" % tx
    # AIS on the sub side only: its PTT is refused, the main side's is not
    for f in ("rx_freq_10hz", "rx_freq_a"):
        e.w32(fw[f], 14565000)
    e.w32(fw["rx_freq_b"], AIS_HZ)
    assert not e.call(s["ais_forbid"]) and e.call(s["ais_forbid_other"])
    for f in ("rx_freq_10hz", "rx_freq_a"):
        e.w32(fw[f], AIS_HZ)
    e.w32(fw["rx_freq_b"], 14565000)
    chip.update({0x30: 0x4026, 0x33: 0x4493, 0x58: 0x8085})
    p14()
    assert chip[0x30] == 0x7026 and chip[0x33] == 0x44DD
    # a stock RX command reloads the profile: ours is back before the task lets go of the bus
    def reload(e):
        chip.update({0x30: 0x4026, 0x33: 0x4493, 0x58: 0x8085})
    e.stub(fw["rf_cmd_apply_lo"], reload)
    n0 = e.r32(m["ram"] + OFF_REAPPLIED)
    pwm.clear()
    e.call(s["ais_apply_lo"], 1)
    assert chip[0x30] == 0x7026 and chip[0x33] == 0x44DD and chip[0x58] == 0x80E5, chip
    assert page1.get(0x07) == 0x3F44 and page[0] == 0 and pwm == [3600], (page1, pwm)
    assert e.r32(m["ram"] + OFF_REAPPLIED) == n0 + 1
    for f in ("rx_freq_10hz", "rx_freq_a"):
        e.w32(fw[f], 14565000)
    e.call(s["ais_apply_lo"], 1)
    assert chip[0x33] == 0x4493, "profile changed off the AIS channels"
    assert all(page1[k] == BOOT1[k] for k in range(7)) and page[0] == 0, "AGC table 0x00-0x06 not put back: %s" % page1
    page1.update({k: 0x1111 for k in range(7)})     # nothing saved any more: later loads leave them alone
    e.call(s["ais_apply_lo"], 1)
    assert page1[0] == 0x1111
    for f in ("rx_freq_10hz", "rx_freq_a"):
        e.w32(fw[f], AIS_HZ)

    # status-row label: on while the main side is on AIS, cleared once on leaving
    label, fills = [], []
    e.stub(fw["paint_standby"], lambda e: label.append("paint"))
    e.stub(fw["lcd_draw_text"], lambda e: label.append(e.read(e.r32(e.u.reg_read(U.UC_ARM_REG_SP) + 4), 4)))
    e.stub(fw["lcd_fill_rect_rounded"], lambda e: fills.append(1))
    e.call(s["ais_paint"])
    assert label == ["paint", b"AIS\0"] and not fills, label
    e.w32(fw["rx_freq_a"], 14565000)
    label.clear()
    e.call(s["ais_paint"])
    e.call(s["ais_paint"])
    assert label == ["paint", "paint"] and len(fills) == 1, (label, fills)
    e.w32(fw["rx_freq_a"], AIS_HZ)

    # demodulator against the reference on recorded bursts
    stats = lambda: struct.unpack("<4I", e.read(m["ram"] + OFF_STATS, 16))
    heard, nrep = [], 0
    once = next(s_ for msg, _, s_ in vectors() if A.parse(msg)["mmsi"] == 235000001)
    later(100)
    feed(once)
    p14()
    assert stats()[0] == 1 and not frames, "a ship heard once must not show"
    for msg, repaired, samples in vectors():
        assert aisrx.decode(list(samples) + [2048] * 100) == [msg]
        before = stats()
        later(100)
        feed(samples)
        p14()
        after = stats()
        assert after[0] > before[0], "not decoded: %s" % msg.hex()
        nrep += after[1] - before[1]
        heard.append(A.parse(msg))
    assert nrep >= 1, "no repair exercised"
    for _ in range(4):
        p14()

    # every ship heard twice is on screen once per name state; positions and names as sent
    by = {}
    for f in frames:
        call = bytes(b >> 1 for b in f[7:13]).decode()
        by.setdefault(call, []).append(f[16:-2].decode())
    assert set(by) == {"456789", "654321", "000001"} and [len(by[k]) for k in ("456789", "654321", "000001")] == [2, 2, 1], by
    ship = by["456789"][-1]
    assert ship.startswith("!0030.00N/00030.00Es087/012MMSI 123456789 EVERGREEN ACE"), ship
    yacht = by["654321"][-1]
    assert yacht.startswith("!0015.00S/00045.00WY200/005MMSI 987654321 TEST YACHT"), yacht
    popups = len(shows)
    assert popups == len(frames), "new ships and new names pop up"

    e.write(fw["aprs_rec_call"], b"456789")
    assert paint("ais_text_spd", "Spd:12Km/h") == "Spd:12.3kn"
    assert paint("ais_text_mmsi", "Alt:___m") == "MMSI:123456789"
    assert paint("ais_text_name", "ID:456789-0") == "ID:EVERGREEN ACE"
    e.write(fw["aprs_rec_call"], b"N0CALL")
    assert paint("ais_text_mmsi", "Alt:___m") == "Alt:___m"

    # ten minutes on: a quiet inbox update, no popup
    n = len(frames)
    later(130000)
    for msg, _, samples in vectors():
        if A.parse(msg)["mmsi"] == 123456789:
            feed(samples)
            p14()
    for _ in range(3):
        p14()
    assert len(frames) == n + 1 and len(shows) == popups, (len(frames) - n, len(shows) - popups)

    # a shore station (type 4): counted for the host, never a ship. The burst goes straight into a
    # waiting buffer as the deframer would leave it: line levels after the opening flag
    msg = A.pack([(4, 6), (0, 2), (2350000, 30), (0, 130)])
    lv = [int(x > 0) for x in A.line_symbols(msg)]
    start = 24 + 8                                             # training, opening flag
    levels = lv[start:-4]
    bits = [0] * 16
    for i, b in enumerate(levels):
        bits[i // 32] |= b << (i % 32)
    e.write(m["ram"] + OFF_CAND + 4, struct.pack("<16IHBB", *bits, len(levels), lv[start - 1], 0) + bytes(68))
    e.w32(m["ram"] + OFF_CAND, 1)
    before, n = stats(), len(frames)
    later(100)
    p14()
    assert stats()[0] == before[0] + 1, "type 4 not decoded"
    assert e.r16(m["ram"] + OFF_BASE) == 1 and e.r32(m["ram"] + OFF_BASE_MMSI) == 2350000
    assert len(frames) == n, "a shore station must not show"

    # interrupt cost, instructions per sample
    from unicorn import UC_HOOK_CODE
    count = [0]
    h = e.u.hook_add(UC_HOOK_CODE, lambda *a: count.__setitem__(0, count[0] + 1))
    feed([2048, 2100, 1990, 2060] * 50)
    e.u.hook_del(h)
    per = count[0] / 300
    assert per < 900, per

    # dual watch across a power cycle: stock saves store DW and DW_SAVED together, mod RAM is lost.
    # Every state a save can catch (including one preempting the pause/restore between its two
    # stores) must come back right on either side of the AIS channel
    rs = fw["radio_settings"]
    def boot(dw, saved, freq):
        e.write(m["ram"], b"\xA5" * m["ram_len"])
        later(1)
        e.w8(rs + 0x2D, dw)
        e.w8(rs + DW_SAVED, saved)
        for f in ("rx_freq_10hz", "rx_freq_a"):
            e.w32(fw[f], freq)
        posts.clear()
        p14()
        return e.r8(rs + 0x2D), e.r8(rs + DW_SAVED)
    for dw, saved in ((0, 1), (1, 1), (1, 0)):
        assert boot(dw, saved, 14565000) == (1, 0), ("not restored off AIS", dw, saved)
        assert boot(dw, saved, AIS_HZ) == (0, 1), ("not paused on AIS", dw, saved)
    assert boot(0, 0, 14565000) == (0, 0) and not posts, "dual watch switched off by hand came back"
    assert boot(0, 0, AIS_HZ) == (0, 0) and not posts
    assert boot(0, 0xFF, 14565000) == (0, 0), "a stray settings byte restored dual watch"
    return ("off-channel idle, TX blocked, chip profile, %d recorded bursts (%d repaired), popups, "
            "paint hooks, quiet update, dual watch over power cycles; ~%d instructions/sample" % (len(heard), nrep, per))
