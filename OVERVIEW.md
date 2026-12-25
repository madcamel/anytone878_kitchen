# AnyTone AT-D878UV / D878UVII firmware RE — overview for agents

Harness for reverse engineering and modifying the AT-D878UV (and UVII) V4.00 firmware: scripted Ghidra project, patch builders with emulation tests, a USB tool that flashes, dumps and live-debugs the radio. Each mod has its own `patches/mods/<name>/OVERVIEW.md`; read it before touching that mod.

## Rules for this file
- After changes, revise it to match how things work *now*: fix what's wrong, add non-obvious traps, delete what's obsolete. Not a changelog: no dates, no stories, no tallies.
- Dense, for an LLM. Only (1) cold bootstrap and (2) gotchas, what works and what doesn't. ~150 lines; cut before extending. Mod-specific detail goes in that mod's OVERVIEW.md.
- **Name as you go, including during mod work:** whenever you work out what a function or RAM global is, name it on the spot. Functions: `tools/ren.py` (stdin "addr name") then `tools/names_snapshot.py` (→ `names.txt` + `functions.txt`). Globals: `tools/glob.py ADDR NAME [TYPE] [comment]` (applies live and upserts `globals.txt`; `glob.py --apply` re-applies the whole file). Then use the name everywhere (OVERVIEW, docs, `fw.h`, tool comments) instead of `FUN_`/`DAT_`/raw addresses. A mod can only call what's named.
- **High confidence only:** name it when the decompile or a live test shows what it does, not from a guess based on one call site; a wrong name misleads every later reader worse than `FUN_xxxx`. Unsure → leave it, or note the hypothesis in `comments.txt` (`ExportComments.java`).
- **Commit mapping work regularly:** `annotations/names.txt`, `functions.txt`, `globals.txt`, `comments.txt` go into git as you go, not at the end of a session. They're the only shared record; the Ghidra project is local and rebuildable.
- Run `scripts/selftest.sh` before calling work done.

