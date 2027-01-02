# scope mod: agent notes
Signal finder with spectrum, peaks and waterfall. User guide: `docs/features.md`. General AT1846S facts (fast retune, front ends, tracking filter, bus semaphore, wedge/reset): `docs/rf.md`.

## Structure
- Own uC/OS task, prio 15, created on first open (`OSTCBPrioTbl[15]` decides, so reset-safe); sweeps under `at1846_bus_sem`; p12 draws under `lcd_bus_sem`. screen_id 0x22 (the only one a mod may use). p12 and p10 preempt the scan task, never the reverse: it re-checks `gen` after every measurement, and p12 consumes the redraw range without locking.
- Entry = `key_fn_table[55]` ("Predicting", stock nop), re-installed by its hooks (the RAM table is rebuilt at boot).
- RAM: `struct state`; mod RAM survives resets, so bump MAGIC on any layout change. Offsets the host tools use are pinned by `_Static_assert` and repeated in `mod.py`. Boot-RAM slice (`struct boot`): the peak trace, above it the 768 B task stack (high-water 272; a stock screen takeover runs `chan_apply` on it), so an overflow would hit the trace first, not stock data.
- The signal list is the core: it holds frequencies, so zoom, range changes and closing don't touch it. The count, the list page and Menu go by the view (`in_view`), so zoomed in they never leave it; the rest waits for zooming out. A waterfall row stores its own view (`vs`, `vn`, band) and is redrawn to scale; grey = not covered.
- Exits halt the task between measurements and restore in p10: `sides_reload_freqs` + `chan_apply` + `rf_cmd_post(1)`. A tune from channel mode runs stock `key_pf_vfo_mr` first and never writes a memory channel. A stock screen takeover makes the task restore itself.

- `battery_monitor_step` (volume knob, battery check) stops at `screen_id` >= 0x21; a byte patch makes that 0x21 only. Stock popups aren't painted over the scope; the volume one (`popup_id` 1) is shown in the bottom line instead.
- Text: `lcd_text_centered` draws a line wider than 160 px 12 px lower: under the next row, or in the last one past the edge as pixel noise. `text` skips those, and the test measures every text with the stock font. A line is drawn only when its hash (`shown[]`) changes, over the old one: glyphs are opaque, and blanking first flickers.

## Exclusive by design
- Refuses to open while `ais` receives (`tim6_audio_mode` 6) or `tnc` mode is on (`radio_settings[0x54]` bit 0, only if the mod is in the image: the byte outlives it). Both also save and restore dual watch, and listening changes `rx_freq_a`, which ais reads as leaving its channel: interleaved, dual watch stays off for good. Don't try to make them coexist.
- PTT is swallowed while open. Stock APRS beacons can still key: `tune`, `read_rssi` and `chip_setup` re-check `rf_tx_active` once they hold the bus (p7 sets it inside its own hold), and the sweep waits while `aprs_tx_on`.

