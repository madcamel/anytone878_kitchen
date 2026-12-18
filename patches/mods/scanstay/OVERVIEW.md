# scanstay mod — agent notes
- Stock `scan_stop` (memory, `radio_settings[0x21]` = 0; that flag is the FM broadcast receiver) per side:
  `zone_name_read`, `zone_chans_load` (both sides' zone lists from NAND), `zone_pos_saved(zone, side)`
  (NAND 0x2500100/0x2500300 + zone·2), `zone_pos_skip_empty`, → `zone_pos_a/b` and `scan_idx`, `chan_rec_load`,
  `scan_mode` = 0, apply. Hooks replace both `bl zone_pos_saved` (0x08065616 A, 0x08065686 B).
- `scanstay_pos` runs while `scan_mode` is still 2 and `scan_idx` is still the scan index: looks up
  `scan_list[scan_idx]` (what `scan_rec_load` loads; idx ≥ 50 incl. slot 0x32 = selected → stock) in the
  just-loaded zone list and returns its position. Stock does the rest, so zone_pos/scan_idx/record agree and
  `settings_save_nand` persists it (it saves `scan_idx` as the main side's position).
- **Out-of-zone channel → stock on purpose.** A loaded record that isn't `zone_chans[zone_pos]` gets written over
  the zone channel's NAND by `chan_rec_save_current` (menus/keys call it). Staying would need a zone switch
  (`zone_switch_apply` path) plus finding the zone: not done.
- With fastscan, a stop during a probe run lands on the channel being probed (the one the walking display
  shows), not the last one stock applied. A stop on a heard signal is during stock's dwell: no probing then.
- PTT during a memory scan doesn't call `scan_stop`: `ptt_press` → `scan_ptt_revert` switches on the list's
  Revert Channel (`scan_revert`, header +0xE). Codeplug tool: `tools/scanlist.py`.