## Status
- ~700/3100 functions named, ~60 RAM globals. Mapped: hardware, RTOS, tasks/timers, RF command path, band limits, menu/UI, PC link, SCT3258 protocol.
- On hardware: band-unlock r1 (UV + UVII; `docs/patch.md`), debug channel (peek/poke/call/key over USB in normal operation), self-flash, mods `aprs_rx`, `tnc` (digipeats heard back), `scope`, `knobmenu`, `ais` (real ships, HackRF, shore stations; below RTL-SDR sensitivity), `fastscan` (memory + VFO scan; HackRF ground truth vs stock), `scanstay`.
- **Doesn't work:** AM receive (AT1846S is FM-only, no I/Q; SCT3258 I/Q mode needs Sicomm's own RF chip). 100–129.8 MHz and >570 MHz (no VCO divider for them).
- **Other digital modes** (`docs/sct3258/INTERFACE.md`): the SCT3258 (`V2.01.05NJ`) rejects NXDN/DCR/dPMR mode packets (`17 06`; `tools/sctprobe.py`; an accepted field 0x77 proves nothing, TYPE is ignored there). RX route = MCU demod on PC0 + `VOCODER_IO_SET` 8 + 36-byte `CHAN_D` into its AMBE+2 decoder, as stock recording playback does (`sct_voice_io_start`). No IMBE. 4FSK TX via PB9 untested (needs response to a few tens of Hz). Don't boot loader variants 2/3 (unknown, may write chip flash).
- **SCT3258 firmware RE** (`docs/sct3258/`): full framework. The baseband DSP is a **ZSP400 "G1"** core (16-bit words, separate code/data memories; *not* the public "Nano"/G5 Ghidra module). `ghidra_zsp/` = a repo-loaded SLEIGH module; `scripts/sct bootstrap` unpacks the vendor `.hex` and builds a Ghidra project (~25 s, ~99% of code in functions); `scripts/sct PROG start|TOOL…` serves it on :8082 and runs the shared tools (5 programs: `main` DMR app, `voc`/`fac` overlays loaded, `alt` dPMR, `boot` loader). The image is stored scrambled per word; unpacked by `tools/sct_fwunpack.py`. Annotations in `annotations/sct3258/<prog>/`. Architecture: **no RTOS** — `crt0 0800`→`main 0834`→forever `sched_run_one_task`(1e2a, 32-slot `task_table` d3022)+`poll_host_events`(1390); one audio ISR (02de) at 24 kHz/20 ms frames queues vocoder+modem tasks. Chip = **whole DMR modem** (symbols, sync, slots, all FEC/CRC, AMBE+2); MCU does L3 only.
- **SCT3258 custom-firmware levers / IMBE** (`docs/sct3258/`; full host interface in `docs/sct3258/INTERFACE.md`): **FID 3F = peek/poke of the chip's *data* memory from the MCU at runtime** (handlers `2d9c` write / `2dae` read, no bounds; both confirmed live on a D878UV, `tools/sct_peek.py`) — reaches filter taps, sync patterns, dibit rings, and the code-pointer tables (`task_table` d3022, field handlers d1658/d15d8), so you can retune the modem and call resident routines without flashing. **Calling a resident chip routine via a field handler is confirmed live** (`sct_peek.py --call-test`: unused FID 0x74's handler `d16C4` pointed at `2d9c`, then sending 0x74 pokes data memory); patching tables the modem is *actively* using mid-run is still untested. FID 3F itself can't write code memory, but **the running app can**: `ram_write_words` 2aaa (r4 dst, r5 src, r6 even count, stack flag 0) sets `%c15` bit 4, which sends its stores to code RAM; the overlay loader uses it. New DSP code (none run yet): add it from the MCU-supplied loader stub before it starts the app, or via 2aaa. **No cipher needed**: the boot loader `boot_record_pump` (fa00) accepts **plaintext program records** (record class `&0xfe == 0x80` is stored verbatim, verified `fa71`–`fa77`; only classes 0x88/0x8a/0x8c use the LFSR/DES at `fb48/fb9c`). Vocoder is **AMBE+2 only, no IMBE tables resident** (searched). IMBE seam: replace `ambe_params_decode` ad48 (fills the MBE param struct — see doc) and reuse `synth_10ms` 9054 + interpolation bc5c; needs new quantiser/V-UV/Hamming/144-bit framing code + ≈780 words of IMBE tables; 72-bit hand-off at `data:0009` too narrow for a 144-bit IMBE frame. Modem already runs P25's symbol rate; P25 RX needs new RX taps (d2f83, shared with TX) and sync words, framing is new code. **Room:** code RAM is full with the vocoder loaded; receive-only can reuse the encoder half `cd50`–`f7db` (10,892 words). The unused dPMR app is *flash* (6:8000, ~88 KB), not RAM: room to store a P25 app, bootable with loader variant 3. Free data RAM `d6aa2`–`d7383` (README "Memory budget").
- Next ideas: DMR data sniffer (copy `DIGC_DATA_FRAME` bursts to a RAM ring); flat discriminator audio (AT1846S reg 0x58 bypasses); emulator for UI patch testing.
- Unknowns: RF cmd codes 4/5/6/8–0x0C/0x10/0x11/0x14–0x16; ops behind `sct_query`/`sct_command`; I2C device 0x3A; ADC PC2; full codeplug layout (partial: `docs/ref/anytone-flash-tools`); USB device lib names; AT1846S 280–400 MHz; where the menu highlight is held.
- UVII: same codebase; builds/flashes/debugs from the UV annotations via `patches/model.py` (section below). Not in Ghidra; untested on UVII hardware beyond band-unlock r1.

## Quick start
1. Fresh checkout, firmware, baseline builds, Ghidra bootstrap: `CLAUDE.md` "Bootstrapping". Instead of `bootstrap.sh`, a collaborator's project can be imported with `scripts/project_pack.sh import x.gzf` (a `.gzf` contains firmware: private hand-off only). Firmware hashes: `tools/hcfg.py MODELS`.
2. `scripts/ghidractl start|stop|status` → harness API :8081 (endpoints in `scripts/ghidra_serve.py`); optional GhidraMCP :8080.
3. Ghidra scripts need the project unlocked: `ghidractl stop` → `analyzeHeadless work/ghidra d878 -process D878UV_V4.00.bin -noanalysis -scriptPath ghidra_scripts -postScript X.java` → `ghidractl start`.
4. **Mapping loop (live, no restart):** `tools/trace.py X` (callers, callees, globals + decompiles) → `tools/xrefs.py [-w|-r|-c] X…` → name it (`ren.py` / `glob.py`, see Rules). Targets accept names or addresses. Fastest role guess: `fnprofile.py depth addr`. Other tools: `dec.py`/`decr.py` decompile, `disas.py`, `ramref.py` users of a global/field, `callsweep.py` calls with constant args, `sctfields.py`, `raminit.py` startup RAM image, `menumap.py`/`menuxref.py`, `dump.py`/`showrange.py` grep-able cache in `work/cache/`.
5. Radio: `tools/flash.py` (only flashing tool), `tools/radio.py` (dump, peek/poke/call, key, screen, mods), `scope.py`, `txaudio.py`, `kiss.py`.

