# fastscan mod — agent notes

Speeds up the stock memory scan and VFO scan by measuring channels with a fast RSSI probe and handing
stock only the ones that might hold a signal. Stock still does every real channel switch, the squelch,
tone/decode checks, dwell/resume, display and keys; the mod only changes *which* channel/frequency stock
applies next. RAM 256 B (`struct state`, layout asserted; host tools read it at fixed offsets) + 312 B
boot RAM (frequency cache, `struct cache`: zeroed every boot, so entries are channel+1 with 0 = empty).

## Stock scan (names in annotations)
- `task_p14_housekeeping` (10 ms) → `scan_tick` → `scan_mem_step` (mode 2) / `scan_vfo_step` (mode 1).
- Memory step: `ui_alert_close`, `scan_advance`, `scan_step_nop`, `scan_rec_load`, `sides_reload_freqs`,
  `chan_apply`, `chan_change_ui_post`, `scan_step_delay` (OSTimeDly 50 ms), `scan_dwell_reset`
  (`scan_dwell_10ms` = 4, or 0x14 if `radio_settings[0x21]`). ~210 ms/channel; the apply dominates.
- `scan_idx` (0x200003A4) is the scan index only while scanning; otherwise the main side's zone position.
  `scan_stop` writes it and loads `zone_chans[pos]`. Slot 0x32 = the selected channel (not in the list;
  absent when `scan_sel_in_list`).
- VFO step: every "next" path of `scan_vfo_step` calls `vfo_step(dir, 0)`: next frequency via
  `freq_step_wrap` inside `vfo_scan_lo..hi` when `vfo_scan_range_on`, else band-wide with jumps between
  the region tables (VHF 0x080A0D24/D6C, 220 0x080A0E44/E8C, UHF 0x080A0C04/C4C, 18 regions,
  `region_info[3]`); grid-aligned to band lo; `freq_10hz_to_bcd(f, cur_chan_rec)`, then the same apply.
  `vfo_zone_reload[2]` (0x20000CE4/5) set: `vfo_step` reloads the zone channel afterwards (left to stock).

## Hooks
- `scan_rec_load` sites in `scan_mem_step` (3) → `fastscan_load`: `probe_loop` advances `scan_idx` past
  quiet channels (stock `scan_idx_step` + `scan_idx_next_valid` under `OSSchedLock`), then loads the
  record **only if still scanning**: `scan_stop` can run (p10, key) during a probe sleep and leave
  `scan_idx` = zone position; loading `scan_list[pos]` there emptied `chan_rec_a` (Scan refused to start).