## Measuring
- Retune = `0x29/0x2A` + `0x30` RX bit off/on; each RX start resets RSSI/AGC, so settling sets the speed.
- **2.0 ms** needs all of: 12.5 kHz analog profile, then `0x30`=0x7026 (both 25 kHz bits), `0x33`=0x44DD, `0x5A`[11:9]=2. Traps: bit 12 alone is ~3 kHz off centre; 1.5 ms misses weak carriers 5-7 kHz off; 1.0 ms misses weak ones everywhere. Analog AGC (0x4493) hunts for ~30 ms.
- The filter hears about +-8 kHz, hence 12.5 kHz steps without gaps. Response in `mod.py` `response()`.
- 2.56 ms per step in practice: 0.31 bus traffic, 0.19 other tasks running when a reading is due, 0.03 the yield. Drawing costs 0.06. The next step settles while this one is processed. Views over 400 steps add ~11% for revisits and rechecks.
- `0x5A` is saved once in `acquire`; `chip_setup` never re-reads it (it would capture the scope's own averaging). Median of 3 `0x1B` reads (bus glitches read 0xE1/0xFF).

## Finding signals
- The floor a pass starts from (`fl0`) is taken at step `FL_AT`, not 0: several ranges start on a spur (450.000), which raised it by 1/8 dB every pass until the bottom of the range was blind.
- The noise floor is a running median (1/8 dB per reading) along the sweep, because it differs by ~10 dB across VHF. A single band-wide floor hides weak signals in one part and invents them in another.
- p12's stack is 512 B (`p12_stk`; below it stock's talker alias buffer) and stock's text drawing takes 140 of it: every page part keeps its own frame (`OWN_FRAME`), or the compiler merges them all into `scope_render`. The test checks the depth.
- Anything raised for `WIDE` steps (150 kHz) is another floor, not signals (`wide`): a 6 MHz TV channel otherwise fills the list with false signals at ~50 ms each while the median climbs, and leaves the sweep deaf for 2-3 MHz behind it. The picture is drawn over `base`, the floor around it, so it shows as a block; a view that lies entirely inside one has no such floor and looks empty.
- A listing costs ~50 ms (recheck, centring), so a band with more signals than `NHITS` must not evict: what was heard in the last two passes keeps its place, except the weakest against a clearly stronger one; signals outside the view go first (`slot`, asked before the slow readings). `full` puts "zoom in" on the bottom line.
- Hit = local maximum at least HOT over the floor, confirmed at once by a slower second reading, then centred by comparing the filter's edges at +-7.5 kHz. A good part of single 8-10 dB readings are gone on the recheck, so never list without it.
- "Heard" counts up only when the signal was found silent (`on` = 0) and `last` is old. `last` alone also ages when nothing looked: long passes, ignored signals.
- Hot readings also check the synthesizer readback: off frequency = dropped.

## Trap: stock RF re-entry while scanning
task_p7 `rf_cmd_apply_lo` (keys, popups, squelch machinery) reloads a channel profile over the setup and every reading jumps 20-30 dB. `rf_pll_lock_watchdog` (p14, every 100 ms) does it by itself when it looks while the synthesizer settles. Guard: `disturbed()` with each RSSI; then run `chip_setup` again, repeat the step. `0x33` alone is not enough: the stock DMR profiles below 300 MHz hold `AGC_33` too, and the reload leaves the other band's front end on, so a UHF sweep went deaf for good. Never wipe the picture for it: re-entries recur.

## Zooming
Zooming in drops the levels and rebuilds the peak trace from the listed signals: stretched old columns would stand there as slabs for the 30 s the peaks are held. The waterfall is kept, redrawn to scale.

## Zoomed out
A column is up to 1.1 MHz wide, so the knob and # take the signal in the cursor's column (`hit_in_col`: on the air first, then the strongest), not the column's own frequency.

## Listening
- The squelch opens within about +-5 kHz only, and of the 5 kHz channels on 2 m four in five lie 2.5 or 5 kHz beside the 12.5 kHz sweep grid. So # starts at the hit's measured centre, and the knob moves 2.5 kHz per click, stopping at listed signals. A spin is held 250 ms at the first one only (`t0`), then runs past the rest until the knob pauses: a hold at each makes busy bands crawl.
- Knob clicks only move the synthesizer (`retune`): `chan_apply` closes the audio for 100-150 ms each time, this for about 60.
- `cur_chan_rec` points at a private copy (in `cur[]`, unused meanwhile), so the real record is never written: narrow, simplex, no tones, type 2 ("mixed"), either slot. Its APRS-receive bit (0x21 bit 5) must be off too: with the channel's APRS mute option `rx_audio_route_update` keeps the speaker shut. The same bit makes `aprs_rx_frame_byte` drop the APRS board's packets (UVII), whose popup would close the scope; while sweeping the closed squelch does (`ana_rx_audio_open`). `rx_freq_a` = `rx_freq_b` = the frequency.
- Going back to the sweep must run `chan_apply` + `rf_cmd_post(1)`: otherwise the DMR baseband, left in analog, reports a phantom call on a digital channel and the stock call screen (9) closes the scope.