## Layout
- `annotations/` names.txt, functions.txt (exact bodies), globals.txt, comments.txt. `ghidra_scripts/` bootstrap + utilities. `patches/` builders, `mods/`, `elflink.py`, `modemu.py`. `tools/hcfg.py` = paths/ports/hashes (env `D878_*`), `gh.py` = API client.
- `docs/ref/SCT3258/` is ours (committed). Rest of `docs/ref/` = third-party, git-ignored, `scripts/fetch_refs.sh`. Grep the `.txt` copies: `at1846s_*`, `rda1846*` (predecessor chip; names undocumented regs), `sct3258_*`, `bk1080_datasheet`, `st7735s_datasheet`; repos `uC-OS2/` (source names match), `stdperiph/` (ST StdPeriph 3.5), `anytone-flash-tools/` (`at-d878uv_memory.md` = codeplug map).
- Git-ignored: `firmware/`, `work/`, `out/` (builds, dumps with personal data), `vendor/`, `.venv/`.

## Ghidra / tooling traps
- **Use the harness API, not GhidraMCP, for decompiles:** MCP's backend ignores decompiler options and shows globals as `*PTR_x_08xxxxxx`.
- FLASH block must stay **r-x** and literal-pool pointers **constant** (SetupGlobals), or globals stop folding.
- **Missing functions:** analysis merges pointer-only code into the previous function. Table-only code (menu vtables, SCT setters) must be created *before* analysis finishes or its body stays fragmentary (bootstrap phase 1 does it; `CreateFunctionsAt.java table <addr> <stride> <ptroff> <n>`). Pointer-looking words ≥0x080A0000 are data. Zero xrefs ≠ dead (PendSV, task entries).
- String search mostly fails (strings via pointer tables): use menu tables, `fnprofile.py`, literal-pool scans (VA = file offset + 0x08004000).
- JVM overrides SIGTERM: `ghidra_serve.py` re-installs Python handlers. Hung stop: `kill -KILL -- -PGID`, then remove stale `work/ghidra/d878.lock*`. JPype: construct data types (`ByteDataType()`), static `.dataType` isn't reachable.
- Don't name tools after stdlib modules (`dis.py`, `profile.py` broke imports). Keystone: no `#` on branch targets, no numeric local labels. Capstone prints r9 as `sb`.

## Image and flash
- Raw Cortex-M4F image for GD32F303VG (1 MB flash, 96 KB SRAM; runs as STM32F103-XL clone), base **0x08004000**, SP 0x20015720, Reset 0x08004C90. Code < 0x080A0000, then strings/menu/init tables. No checksums anywhere (`.CDI`/`.spi` lengths are host-side only).
- **Never write 0x080F5800–0x080FFFFF:** the app rewrites it from SPI flash (`FUN_0807CE86`).
- **Free flash 0x080E7600–0x080F57FF** (holds stale old-firmware bytes, not 0xFF): the mod area. **Flash above 256 KB runs ~2.8× slower** (wait states): hot ISR code must be copied to RAM.
- Bootloader 0x08000000–0x08003FFF: update mode = PTT (PA10) + PF3 (PB2) at boot. Accepts any address 0x08004000–0x080FFFFF with per-2 KB-page read-modify-write, so images may extend past the stock end. Protocol: `UPDATE`, `02` identity, 40-byte `01` blocks, `18` flush; writer 0x080019B6 (ALIENTEK STMFLASH_Write), mode check `buttons_held` 0x080018A6. Boots the app if `[0x08004000]` looks like a RAM SP. **Never rewrite the bootloader** (failure needs SWD); self-flash makes it unnecessary.
- Patch space in dead StdPeriph code is used by the baseline only (band-unlock stubs 0x08007538–0x08007627, 0x08007B8C–0x08007C9F; debug hook 0x080065C8–0x0800671B; `dbg_fast` from 0x080078EC). **All new code goes in the mod area.** 0x08007B78–0x08007B8B is a live literal pool: never overwrite.
- New patch space must be proven dead *and* unreferenced: `bandunlock_sigs.unsafe_refs()` sweeps every halfword (dead functions often hold literal pools used by live neighbours; hits inside 32-bit instructions are false positives).

