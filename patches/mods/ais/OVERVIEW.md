# ais mod — agent notes
AIS receive (ships only) shown through the stock APRS UI. User guide: `docs/features.md`. Reference decoder `tools/aisrx.py` uses the same integer arithmetic; `vectors.json` = off-air bursts for the build test.

## Activation and structure
- Active when `rx_freq_10hz` is 161.975/162.025 (or `test_freq`, poked by the host) and `screen_id` != 0x22 (scope).
- Chip setup: wrapper on `task_p7_rf_cmd`'s `rf_cmd_apply_lo` call (0x08061730) re-applies it right after every stock profile load, **inside p7's `at1846_bus_sem` hold**, so it must not pend the semaphore. p14 keeps a 100 ms backstop check (0x30/0x33/0x58) and rewrites the tracking-filter PWM.
- Everything else hangs off the p14 hook: claims TIM6 (mode 6, 38.4 kHz; APRS is mode 5, so `tnc`/`aprs_rx` chain and get no samples while on AIS), pauses dual watch and power save.
- Dual-watch pause flag is `radio_settings[0x3D]` (=1), not mod RAM: any stock `settings_save_nand` stores it together with 0x2D, so a power cycle while paused still restores (a RAM flag would be lost while 0x2D=0 persists). Store order is the invariant: flag before clearing 0x2D, 0x2D before clearing flag, so a preempting save never catches "off, not paused". Restore is RAM-only; NAND keeps restoring at each boot until a stock save. Never call `settings_save_nand` from p14: unlocked shared `nand_page_buf` vs UI-task saves.
- Frames become an APRS position (`!lat/lonS crs/spd MMSI... name`, call = last 6 MMSI digits, dst APAIS) handed to the stock parser (which also writes the NAND inbox). A ship must be heard twice (≥100 ms apart); popup when new or newly named, quiet re-save after 10 min (hook on `aprs_rx_show`). Paint hooks on `paint_screen_0c` match the record by `aprs_rec_call`.
- Type 4 (shore stations) is counted, never shown: a free live test signal near any coast.
- "AIS" label: wrapper on the one call of `paint_standby` (not tnc's hook site); clears before the stock paint so "TNC" can return.
- **TX blocked by mode, never by TX frequency** (a repeater offset moves TX off the AIS channel): checks `rx_freq_a`/`rx_freq_10hz` (sub PTT also `rx_freq_b`) via `ptt_forbidden*` hooks (stock refusal popup) + `rf_cmd_apply_hi` backstop.

## Performance
- ISR on the radio: mean ~590 cycles of 3125, max usually ~1600, seen 2100 (other interrupts included). **Keep all of it in RAM:** with only the filter loop there it averages 2100 and trips the overrun guard. Slow flash (above 256 KB) costs ~34 cycles per 8 bytes fetched, with ~32 bytes buffered (fitted): tight loops run fine, straight-line code ~12 cycles per instruction. Even with only the rare parts in flash (end of message, weak-bit list: −280 B) single interrupts reach 4200 cycles, over the 3125 budget. ISR, `unframe` and `crc16` live in `.ramtext` (no calls out of it; the build test breaks the flash original to prove the RAM copy runs). `repair` runs from flash and calls `unframe` there.
- The ISR stops TIM6 itself on sustained overrun (else the radio locks up).
- RAM 3424 B (16 ships, 3 bursts waiting shared by 4 phases, weak magnitudes /8). With `tnc` + `scope` it nearly fills the mod RAM pool.

## Host-visible RAM (offsets from the mod's RAM base)
+1152 ISR pointer; +1156 ISR max/overrun/tripped; +1576 u16 type-4 count; +1580 test_freq, last_time, frames, repaired, injected, dropped, max decode-pass cycles, bursts; +3396 last type-4 MMSI; +3400 `reapplied`; +3404 `agc_save`.

## Receive recipe (every part required)
- 25 kHz filter: 0x30[13:12]=11 + RX restart, 0x0A=43a0, 0x15=1f00.
- Stock DMR-profile AGC (analog AGC fades audio in over ~8 ms and eats the preamble); 0x58=0x80E5.
- 0x40=0x0031: bit 0 keeps the audio below 300 Hz, where GMSK has much of its energy. Stock writes 0x30 on analog channels and 0x31 on digital ones, so the mod must pin it.
- 33-tap equalizer (`tools/ais_eq25k.json`): a plain slicer decodes nothing, and clean synthetic GMSK doesn't pass without it either. **It fits one chip setup only:** weights trained for the other 0x40 value decode nothing. After changing anything that alters the audio, retrain, compare live and re-record the build test's bursts with `eqlab.py` (`record`, `fit`, `live`, `vectors`; in this directory).
- Low cut off + retrained, against 0x40=30 with its own weights (HackRF, 120 bursts each, +-600 Hz carrier error): 32% against 0% decoded at the weakest level tried, 88/65 a little above it, 96/69 strong.
- A deframer per sample phase; CRC repair of ≤2 weak levels behind a quality gate ((mean|a|)²/mean a² ≥ 195/256). Without the gate repair starves real bursts.
- No effect: 0x3A, 0x62.

## Sensitivity
- AIS mode pins the page-1 AGC table at max gain (0x00–0x0F = 0x3F44, 0x12 = E0EB, the stock wide-digital table) and, on 161.975/162.025 only, the filter PWM at 3600 (table gives ~3000, ~3 dB off peak). Stock profiles rewrite filter + page-1 0x07–0x12 on any load; the mod saves 0x00–0x06 on entry and writes them back on the first profile load outside AIS mode. S-meter reads high in AIS mode.
- Trade-off: no AGC gain reduction → very strong bursts overload. A blended table (stock low-gain steps, max high-gain steps) would fix both ends.
- Ceiling: well short of an RTL-SDR. FM discriminator audio needs ~12–15 dB quieting for GMSK (IQ decoders work at ~6 dB SNR), and only one channel is heard.
- Measure sensitivity changes on a real antenna with a continuous signal: 7–15 kHz PC0 noise on an empty channel minus on the signal (`nfcmp.py`, in this directory), then real AIS (`liveab.py`, `soak.py`).
- Soft mute 0x47 isn't rewritten by stock retunes: restore it by hand after experiments.

## Gotchas
- **Test ships end up in the owner's APRS inbox** (NAND) when the mod runs on the test frequency: send type 4 reports (counted, never shown), or zero the mod's `wq` (RAM base + 1168) while they are on the air. `aistx.py`'s ships are stored.
- **Don't poll the radio during reception:** chip-register reads over the debug channel in a loop drop decodes to zero. Read the mod's counters after the transmission.
- Test tools: `tools/aistx.py` (HackRF ships on 145.650; refuses the AIS channels; transmits only with `--send`; `--error` trims the HackRF's offset), `tools/aiscap.py` (PC0 snapshots), `patches/mods/ais/bench/aisprobe.py`/`aissweep.py` (register sweeps; these transmit). Host scripts touch the chip only inside `aiscap.Cap.bus()`.
- PTT refusal verified only in emulation.