- `vfo_step` → `freq_10hz_to_bcd` (0x080171BA) → `fastscan_vfo(g1, rec)`: probes g1 onward, writes the
  first hot frequency (or the last quiet one on budget). Next frequency: `freq_step_wrap` in range mode;
  band-wide, ±step while inside the region limits, an edge ends the run (stock's next step jumps).
- `scan_dwell_reset` sites (3 memory, 1 VFO) → `fastscan_dwell`: after a budget/edge stop (`cold_apply`)
  dwell = 1 tick instead of 4.

## Probe (shared with the scope mod's method)
- Tune 0x29/0x2A + RX-bit toggle of 0x30; 12.5 kHz profile; fast AGC 0x33 = 0x44DD; 0x5A avg 2 (restored);
  0x49 = 0x3FFF mutes squelch bursts; band front end + tracking PWM; 15 ms settle; median of 3 `0x1B`.
- Rejections → UNSURE (stock applies normally): synth readback off, 0x33 sentinel changed (stock reloaded a
  profile: re-setup only if still scanning), floor unknown, out-of-lock band, priority slot.
- Floor: per band ring of 40 quiet readings, 30th percentile (min until 10). HOT = reading ≥ floor + margin.
- **Margin 6 dB is a measurement, not a guess:** the squelch is the chip's noise detector (0x3A bit 7),
  not the RSSI threshold; HackRF sweep (`sqsweep.py`): opens at +9 over the probe floor, shut at +7, so
  ≥ +6 goes to stock. Same on 70 cm (+6 shut, +9 open), though the same HackRF setting arrives ~5 dB
  stronger there (HackRF/antenna path, not the radio; hftest shifts its 70 cm levels). Calibrated at the owner's squelch level; a much lower level
  may open below +6. A non-monotonic sweep means off-air traffic on that channel: pick another.
- Budget 200 ms per stock step: keeps keys/display/p14 responsive; on expiry stock applies a quiet channel.
- Frequencies: per-index cache (51 entries, slot 50 = selected channel) of 4-byte `spiflash_read_span`
  reads (~9 ms each: other tasks evict its 2 KB page cache). Flushed after a 2 s gap or OSTime going back.

## Display
- Stock only redraws on its applies, so quiet stretches looked frozen on the last applied channels.
  Every `disp_ms` (100) of probing, while `backlight_lit`, `show()` fills `disp_f` / `disp_name` (name mode:
  one NAND read) and posts `chan_change_ui_post`. Painter hooks substitute them while `disp_on` and
  scanning: `fastscan_draw_name` at the two `ui_draw_text_centered(.., cur_chan_rec+0x23)` sites
  (0x0803E7BA, 0x0803EBC4), `fastscan_fmt_freq` at the two `freq_10hz_to_bcd(rx_freq_a, ..)` sites
  (0x0803E62A, 0x0803E236). `session_end` clears `disp_on`; stock's apply redraws the real channel.
- **Never write the radio's own state for display:** keys/menus call `chan_rec_save_current` (erases and
  rewrites that channel's NAND block from `cur_chan_rec`) and RF reads `rx_freq_a`, and either can run
  while a probe sleeps. A scribbled name could have been saved into another channel.

## Priority
- Stock `scan_advance` → `scan_advance_prio`: with priority on (`scan_prio_mode`), every other step jumps to
  the priority channel (saved position in 0x20000CA2), the next returns and advances skipping priority
  entries. fastscan hands priority indices back (UNSURE), so stock applies them: priority latency as stock,
  ~half the speedup. Known waste: the skip loop's plain `scan_idx_step` doesn't hop priority entries that
  are list members, so it stops on one and stock then visits it again. Not tested on hardware; neither is
  main = side B (code paths read the main side: `zone_chans_b`, `0x20000CE5`, painter hooks).

## Traps
- Mod RAM survives resets and reflashes: bump `MAGIC` on any struct change (`init` reinitialises).
- Never hold `OSSchedLock` across a pend.
- `keypad_scan` lives in the same p14 loop as `scan_tick`: anything that holds p14 inside the scan step must
  poll it (`poll_keys` between probes), or short key taps are lost. It posts released keys and waits for p10,
  so a `scan_stop` can run inside our loop: every loop re-checks `may_probe*()` after polling, and the VFO hook
  then leaves the record alone (stock `scan_stop` already saved it).
- Host polling the debug channel flat out (~1400 peeks/s) starves p14: sample ≥ 0.05 s apart.

## Testing
- The radio's own test channels (codeplug numbers + frequencies) live in git-ignored `work/fastscan.json`
  (`scantest.local`); never put them, or any local repeater, in code or comments.
- `mod.py` emulation runs the real `scan_mem_step` and `vfo_step` with the chip/NAND stubbed.
- `hftest.py --band 2m|70cm` (memory) and `vfotest.py` (VFO, 2 m range, uses the VFO/MR key): HackRF CW
  carriers above/below threshold vs stock. Judged: below-only = no stop; one above = stop exactly there.
  Live repeaters can stop both modes (a real signal, not a failure of the probe).
- `scantest.py --mode both --period 0.05`: off-air laps on real lists. `sqsweep.py`: threshold sweep.