## Hardware (bit-banged GPIO unless noted)
| Device | Link | Key functions |
|---|---|---|
| AT1846S RF (ID 0x1846) | 3-wire PB3 SCLK / PB4 SDIO / PB5 SEN; 7-bit reg + 16-bit val, 0x80 = read | `at1846_write_reg` 0x0807A6FC, `at1846_read_reg` |
| SCT3258 DMR baseband + AMBE+2 | 8-bit HPI: data PD8–15, PD2 HCSN, PD3 HWRN, PD4 HRDN; 16-bit words MSB first | `hpi_write_byte/buf`, `hpi_read_byte` |
| Audio codec (TLV320AIC3204-like) | behind SCT3258; MCU writes it only via codec-bypass packets / `I2C_OPERATION` 0x6A | `sct_codec_write*` |
| GPS | ST USART2 (0x40004400), 9600 NMEA | `nmea_rx_char`, `gps_module_config` |
| BK1080 FM broadcast | I2C PB6/PB7, addr 0x20 | `fm_chip_init` |
| Unknown I2C 0x3A | reg-addressed; reg 0x10 polled | `i2c_0x3a_read_reg` |
| ST7735S LCD 128×160 | 8080: PE7–14 data, PB10 D/CX, PB11 RST, PB12 CS, PB13 WR | `lcd_init_st7735`, `lcd_draw_text` |
| SPI flash (GD) | CS PB8 | `spiflash_detect_id` |
| USB FS CDC | OUT EP3 64 B, IN EP 0x81 | `usb_cdc_rx_arm`, `usb_cdc_tx` |
| PA / RX filter | DAC ch1 = PA power (`apc_dac_write`); TIM3 CCR1 PWM = RX tracking filter (`frontend_tune_pwm_write`) | |
- **RX audio reaches the MCU:** ADC1 ch10 = PC0, pre-squelch, DMA-circular with PC1 battery + PC2 unknown into 0x20001048. TIM6_IRQHandler samples it for selective-call decoders (`tim6_audio_mode`: 1 tones, 2 = 9.02 kHz capture, 3 = zero-crossing; mods use 5 APRS, 6 AIS).
- **TIM6 has no persistent owner:** every RX re-entry (`sigdec_select_for_channel`) restarts or stops it, TX stops it (`rf_tx_active` 0x200001B1). Any TIM6 user must re-arm after retune/TX. Clock 120 MHz.
- **TX audio injection works** (`tools/txaudio.py`, `docs/tx_audio.md`): PB9 = TIM4 CH4 PWM DAC summed into TX audio; host paces TIM1 (unused) → DMA1 ch5 → `TIM4->CCR4` from a RAM ring at 0x20016000. Never pace with TIM6.

## Interrupts and RTOS
- **NVIC vs uC/OS:** critical sections set BASEPRI 0x20. USB (IRQ 20) and TIM6 run at **0x10**, unprotected: they must never call uC/OS (locks the radio). To wake a task from them, pend a spare IRQ at ≥0x20 and post from there (debug v2: IRQ 25 at 0x30). PendSV/SysTick 0xFF.
- ISR code stays integer-only (FPU context saving by the OS port unknown). FPU is single-precision; doubles are soft.
- Keil MDK: Reset → `SystemInit` → `__main` → `main` 0x08004626 (all HW init). StdPeriph 0x08004CD0–0x08007B28 (named by content; some vendor-modified; STM32 ISR names). uC/OS-II 0x08094768–0x080975A0 fully named: 200 Hz tick, 34 TCBs×0x54, no mutexes; `OSRunning` 0x2000130A. Keil runtime 0x0809C680+. USB lib ~0x08097688–0x0809C000 unnamed.
- A frozen OS = `OSTime` (0x20001328) and `OSCtxSwCtr` (0x200012E4) static while the debug channel still answers.

## Tasks
`AppTaskStart` (prio 30) creates all tasks then suspends. Mailbox tasks take 1-byte commands: those codes are the inter-task protocol.
| Prio | Entry | Role |
|---|---|---|
| 0 | `OSTmr_Task` | timers, 100 Hz: `tmr_10ms_soft_timers`, `tmr_10ms_dmr_cb` (posts flag group 0x20000DE8 0x18 → wakes p3 + p8) |
| 3 | `task_p3_usb_pc_link` | USB CDC PC link, flag 0x10 every 10 ms |
| 4 | `task_p4_bt_uart4` | BT/APRS daughterboard on UART4 (not fitted on most units); binary `7E len cmd payload sum EF` (`bt_send_frame`) + AT lines (`bt_send_at`; `+APRS:` = RX frames; response table 0x080B2E8C); `bt_board_probe` at boot sets `aprs_board_present` |
| 5 | `task_p5_gps` | NMEA |
| 6 | `task_p6_sig_encoder` | analog signalling TX: DTMF, 2/5-tone, AFSK (`sig_seq_step`); DTMF row/col tables 0x080A0744/0x080A0704; busy-waits with IRQs off |
| 7 | `task_p7_rf_cmd` | RF command executor (below) |
| 8 | `task_p8_dmr_bb` | DMR baseband: `dmr_bb_poll`, `dmr_rx_event_sm`, 40-entry SCT cmd queue |
| 9 | `task_p9_tone` | beeps |
| 10 | `task_p10_keys_ui` | keys: 0x18/0x19 → `ptt_press`/`ptt_release`, else `ui_key_handler` |
| 11 | `task_p11_event_handler` | generic notifier/popups (`evt_enqueue(code)`) |
| 12 | `task_p12_display` | `ui_render`, woken by `app_event_post` |
| 14 | `task_p14_housekeeping` | 10 ms: `keypad_scan`, ~25 jobs incl. `aprs_rx_frame_process` |