## FM or DMR (`follow`, every 50 ms)
- With a type 2 channel the baseband finds out by itself which it is; FM audio then opens up to about 1.2 s later than on an analog channel. The noise reading can't tell: strong DMR reads 28-34, like FM.
- DMR shows as `sct_ev_slot_found` (timing) and `sct_ev_dmr_cc` (colour code received). Stock drops frames whose colour code isn't `dmr_cc_rx`, so the received one is copied there. The first 6 looks clear both: reports of the previous frequency still come in.
- Any talkgroup: the two places that read the Digi Monitor setting get 2 while listening (`scope_digi_monitor`); the setting isn't touched.
- Stock's call screen would close the scope: `scope_call_screen` makes it treat ours like screen 0x0B, where it stays away.
- The baseband link answers some calls by itself: `scope_tx_allowed` refuses every transmit request (`sct_link_request` type 2) while listening.
- The call (`struct heard`) lies behind the record in `cur[]`. With a colour code on line 1 there is no room for the level; a line that is too wide isn't drawn at all.

## P2 while listening: into VFO A (`keep`)
- Selects side A and VFO mode with stock's key functions, which need the standby screen and no popup and, with the broadcast FM radio on, do something else: so the popup is closed and the FM radio switched off first. Where they still refuse, nothing is written. `vfo_zone_reload` (set by stock's repeater search) makes `chan_rec_save_current` do nothing: cleared before the save.
- Type: what was heard; nothing heard = mixed; AIS channels always analog for the `ais` mod.
- Digi Monitor is one setting for the whole radio, so it isn't touched. The record's last 4 bytes (0x7C, unused by stock, 0 in every channel, saved with it) hold the frequency in disguise unless FM was heard. `scope_digi_monitor` answers 2 while the radio receives on side A in VFO mode and the two match; any other frequency, channel or side gets the setting. It works without the scope having been opened since power-on. Until the VFO leaves the frequency, switching Digi Monitor off has no effect there.
- `rx_freq_a` is the selected side's frequency, not side A's.

## Nothing borrowed gets saved
The mod RAM survives a restart: every check goes through `live()` (the task exists), or leftovers of a session would act on the stock radio. Stock may save at any time. While the scope is open dual watch and power save are 0 in `radio_settings`: `scope_settings_write` puts the user's values into the page on its way to the flash. `chan_rec_save_current` would write the private record into the user's channel or VFO: `scope_chan_save` skips it. Switching off saves neither. Whatever else the scope changes must stay out of `radio_settings` or be added there.

## Squelch while listening
Stock's narrow noise threshold (`0x48`, opens < 43 at level 3) keeps strong digital signals silent: in the 12.5 kHz filter they read noise 46-53, empty channels 59-61, FM 26-34. `loosen_squelch` uses stock's 25 kHz formula, capped at 56/53.

## Left alone
`acquire` turns power save off, so after `IDLE_S` without a key, knob or volume turn the scan task closes the scope through `ST_STOP`. An open squelch while listening counts as use.

## Testing
- `mod.py` test: emulated chip with carriers, noise and filter response. `D878_SCOPE_SHOTS=dir` saves its screens.
- `hwtest.py`: radio state before/after a full session (must be identical), stock takeover, stack high-water. `scopeview.py`: drive it over USB, list signals, speed, redraw the screen from RAM. `bursttest.py`: HackRF bursts caught (transmits: owner's go-ahead).
- `keeptest.py`: P2 with a HackRF call, Digi Monitor off, a restart, from side B / a memory channel; puts VFO A and the settings back (transmits: owner's go-ahead).
- `dmrhack.py`: DMR calls from a HackRF (`tools/kit/dmr.py` makes them), handheld and repeater, checks colour code, slot, IDs, audio (transmits: owner's go-ahead). `dmrtest.py`: the same on real signals, receive only; `--save` forces stock's saves while listening, restarts the radio and compares its settings. Use the HackRF for timing: repeaters come and go.
- Reference: 0.5 s bursts 8 of 8 and 0.2 s 5 of 8 in the 5.9 MHz view. Don't poll the radio hard: the USB task preempts the sweep and `follow`, which then seems to miss DMR.
- `regprobe/`: register probe kit for settle-time experiments; measure live and dead channels, weak and strong carriers, against a slow (80 ms) reference.
