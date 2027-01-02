# RF path: AT1846S, tuning, band limits

**Registers and how to configure the chip: `docs/at1846s.md`.**

Reference for anything that tunes, measures RSSI or writes the RF chip. The traps that can break a radio
or a mod are repeated in the root `OVERVIEW.md`. Pins: `docs/pinout.md`; the scope's fast sweep:
`patches/mods/scope/OVERVIEW.md`.

- RX: AT1846S FM-demods → codec → SCT3258. The SCT3258 never sees RF/IF.
- **Synth:** one VCO ≈779–1145 MHz, ÷6/÷4/÷2 only, chip picks the divider itself. Lock: 129.85–~180, ~195–280, ~400–570 MHz. Nothing else tunes (brute-forcing page-0 regs never locked 125 MHz). `0x0F[7:6]` = read-only divider status.
- **Verify a tune** by lock `0x0D[15]`=1 *and* `0x29/0x2A` readback (= VCO ÷6, ×4424.6/kHz; RF = readback×6/divider; scale valid only with reg 05 = 8763, and only in receive: in transmit the readback fits no real frequency). VCO cal `0x13[8:0]` pinned at 1 or 511 = out of range. Unlocked = RF muted.
- `at1846_set_freq` arg is 10 Hz units; 0x29/0x2A = f_kHz×16. Band by BCD MHz byte: <0x20 VHF, 0x20–0x30 "220", ≥0x31 UHF.
- **Retune recipes:** stock = write `rx_freq_a` *and* `rx_freq_b`, `rf_freq_select_active()`, `rf_cmd_post(1)`, wait ~0.3 s (~175 ms; bypasses region clamp, so never key up). Fast (<2 ms lock) = `0x29/0x2A` then `0x30` RX bit off/on (`rf_rx_off`/`rf_rx_restart`); 29/2A alone never latches. Calling `at1846_set_freq` alone does nothing. A direct retune must also set the tracking filter (`rf_frontend_tune_from_tables`, else up to −25 dB) and the band's front end (reg `0x1F`: [9:8] VHF, [1:0] UHF, `11` on; `rf_*_frontend_set`; ~25 dB).
- **RSSI measurements:** analog AGC (`0x33`=0x4493) hunts for ~30 ms after RX start; `0x33` bit 6 (0x44DD) stops that. With it, both 25 kHz filter bits (`0x30`=0x7026) and `0x5A`[11:9]=2, RSSI is true 2 ms after RX start (12.5 kHz filters: ~6 ms; details `patches/mods/scope/OVERVIEW.md`). Take the median of 3 `0x1B` reads. Pause power save (`radio_settings[0x0B]`; it sleeps the front ends → uniform ~41 dB floor) and dual watch (`radio_settings[0x2D]`=0; it retunes over pokes and loads the other side's profile). Restore with `sides_reload_freqs` + `chan_apply`.
- **`_a`/`_b` = main/sub, not side A/B.** `rf_side` may sit on sub even after dual watch is off; `rf_freq_select_active` then loads `rx_freq_b`.
- **Chip access from the host must take `at1846_bus_sem`:** `call OSSemAccept(*0x20000C10)` (0x08096988, nonzero = got it) … `call OSSemPost` (0x08096C1C); never call `chan_apply`/`rf_cmd_post` while holding it. Unlocked access collides with p7 (0xFFFF reads, wrong freq) and can land in the page-1 window (`0x7F`=1) → corrupt AGC table until chip reset. Page check: page-0 `0x1F` never reads 0x1846, unused page-1 regs do.
- **Register space** (`tools/at1846_survey.py`, read-only): only `0x7F` bit 0 is decoded, so there are two pages: page 0 and a page 1 with 30 registers (0x00–0x1D). Unmapped addresses, and `0x7F` itself, read 0x1846. No hidden page on any single `0x7F` bit and no register that reads like a memory port; in RX only 0x1B/0x1D/0x20/0x22/0x3B move. No sign of firmware: treat the chip as fixed logic (0x70/0x78/0x7B not examined, a multi-bit unlock key not excluded).
- **Register traps:** reading 0x70/0x78/0x7B wedges RX. 0x1E, 0x2C, 0x7A, 0x20–0x23, 0x3B are chip state: never write back a snapshot, restore only what you changed + stock retune. 0x10/0x14/0x27 are PLL controls (touching them wedges the synth). Soft mute 0x47 survives stock retunes.
- **Wedge reset (no power cycle):** `call at1846_reset_wait_id` (0x0805E870) → `call at1846_init_regs` (0x0805E8CE) → `rf_cmd_post(1)`; verify lock + readback at 146/440. Rerunning the cal sequence or init alone doesn't fix it.
- **RF command task:** `rf_cmd_post(u8)` 0x08061772 → mailbox → p7. Below 0x0E `rf_cmd_apply_lo`, from 0x0E `rf_cmd_apply_hi` (TX). Table at the end. Every RX re-entry reloads the channel profile and undoes custom chip setup: mods re-apply it by wrapping `rf_cmd_apply_lo`'s call in p7 or detect it by reading back a reg.
- Profiles: `at1846_load_mode_profile` 0x0805EC4C → analog/DMR, `_25k` twins by `chan_is_analog_25k`; each ends with the page-1 AGC table. Reg 0x30: [13:12] bandwidth, |0x20 RX, |0x40 TX.
- **Frequency path:** RAM channel records `chan_rec_a` 0x200049B8 / `_b` 0x20004A38 (0x80 B codeplug format; VFO = channels 4000/4001). `sides_reload_freqs` → `rx/tx_freq_a/b` (via `freq_clamp_to_region`; `tx_freq_a` includes repeater offset) → `rf_freq_select_active`. **RAM-only retune (no NAND wear):** BCD into `cur_chan_rec`+0, `sides_reload_freqs()`, `chan_apply()`, `app_event_post(0x7FFFFFFF)`; only in standby, not TX, side in VFO mode.
- **RF calibration** is in NAND at 0x2F60000 (A/B; layout in `docs/nand.md`). TX power DAC = per-level reference + table[f] − table[mid-band] (`tx_power_cal_lookup`). A missing signature at 0x2FE0000 makes `nand_first_boot_init` overwrite it with generic defaults, and **every knob step in factory test mode saves it at once** (`docs/factory_test.md`): keep a dump.
- **Transmit power DAC values are small:** `apc_dac_write` takes 0–255 (12-bit DAC = value × 16; larger values wrap). Read the calibrated
  values first (`cal_tx_power_vhf`, low to turbo; turbo is under 100): a few hundred is far beyond full power. The chip transmitting
  with PC4/PE6 low puts out nothing a receiver next to the radio can hear. Setting PC4, PE6 and the DAC by hand didn't either (why: ?).
- **Band limits:** `freq_clamp_to_region` 0x080166F6 + 6 validators share 18-region tables (region idx = factory block byte 3, 0x2000A33C+3; RX tables 0x080A0C04…, TX at +0x90). Patched region 1 = 131–178 / 200–286 / 393–572 MHz (chip lock range minus margin; wider is pointless). Stock calibration lookups had no range guards (14 sites, all clamped by the patch): **any new band change must keep them clamped**. **The 220 rows only count in region 14**
  (`region == 14` tests before every use); mod `band220` removes the tests for receive.

## RF commands (`rf_cmd_post`)

| Code | Does |
|---|---|
| 1 | full retune and return to receive |
| 2 | load the channel profile only |
| 3 | fast retune: frequency, profile, receive, front ends; no subaudio or audio setup |
| 4 | channel change: like 1 with a shorter settling time |
| 5 | end of transmit, back to receive; restarts the scan hold timer |
| 6 | the same after the tone burst key |
| 8 | set up CTCSS/DCS detection again |
| 9 | PTT released: send the end signalling (DTMF, 5-tone) if the channel wants it, then 0x0A |
| 0x0A | squelch tail: CTCSS phase shift or tail tone; `tx_tail_timer_step` posts 5 when it is over |
| 0x0B | squelch tail for APRS |
| 0x0C | broadcast FM receiver on/off |
| **0x0E** | **transmit** |
| **0x0F** | **transmit** without start signalling (tone burst) |
| 0x10 | tone burst on/off during transmit |
| 0x11 | send signalling during transmit |
| **0x12** | **transmit** and send signalling (DTMF, 5-tone, 2-tone) |
| **0x13** | **transmit** a reply to received signalling (stun, kill, wake) |
| **0x14, 0x15, 0x16** | **transmit** an APRS beacon, message, acknowledgement |

The code has no special handling for 7 and 0x0D. The code being run is in `rf_cmd_cur`.