## RF path (AT1846S)
- RX: AT1846S FM-demods → codec → SCT3258. The SCT3258 never sees RF/IF. 25 undocumented regs written by stock are named in the RDA1846S register table.
- **Synth:** one VCO ≈779–1145 MHz, ÷6/÷4/÷2 only, chip picks the divider itself. Lock: 129.85–~180, ~195–280, ~400–570 MHz. Nothing else tunes (brute-forcing page-0 regs never locked 125 MHz). `0x0F[7:6]` = read-only divider status.
- **Verify a tune** by lock `0x0D[15]`=1 *and* `0x29/0x2A` readback (= VCO ÷6, ×4424.6/kHz; RF = readback×6/divider; scale valid only with reg 05 = 8763). VCO cal `0x13[8:0]` pinned at 1 or 511 = out of range. Unlocked = RF muted.
- `at1846_set_freq` arg is 10 Hz units; 0x29/0x2A = f_kHz×16. Band by BCD MHz byte: <0x20 VHF, 0x20–0x30 "220", ≥0x31 UHF.
- **Retune recipes:** stock = write `rx_freq_a` *and* `rx_freq_b`, `rf_freq_select_active()`, `rf_cmd_post(1)`, wait ~0.3 s (~175 ms; bypasses region clamp, so never key up). Fast (<2 ms lock) = `0x29/0x2A` then `0x30` RX bit off/on (`rf_rx_off`/`rf_rx_restart`); 29/2A alone never latches. Calling `at1846_set_freq` alone does nothing. A direct retune must also set the tracking filter (`rf_frontend_tune_from_tables`, else up to −25 dB) and the band's front end (reg `0x1F`: [9:8] VHF, [1:0] UHF, `11` on; `rf_*_frontend_set`; ~25 dB).
- **RSSI measurements:** analog AGC (`0x33`=0x4493) hunts for ~30 ms after RX start; `0x33` bit 6 (0x44DD) makes readings true from ~6 ms (details `patches/mods/scope/OVERVIEW.md`). Take the median of 3 `0x1B` reads. Pause power save (`radio_settings[0x0B]`; it sleeps the front ends → uniform ~41 dB floor) and dual watch (`radio_settings[0x2D]`=0; it retunes over pokes and loads the other side's profile). Restore with `sides_reload_freqs` + `chan_apply`.
- **`_a`/`_b` = main/sub, not side A/B.** `rf_side` may sit on sub even after dual watch is off; `rf_freq_select_active` then loads `rx_freq_b`.
- **Chip access from the host must take `at1846_bus_sem`:** `call OSSemAccept(*0x20000C10)` (0x08096988, nonzero = got it) … `call OSSemPost` (0x08096C1C); never call `chan_apply`/`rf_cmd_post` while holding it. Unlocked access collides with p7 (0xFFFF reads, wrong freq) and can land in the page-1 window (`0x7F`=1) → corrupt AGC table until chip reset. Page check: page-0 `0x1F` never reads 0x1846, unused page-1 regs do.
- **Register traps:** reading 0x70/0x78/0x7B wedges RX. 0x1E, 0x2C, 0x7A, 0x20–0x23, 0x3B are chip state: never write back a snapshot, restore only what you changed + stock retune. 0x10/0x14/0x27 are PLL controls (touching them wedges the synth). Soft mute 0x47 survives stock retunes.
- **Wedge reset (no power cycle):** `call at1846_reset_wait_id` (0x0805E870) → `call at1846_init_regs` (0x0805E8CE) → `rf_cmd_post(1)`; verify lock + readback at 146/440. Rerunning the cal sequence or init alone doesn't fix it.
- **RF command task:** `rf_cmd_post(u8)` 0x08061772 → mailbox. <0x0E → `rf_cmd_apply_lo` (RX re-entry: set_freq, profile, front ends; 1 = full, 2 = profile, 3 = fast). ≥0x0E → `rf_cmd_apply_hi` (TX; 0x0E key-up, 0x14–0x16 APRS). Every RX re-entry reloads the channel profile and undoes custom chip setup: mods re-apply it by wrapping `rf_cmd_apply_lo`'s call in p7 or detect it by reading back a reg.
- Profiles: `at1846_load_mode_profile` 0x0805EC4C → analog/DMR, `_25k` twins by `chan_is_analog_25k`; each ends with the page-1 AGC table. Reg 0x30: [13:12] bandwidth, |0x20 RX, |0x40 TX.
- **Frequency path:** RAM channel records `chan_rec_a` 0x200049B8 / `_b` 0x20004A38 (0x80 B codeplug format; VFO = channels 4000/4001). `sides_reload_freqs` → `rx/tx_freq_a/b` (via `freq_clamp_to_region`; `tx_freq_a` includes repeater offset) → `rf_freq_select_active`. **RAM-only retune (no NAND wear):** BCD into `cur_chan_rec`+0, `sides_reload_freqs()`, `chan_apply()`, `app_event_post(0x7FFFFFFF)`; only in standby, not TX, side in VFO mode.
- **Band limits:** `freq_clamp_to_region` 0x080166F6 + 6 validators share 18-region tables (region idx = factory block byte 3, 0x2000A33C+3; RX tables 0x080A0C04…, TX at +0x90). Patched region 1 = 131–178 / 200–286 / 393–572 MHz (chip lock range minus margin; wider is pointless). Stock calibration lookups had no range guards (14 sites, all clamped by the patch): **any new band change must keep them clamped**.

## PC link and debug channel (`docs/pc_link.md`, `docs/debug_channel.md`)
- USB CDC `/dev/ttyACM0` (28e9:018a; bootloader enumerates identically). `pc_cmd_dispatch` 0x0807FC2E. `R` + BE32 addr + len reads SPI NAND through the A/B bank select (logical view). `W` writes ≥0x800000 only; `H` writes the factory block 0x2FA0000 (region byte at +3, RF tag at +0x120). `END` reboots.
- **Debug channel v2** (baseline in every image): `D0` peek / `D1` poke / `D2` call, served even during TX, ~1800 req/s. USB IRQ → pends IRQ 25 → posts p3. `radio.py peek/poke/call` (calls run in the USB task: OS calls are legal there).
- `radio.py key` injects keys (0x0D Menu, 0x0E Exit, 0x0F/0x10 Up/Down, 0x11/0x12 knob, 0x13/0x14 P1/P2, 0x15–0x17 PF1–3, 0x18/0x19 PTT). **First key after idle only wakes the backlight.** `radio.py screen` shows screen/menu path.
- Scratch RAM: 0x20015720–0x20017FFF is free (mod RAM pool).
- Stock RAM map: RW 0x20000000–0x2000189C, ZI to 0x20015720 (zeroed each boot, so stack high-water = lowest nonzero byte, readable live with `peek`). **`AppTaskStart` (prio 30) ends in `OSTaskSuspend(30)` and nothing calls `OSTaskResume`/`Del`/`ChangePrio`: its 2 KB stack 0x2000189C–0x2000209C is dead after boot** (boot touches only the top ~170 B); 0x200018A0–0x20001EFF is the mods' boot-RAM pool. The p10/p14/p8 stacks are 4 KB each (tops 0x20003B34/0x20007634/0x20009F10; mod hooks run on p10/p14) and peak at 270–750 B; MSP (ISRs) 0x20014F20–0x20015720 peaks at 556 B. Long zero runs elsewhere are mostly zero-valued globals and empty queues, not free RAM.
- **Flashing:** always `tools/flash.py`. Self-flash (debug channel, buttonless) if the running image has the `selfflash` mod (`patches/mods/selfflash/OVERVIEW.md`), else bootloader (PTT+PF3). PTT+PF1 = factory init (wipes settings; not needed for same-version patches).

## SCT3258 (`docs/ref/SCT3258/CT3258_DRIVER_GUIDE.md`)
- Trust the vendor traffic in `docs/ref/SCT3258/` over the 2015 PDF (wrong DMR TYPE in examples, five wrong field lengths).
- Frame `84 A9 61 | len16 BE | TYPE | {id, data}… | [2F parity]`, even length. Every packet gets an echo within 40 ms.
- Host API (ctx 0x2000F8F8: +0 TYPE, +4 n, +6 ids[30], +0x24 ptrs[30]; length table 0x080DE48A): `sct_msg_set_type` / `sct_msg_add_field` / `sct_msg_send|transact` / `sct_msg_read_field`; one `sct_set_<field>` per field (`tools/sctfields.py`). RX: `sct_rx_field_dispatch` sets event bits in 0x200011C0 consumed by p8: b1 NEW_EVENT, b2 BER, b3/b6 DMR_CC, b4 CTCSS/DCS detect, b5 LOWPWR, b7/b8 called/own ID, b9 CALL_MATCH, b10 DATA_FRAME, b12 SLOT_TYPE, b13 EMB, b14 FLC, b15 SLOT_FOUND, b16/b17 CHAN_D.

## Mods (`docs/mods.md`; per-mod `patches/mods/<name>/OVERVIEW.md`)
- Baseline = band-unlock r1 + debug channel. Everything else is a mod: `mod.py` (NAME, VERSION, RAM, SOURCES, HOOKS, `test()`, optional `prebuild`) + one C file; `patches/modbuild.py [--model uvii] [--hw-aprs] A B…` → `out/D878UV_V4.00_base+A+B/` (non-default APRS-board choice adds `_hwaprs`/`_swaprs` to the stem). **Always include `selfflash`.**
- Mod area: header `D878MODS` at 0x080E7800, code from 0x080E7C00; RAM slices from the image's initial SP (UV 0x20015720, ~10 KB total; UVII 0x20015858; `tnc`+`ais`+`scope`+`fastscan` leave ~1.3 KB). Boot-RAM slices (`RAM_BOOT`, 1632 B pool, zeroed every boot, use only after boot: scope's 1152 B task stack + fastscan's 312 B cache); the header stores only their length in the entry's spare u16 and readers derive addresses in table order, so header format 1 and old tools still work. Host tools find mod RAM via `radio.py mods` / `mods.map`, never hard-coded.
- Toolchain: clang 14 `thumbv7em-none-eabi` soft-float `-Os`, one object linked by `elflink.py` (no writable sections). Firmware symbols resolve from `annotations/` via `fw.h`: **naming in Ghidra is what makes a function usable from a mod.**
- Hooks: keystone asm, exactly len(orig) bytes, must match stock and not overlap baseline/other mods. Same site = either/or unless chainable (`next` + `stock`; the site branches to the last mod on the command line).
- `test()` runs under unicorn (`modemu.py`). Emulation counts instructions, not flash wait states: time hot paths on hardware.
- **Traps:** `MOD_RAM` must be `aligned(8)` (else byte-wise access everywhere). Mod RAM isn't zeroed at boot but survives warm resets. Hot ISRs → RAM copy + self-stop on overrun. **Screen IDs: 0x22 only** — any `screen_id` > 0x22 makes `radio_quiesce_for_pc` enter PC-programming mode (radio looks dead, reset only).
- **Persistent bytes:** spare `radio_settings` 0x40, 0x6A–0x6D (0x54–0x56 taken by tnc, 0x3D by ais), saved by `settings_save_nand()`. 0x58–0xAD look free but aren't. No free NAND pair: `nand_ab_sync_all` treats every 0x40000 pair in 0x800000–0x76FFFFF as A/B (except 0x2F00000–0x2FDFFFF, 0x3000000–0x3FE0000); talk groups 0x2680000–0x28FFFFF, SMS 0x1680000–0x2440000.
- **Menu icons:** 16×16 RGB565 column-major at SPI flash 0x1A0000 + 0x200·slot (+0x2000 selected). Read SPI flash from the host ≤256 B per peek after `spiflash_read_span`.
- Mod list and their combinations: `docs/mods.md`. `aprs_rx` and `capture` are covered under APRS below.

## Models (D878UVII; `patches/model.py`)
- **Everything is written in D878UV addresses** (annotations, mods, tools, Ghidra). `model.py` maps UV → another model's stock image; never annotate UVII addresses. Model = the image's initial SP word (`SP_OF`: UV 0x20015720, UVII 0x20015858).
- Map: UV function bodies (`functions.txt`) found in the UVII image by masked signature (BL/pc-relative/literal words normalised), then call pairs and nearest-neighbour deltas fill gaps. Code shifts 0/+4/+12/+56; strings/tables at the image end +0x40; RAM identical below ~0x20007C00, +0x13C above (one grown ZI object); flash data/RAM deltas come from literal observations in matched code. Build refuses an inconsistent map (every call pair and code pointer must agree). Anything unmapped raises `Untranslatable` (`work/model/uvii/lost.txt`: `talkgroup_id_by_index`, `menu_list_book`) — never guess.
- Cache `work/model/<m>/` (map.json, translated names/globals) rebuilds itself when annotations/images change (`key`). CLI: `model.py build uvii`, `model.py tr uvii ADDR…`.
- `M.tr(a)`: mod area, mod RAM (≥ the model's SP), peripherals pass through. `M.port(site, orig)`: re-encodes BLs, refuses pc-relative loads, checks the result against the model's stock bytes — how hook sites and `mkpatch_debug.py` spans move.
- `modbuild.py --model uvii`: hook sites ported, `fw.h` symbols from the translated names, mod RAM from the model's SP (UVII has 0x138 less: `capture` doesn't fit — dev-only, UV-only). Mod tests use `fw[...]` names, never raw addresses, so they run unchanged on the UVII image.
- `tools/radio.py`: `fw_model` from a raw peek of the vector table; peek/poke/call translate UV addresses; **`raw=True` for pointers read out of the radio** (already the model's). `flash.py` refuses a self-flash across models (self-flash skips the bootloader's model check) and recognises debug-v2 images by the USB vector pointing into `FAST_HOLE` (same address on both models).
- **APRS board** (`--hw-aprs`; default on for UVII, a few UVs have one too): hooks marked `sw_aprs=True` (demod, sigdec, FCS bypass, board-present force) are dropped, sources get `HW_APRS=1`, `aprs_rx` is refused (`HW_APRS_REFUSE`). `tnc` keeps only the p14 hook: it CRC-checks the board's frame in `aprs_rx_frame` before stock parses it (every parser path clears `aprs_rx_frame_ready`, so each frame is seen once). Board frames only arrive on APRS Receive channels and cut at a 0x7E in the info (stock stream framing); the board's own RX limit is unknown.

## UI / menus (full map `docs/ui.md`)
- `ui_key_handler` = switch on key × if-chains on `screen_id` 0x20000951 (0x0D menu). `ui_render` switches on the same ID; paints nothing for 0x13, 0x22, >0x28.
- KeyTab 0x080AE958: 11 groups of 7 = menu depth L1–L11 → `menu_L<n>_{show,up,down,…}`. `menu_L<n>_show` nests switches over the breadcrumb 0x20007DF0[]. Descriptors: `{en[], cn[], desc[2]}` by language; 706 listed by `tools/menumap.py` → `work/cache/menus.txt`. Items hide by shrinking `count` or remapping visible → logical index.
- Chan Set: `chanset_vis_to_field`, option table in RAM `.data` 0x200006C8; `chanset_commit` writes back + `rf_cmd_post(1)`. Region 1 or digital forces Narrow-only bandwidth.
- Keys: knob via `EXTI9_5_IRQHandler` → `encoder_pending_key11/12` → `encoder_poll` (p14). Keys dropped on screen 0x11. **A key hook bypassing `ui_key_handler` must call `ui_activity_wake`.**
- `key_fn_table` 0x200001B4 (RAM, 112 entries, index = PF function ID; `[57+id]` release handlers). ID 55 "Predicting" is a nop: free for a mod (scope uses it).
- LCD: landscape in software on a portrait panel (`lcd_set_window` swaps x/y; HW scroll moves along x). No readback. LCD shares PE7–14 with the keypad: **draw only under `lcd_bus_sem`, in p12.**

## APRS (`docs/aprs.md`)
- Stock has the whole stack except the demodulator (expected on an external board). `aprs_rx` mod supplies it: AFSK1200 in TIM6 mode 5 on PC0, hands frames to the stock parser and forces `aprs_board_present`=1 (unhides menus; safe: BT paths also check `bt_module_ok`). Dev: `capture` mod + `scripts/aprscapctl`, reference `tools/afsk1200.py`, `patches/mods/aprs_rx/replay.py` (built mod vs reference). `tnc` builds on it.
- RX: `aprs_rx_frame_byte` → `aprs_rx_frame` 0x2000C10F + ready flag (only if channel APRS Receive, analog, holdoff 0, audio open). `aprs_rx_frame_process` (p14) does FCS, filters, Mic-E, auto-ack, NAND inbox 0x2BC0000 (512 recs), popup screen 0x0C. Stock is stream-delimited: a 0x7E in the info field truncates; inject by writing `aprs_rx_frame` directly and setting ready.
- TX is MCU-generated: `rf_cmd_post(0x14/15/16)` → `rf_tx_aprs_afsk` keys on `aprs_tx_freq_10hz` (the channel's APRS slot, not the channel) → `aprs_tx_frame_prepare` builds `aprs_tx_frame`; bit pump `afsk_next_bit`/`afsk_bit_advance`.
