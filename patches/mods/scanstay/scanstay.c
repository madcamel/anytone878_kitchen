/* scanstay: stopping a memory scan stays on the channel the scan was on.
 *
 * Stock scan_stop (memory mode) reloads the zone's channel at zone_pos_saved(zone, side), i.e. the channel
 * the scan started from, then sets zone_pos_x/scan_idx from it, loads and applies it. Its two calls to
 * zone_pos_saved (side A, side B) come here instead: while a memory scan is still running (scan_mode is
 * cleared only after the reload), the channel scan_rec_load would load for scan_idx is looked up in the
 * just-reloaded zone list, and its position is returned. Stock then does a normal channel change to it, so
 * zone_pos/scan_idx, chan_rec_save_current's target and the persisted position (settings_save_nand saves
 * scan_idx) all agree.
 *
 * A channel outside the current zone falls back to stock (the starting channel): keeping a record that is
 * not zone_chans[zone_pos] loaded would make chan_rec_save_current write it over the zone channel's NAND. */
#include "fw.h"

uint32_t scanstay_pos(uint32_t zone, uint32_t side)
{
    uint32_t pos = zone_pos_saved(zone, side);
    uint32_t i = scan_idx;
    if (scan_mode != 2 || i >= 50)
        return pos;                         /* not a memory scan, or slot 0x32 = the selected channel */
    uint16_t ch = scan_list[i];
    if (ch == 0xFFFF)
        return pos;
    volatile uint16_t *z = side ? zone_chans_b : zone_chans_a;
    for (uint32_t p = 0; p < 250; p++)
        if (z[p] == ch)
            return p;
    return pos;
}
