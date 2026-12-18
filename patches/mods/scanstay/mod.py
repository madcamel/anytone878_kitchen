"""scanstay: stopping a memory scan stays on the channel the scan was on (if it is in the current zone)
instead of going back to the channel the scan started from."""
import struct

NAME = "scanstay"
VERSION = 1
RAM = 0
SOURCES = ["scanstay.c"]
HOOKS = [
    dict(site=0x08065616, orig="c0f7d6fb", asm="bl {scanstay_pos}",
         why="scan_stop, side A: zone_pos_saved(radio_settings[0x1F], 0) -> position to reload"),
    dict(site=0x08065686, orig="c0f79efb", asm="bl {scanstay_pos}",
         why="scan_stop, side B: zone_pos_saved(radio_settings[0x20], 1)"),
]

SAVED = 5          # zone position the scan started from


def test(e, m, fw):
    rs = fw["radio_settings"]
    loaded = []
    e.stub(fw["zone_pos_saved"], lambda e: SAVED)
    e.stub(fw["chan_rec_load"], lambda e: loaded.append(e.arg(0) & 0xFFFF))
    e.stub(fw["side_vfo_mode_get"], lambda e: 0)                 # memory mode
    for a in ("zone_name_read", "zone_chans_load", "chan_apply", "chan_change_ui_post", "sides_reload_freqs",
              "app_event_post"):
        e.stub(fw[a], lambda e: None)
    e.stub(0x080627CE, lambda e: None)                           # scan_stop's common tail

    zone = [0xFFFF] * 250
    for p, ch in ((2, 300), (SAVED, 310), (7, 320), (9, 330)):
        zone[p] = ch
    e.write(fw["zone_chans_a"], struct.pack("<250H", *zone))
    e.write(fw["zone_chans_b"], struct.pack("<250H", *zone))
    e.write(fw["scan_list"], struct.pack("<50H", *([330, 999, 300] + [0xFFFF] * 47)))
    e.w8(rs + 0x21, 0)

    def stop(idx, side=0, mode=2, in_list=0):
        loaded.clear()
        e.w8(rs + 0x2C, side)
        e.w8(fw["scan_mode"], mode)
        e.w8(fw["scan_idx"], idx)
        e.w8(fw["scan_sel_in_list"], in_list)
        e.call(fw["scan_stop"])
        assert e.r8(fw["scan_mode"]) == 0
        pos = e.r8(fw["zone_pos_b" if side else "zone_pos_a"])
        assert e.r8(fw["scan_idx"]) == pos and loaded == [zone[pos]], (idx, side, pos, loaded)
        return pos

    assert stop(0) == 9, "list member in zone -> its position"
    assert stop(2) == 2
    assert stop(0, side=1) == 9, "side B uses zone_chans_b"
    assert stop(1) == SAVED, "channel not in the zone -> stock (start channel)"
    assert stop(0x32) == SAVED, "selected-channel slot -> stock"
    assert stop(3) == SAVED, "empty list entry -> stock"
    assert stop(0, mode=3) == SAVED, "other scan modes -> stock"
    return "stop on in-zone member -> stays (A and B); out-of-zone, slot 0x32, empty, other modes -> stock"
