# scope mod — agent notes
On-radio spectrum waterfall. User guide: `docs/mods.md`, `docs/features.md`. General AT1846S facts (fast retune, front ends, tracking filter, bus semaphore, wedge/reset) are in the root `OVERVIEW.md` "RF path"; this file is what's specific to scanning.

## Structure
- Own uC/OS task, prio 15, created on first open (`OSTCBPrioTbl[15]` decides, so reset-safe); scans under `at1846_bus_sem`; p12 draws under `lcd_bus_sem`. screen_id 0x22 (the only one a mod may use).
- Entry = `key_fn_table[55]` ("Predicting", stock nop), re-installed by its hooks (the RAM table is rebuilt at boot).
- RAM 2832 B + 1152 B task stack in the boot-RAM slice (high-water 328 B) (`RAM_BOOT`, dead `AppTaskStart` stack; zeroed every boot, so the task is always recreated after a reset). A stock screen takeover runs `chan_apply` (~800 B worst case) on it; check high-water with `hwtest.py`.
- Waterfall history = WF_ROWS (32) full-width rows (one nibble per column, coarse speeds repeat each measurement), drawn 2 px tall. Fixed layout on purpose: a speed change needs no conversion and causes no visible jump.
- `gen` bump = new sweep. With `quick` set (open/zoom) it's a new view: history cleared, a QUICK (every 8th column) pass first that adds no row; `zoom()` pre-fills `cur[]` from the old view. Without `quick` it's a speed change: history untouched.
- Live spectrum: each step widens `sp_lo..sp_hi` and sets `D_COLS`; the renderer is posted every POST_EVERY steps and draws just those columns (`draw_cols`). p12 preempts the scan task, never the reverse, so p12 consumes the range without locking; a torn update loses at most a column until the next full spectrum draw.
- Exits (P1/Exit/tune/PTT) halt the task between measurements and restore in p10: `sides_reload_freqs` + `chan_apply` + `rf_cmd_post(1)`. A tune from channel mode runs stock `key_pf_vfo_mr` first and never writes a memory channel. A stock screen takeover makes the task restore itself.

## Chip setup on open
- Load `at1846_profile_analog` + `0x30[13:12]`=0 (a 25 kHz channel or a dual-watch peek's profile skews RSSI), `0x33`=0x44DD, averaging `0x5A[11:10]`=2.
- The stock `0x5A` value is saved once in `acquire`; `chip_setup` never re-reads it (it would capture the scope's own averaging).

## Scan timing (what works)
- Retune = `0x29/0x2A` + `0x30` RX bit off/on (`rf_rx_off`/`rf_rx_restart`). Each RX start resets RSSI/AGC fully, so post-restart settle sets the speed.
- **Analog AGC (`0x33`=0x4493) hunts:** floor reads ~+20 dB high and carriers −15 dB at 5 ms, a second excursion at 8–20 ms, a +15 dB carrier is still ~7 dB low at 27 ms.
- **`0x33` bit 6 (0x44DD, stock DMR-profile value; 0x44D3/D5 same) stops the hunting:** floor and strong carriers are true (±5 dB) from ~6 ms, a +15 dB carrier from ~13–15 ms. Contrast is unchanged. Any stock profile reload undoes it.
- Adaptive dwell: read at 7 ms; wait to 15 ms only if the reading is between raw floor+2 and +18 dB (only in-between readings can be a weak carrier still rising). Floor = 30th percentile of the last 40 raw readings (`fl_ring`, reset per view). Mean ~8 ms/measurement.
- Median of 3 `0x1B` reads (bus glitches read 0xE1/0xFF).
- **No settle gain from:** other `0x32`/`0x34` bits, the rest of the DMR set, `0x57`, `0x56`, `0x5A[7:0]`, `0x58[13]`, the 25 kHz profile (floor +11–14 dB for >30 ms). A flat page-1 AGC table breaks RSSI by 20–50 dB (RSSI is computed through it). `0x33`=0 kills RSSI; averaging 0 reads a constant floor. Early reads can't filter empty channels (floor high, carriers low: they converge).

## Trap: stock RF re-entry while scanning
task_p7 `rf_cmd_apply_lo` (posted by keys/popups/squelch machinery; event-driven) reloads a channel profile over the setup: slow AGC (`0x33` = 0x4495/0x4af/0x4d5 family, never 0x44DD) + channel `0x49`/`0x3A`/`0x32` → every reading jumps +20–30 dB and the floor tracker loses contrast for good.
Guard: `measure()` reads `0x33` inside the readback bus hold; anything but `AGC_33` = re-entry → re-run `chip_setup()`, drop that measurement, reset the raw floor ring. Never wipe the waterfall (re-entries recur; it would stay short forever).

## Testing
`hwtest.py` diffs radio state before/after on hardware (a session without a tune must leave the radio exactly as it was). `regprobe/` = register probe kit for settle-time experiments; measure live and dead channels, weak and strong carriers, against a slow (80 ms) reference.
