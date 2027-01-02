# AnyTone AT-D878UV / D878UVII firmware RE — overview for agents

Harness for reverse engineering and modifying the AT-D878UV (and UVII) V4.00 firmware: scripted Ghidra project, patch builders with emulation tests, a USB tool that flashes, dumps and live-debugs the radio. Each mod has its own `patches/mods/<name>/OVERVIEW.md`; read it before touching that mod.

## Rules for this file
- After changes, revise it to match how things work *now*: fix what's wrong, add non-obvious traps, delete what's obsolete. Not a changelog: no dates, no stories, no tallies.
- Dense, for an LLM. Only (1) cold bootstrap and (2) gotchas, what works and what doesn't. ~150 lines; cut before extending. Mod-specific detail goes in that mod's OVERVIEW.md.
- **Name as you go, including during mod work:** whenever you work out what a function or RAM global is, name it on the spot. Functions: `tools/ren.py` (stdin "addr name") then `tools/names_snapshot.py` (→ `names.txt` + `functions.txt`). Globals: `tools/globs.py ADDR NAME [TYPE] [comment]` (applies live and upserts `globals.txt`; `globs.py --apply` re-applies the whole file). Then use the name everywhere (OVERVIEW, docs, `fw.h`, tool comments) instead of `FUN_`/`DAT_`/raw addresses. A mod can only call what's named. `tools/check_names.py` (in the selftest) fails on placeholders and on unnamed RAM addresses in docs and annotations, unless the address has an `UNSURE:` note; never invent a name to make it pass. Memory-map boundaries go in its `BOUNDS`.
- **High confidence only:** name it when the decompile or a live test shows what it does, not from a guess based on one call site; a wrong name misleads every later reader worse than `FUN_xxxx`. Unsure → **don't name it**: record what is known and what isn't with `tools/note.py ADDR "UNSURE: ..."`; docs may then cite it as `FUN_`/`DAT_`.
- **Commit mapping work regularly:** `annotations/names.txt`, `functions.txt`, `globals.txt`, `comments.txt` go into git as you go, not at the end of a session. They're the only shared record; the Ghidra project is local and rebuildable.
- **Testing, in proportion:** while working on a mod, build just that one (`patches/modbuild.py MOD`; it runs the mod's test). Changed only docs, names or host tools: `scripts/selftest.sh --quick`. The full `scripts/selftest.sh` once before committing firmware changes or merging, not between steps; it skips builds whose inputs haven't changed, so don't work around it. Don't run it again if nothing changed since it passed.

## Status
- ~1600/3100 functions named, ~410 RAM globals. Mapped: hardware, RTOS, tasks/timers, RF command path, band limits, menu/UI, PC link, SCT3258 protocol.
- On hardware: band-unlock r1 (UV + UVII; `docs/patch.md`), debug channel (peek/poke/call/key over USB in normal operation), self-flash, mods `aprs_rx`, `tnc` (digipeats heard back), `scope`, `knobmenu`, `ais` (real ships, HackRF, shore stations; below RTL-SDR sensitivity), `fastscan` (memory + VFO scan; HackRF ground truth vs stock), `scanstay`. `finevol`: gain write confirmed live at one knob position, no listening test yet. `volts`.
- **200–286 MHz:** mod `band220`, receive only, confirmed live on 222–225; why transmit is off: its OVERVIEW.
- **Doesn't work:** AM receive (AT1846S is FM-only, no I/Q; SCT3258 I/Q mode needs Sicomm's own RF chip). 100–129.8 MHz and >570 MHz (no VCO divider for them).
- **Other digital modes** (`docs/sct3258/INTERFACE.md`): the SCT3258 (checked with `V2.01.05NJ`) rejects NXDN/DCR/dPMR mode packets (`17 06`; `tools/sctprobe.py`; an accepted field 0x77 proves nothing, TYPE is ignored there). RX route = MCU demod on PC0 + `VOCODER_IO_SET` 8 + 36-byte `CHAN_D` into its AMBE+2 decoder, as stock recording playback does (`sct_voice_io_start`). No IMBE. 4FSK TX via PB9 untested (needs response to a few tens of Hz). Don't boot loader variants 2/3 (unknown, may write chip flash).
- **SCT3258 firmware RE** (start at `docs/sct3258/README.md`): the DMR baseband is a ZSP400 "G1" DSP holding the **whole DMR modem** and AMBE+2 (symbols, sync, slots, all FEC/CRC); the MCU does L3 only. `scripts/sct bootstrap|start`, then `scripts/sct PROG TOOL…` runs the shared tools on it (:8083); all of it describes `V2.01.07BA`, differences from 05NJ (PCM over FID 00, encrypted-voice signalling, no codec register reads…) in `docs/sct3258/VERSIONS.md`; SLEIGH module `ghidra_zsp/`, annotations `annotations/sct3258/<prog>/`.
- **SCT3258 custom code / P25** (`docs/sct3258/README.md` "Getting new DSP code onto the chip", "Memory budget"; `INTERFACE.md` §6–7): the MCU can peek/poke the chip's *data* memory live (FID 3F, `tools/sct_peek.py`) and call resident routines through field-handler tables (both confirmed on D878UV hardware with 05NJ), so filters can be retuned without flashing. Our own DSP code runs from RAM next to the stock app (`tools/sct_run.py`, 07BA; keying the radio after that reboot hangs the MCU). Permanent baseband patches go in the loader inside the MCU image, as mod `novoiceid` does; no IMBE on the chip.
- Next ideas: DMR data sniffer (copy `DIGC_DATA_FRAME` bursts to a RAM ring); flat discriminator audio (AT1846S reg 0x58 bypasses); emulator for UI patch testing.
- Unknowns: full codeplug layout (partial: `docs/ref/anytone-flash-tools`); USB device lib names; AT1846S 280–400 MHz; where the menu highlight is held.
- UVII: same codebase; builds/flashes/debugs from the UV annotations via `patches/model.py` (section below). Not in Ghidra; untested on UVII hardware beyond band-unlock r1.

## Quick start
1. Fresh checkout: `scripts/setup.sh [--re]` (idempotent; `CLAUDE.md` "Bootstrapping"). Instead of `bootstrap.sh`, a collaborator's project can be imported with `scripts/project_pack.sh import x.gzf` (a `.gzf` contains firmware: private hand-off only). Firmware hashes: `tools/hcfg.py MODELS`.
2. `scripts/ghidractl start|stop|status` → harness API :8081 (endpoints in `scripts/ghidra_serve.py`); optional GhidraMCP :8080.
3. Ghidra scripts need the project unlocked: `ghidractl stop` → `analyzeHeadless work/ghidra d878 -process D878UV_V4.00.bin -noanalysis -scriptPath ghidra_scripts -postScript X.java` → `ghidractl start`.
4. **Tools:** which one for what is in `CLAUDE.md` ("Which tool"), all of them in `tools/README.md`; `tools/find.py WORDS` searches them. Don't list them here.
5. **Mapping loop (live, no restart):** `trace.py X` → `xrefs.py X…` → name it (see Rules). Targets accept names or addresses. Fastest role guess: `fnprofile.py depth addr` (needs `menumap.py` and `menuxref.py` run once).

## Layout
- `tools/README.md` = what each tool does: add a row for a new tool (the selftest checks). Shared code for host scripts: `tools/kit/`. Scripts for testing one mod live in its `patches/mods/<name>/bench/`. `tests/` = what only the selftest runs (`lint.py` checks imports and undefined names in every script).
- `annotations/` names.txt, functions.txt (exact bodies), globals.txt, comments.txt. `ghidra_scripts/` bootstrap + utilities. `patches/` builders, `mods/`, `elflink.py`, `modemu.py`. `tools/hcfg.py` = paths/ports/hashes (env `D878_*`), `gh.py` = API client.
- `docs/ref/SCT3258/` is committed: our write-up plus vendor examples the owner cleared for the repo (leave them in). Rest of `docs/ref/` = third-party, git-ignored, `scripts/fetch_refs.sh`. Grep the `.txt` copies: `at1846s_*`, `rda1846*` (predecessor chip; names undocumented regs), `sct3258_*`, `bk1080_datasheet`, `st7735s_datasheet`; repos `uC-OS2/` (source names match), `stdperiph/` (ST StdPeriph 3.5), `anytone-flash-tools/` (`at-d878uv_memory.md` = codeplug map).
- Git-ignored: `firmware/`, `work/`, `out/` (builds, dumps with personal data), `vendor/` (incl. `vendor/ghidra` from `scripts/get_ghidra.sh`, which pins version + hash; `GHIDRA_INSTALL_DIR` overrides; extensions such as GhidraMCP are per install), `.venv/`.

## Ghidra / tooling traps
- **Use the harness API, not GhidraMCP, for decompiles:** MCP's backend ignores decompiler options and shows globals as `*PTR_x_08xxxxxx`.
- FLASH block must stay **r-x** and literal-pool pointers **constant** (SetupGlobals), or globals stop folding.
- **Missing functions:** analysis merges pointer-only code into the previous function. Table-only code (menu vtables, SCT setters) must be created *before* analysis finishes or its body stays fragmentary (bootstrap phase 1 does it; `CreateFunctionsAt.java table <addr> <stride> <ptroff> <n>`). Pointer-looking words ≥0x080A0000 are data. Zero xrefs ≠ dead (PendSV, task entries).
- String search mostly fails (strings via pointer tables): use menu tables, `fnprofile.py`, literal-pool scans (VA = file offset + 0x08004000).
- JVM overrides SIGTERM: `ghidra_serve.py` re-installs Python handlers. Hung stop: `kill -KILL -- -PGID`, then remove stale `work/ghidra/d878.lock*`. JPype: construct data types (`ByteDataType()`), static `.dataType` isn't reachable.
- Don't name tools after stdlib modules (`dis.py`, `profile.py` broke imports). Keystone: no `#` on branch targets, no numeric local labels. Capstone prints r9 as `sb`.

## Image and flash
- Raw Cortex-M4F image for GD32F303VG (1 MB flash, 96 KB SRAM; runs as STM32F103-XL clone), base **0x08004000**, SP 0x20015720, Reset 0x08004C90. Code < 0x080A0000, then strings/menu/init tables. No checksums anywhere (`.CDI`/`.spi` lengths are host-side only).
- **Never write 0x080F5800–0x080FFFFF:** the app rewrites it from SPI flash (`bg_picture_to_flash`).
- **Free flash 0x080E7600–0x080F57FF** (holds stale old-firmware bytes, not 0xFF): the mod area. **Flash above 256 KB runs ~2.8× slower** (wait states): hot ISR code must be copied to RAM.
- Bootloader 0x08000000–0x08003FFF: update mode = PTT (PA10) + PF3 (PB2) at boot. Accepts any address 0x08004000–0x080FFFFF with per-2 KB-page read-modify-write, so images may extend past the stock end. Protocol: `UPDATE`, `02` identity, 40-byte `01` blocks, `18` flush; writer 0x080019B6 (ALIENTEK STMFLASH_Write), mode check `buttons_held` 0x080018A6. Boots the app if `[0x08004000]` looks like a RAM SP. **Never rewrite the bootloader** (failure needs SWD); self-flash makes it unnecessary.
- Patch space in dead StdPeriph code is used by the baseline only (band-unlock stubs 0x08007538–0x08007627, 0x08007B8C–0x08007C9F; debug hook 0x080065C8–0x0800671B; `dbg_fast` from 0x080078EC). **All new code goes in the mod area.** 0x08007B78–0x08007B8B is a live literal pool: never overwrite.
- New patch space must be proven dead *and* unreferenced: `bandunlock_sigs.unsafe_refs()` sweeps every halfword (dead functions often hold literal pools used by live neighbours; hits inside 32-bit instructions are false positives).

## Hardware (bit-banged GPIO unless noted; **pin map: `docs/pinout.md`**)
- The app disables SWD at boot (PA13/PA14 are inputs): attach a debugger under reset only.

| Device | Link | Key functions |
|---|---|---|
| AT1846S RF (ID 0x1846) | 3-wire; 7-bit reg + 16-bit val, 0x80 = read | `at1846_write_reg` 0x0807A6FC, `at1846_read_reg` |
| SCT3258 DMR baseband + AMBE+2 | 8-bit HPI; 16-bit words MSB first | `hpi_write_byte/buf`, `hpi_read_byte` |
| Audio codec: TI AIC3204 family at I2C 0x30 (3204 or miniDSP-equipped 3254 not distinguished) | behind SCT3258; MCU writes via codec-bypass packets; `tools/codec_probe.py` reads registers via `I2C_OPERATION` 0x6A (baseband 05NJ only; 07BA refuses the read). RX idle: PRB_P7/PRB_R7 (first-order IIR only, no biquads), left-mic AGC on. Coefficient pages read 0 while the ADC/DAC run (locked by design), so zeros there prove nothing | `sct_codec_write*` |
| GPS: ATGM336H seen (SW URANUS4 V4.6.1.0, bootloader V6.2.0.2); firmware also supports two other families (`gps_module_type`) | ST USART2 (0x40004400), 9600 NMEA. Identify with `$PCAS06,n` (0 SW, 1 HW, 5 bootloader) via `gps_uart_send`; `$GPTXT` reply lands in `gps_line_buf` 0x20005D21, which also holds position fixes | `nmea_rx_char`, `gps_module_config` |
| RDA5802-family FM broadcast (ID reg 0 = 0x5804; not a BK1080, whose datasheet doesn't apply) | I2C 0x20: sequential, no register address, writes start at reg 2; 0x22: random access | `fm_chip_init`, `fm_tune` |
| MMA8653FC accelerometer (Man Down) | same I2C bus, addr 0x3A; WHO_AM_I reg 0x0D = 0x5A; p14 polls tilt in reg 0x10. Stock runs it at 6.25 Hz, 8-bit (config changes need standby, `0x2A` bit 0 = 0). | `accel_init`, `accel_poll_tilt`, `accel_read_reg`, `accel_write_reg` |
| ST7735S LCD 128×160 | 8080 parallel; data bus shared with the keypad | `lcd_init_st7735`, `lcd_draw_text` |
| SPI flash (GD) | bit-banged SPI | `spiflash_detect_id` |
| USB FS CDC | OUT EP3 64 B, IN EP 0x81 | `usb_cdc_rx_arm`, `usb_cdc_tx` |
| Speaker amp | **High = on** (low silences the speaker while RX continues; confirmed on analog FM). Clearing the pin alone doesn't last: `rx_audio_route_update` re-asserts it within 0.5 s while audio is open. To mute, hook `speaker_amp_on` (beeps go through it too); without a BT board, poking `bt_headset_connected`=1 mutes for a test. The USB cable itself mutes the speaker: unplug to listen | `speaker_amp_on`, `speaker_amp_off`, `rx_audio_route_update` |
| Status LED | RGB, on/off per colour, high = on, colours mix. Stock clears green and red again within 0.6 s of a bare pin write in standby: a mod must keep re-asserting its colour | `led_green_set`, `led_blue_set`, `led_red_set` (arg 0/1; honour `led_disabled`) |
| PA / RX filter | DAC ch1 = PA power (`apc_dac_write`); TIM3 CCR1 PWM = RX tracking filter (`frontend_tune_pwm_write`) | |
| Power | The switch powers the board up, but **only the firmware dropping the power-hold latch turns it off** (confirmed on hardware). `main` raises the latch just before `OSInit`; p14 drops it on switch-off. Backup: p14 stalled 10 s + switch off → `TIM7_IRQHandler` drops it. **HardFault is a bare loop that blocks TIM7 (and all other faults escalate to it), so a crash needs a battery pull**, as does any hang with IRQs masked; if 10 s with the switch off does work, it was only a task hang | `power_switch_poll`, `power_deadman_10ms` |
- **RX audio reaches the MCU:** ADC1 ch10 = PC0, pre-squelch, DMA-circular with PC1 battery + PC2 volume knob into 0x20001048. TIM6_IRQHandler samples it for selective-call decoders (`tim6_audio_mode`: 1 tones, 2 = 9.02 kHz capture, 3 = zero-crossing; mods use 5 APRS, 6 AIS).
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

## RF path (AT1846S; `docs/rf.md`: read it before tuning; registers and chip configuration: `docs/at1846s.md`)
- RX: AT1846S FM-demods → codec → SCT3258, which never sees RF/IF. PLL locks at 129.85–~180, ~195–280, ~400–570 MHz only.
- **Bus lock:** host access to the chip must hold `at1846_bus_sem` (`tools/kit/chip.py` `Chip.bus()`); never call `chan_apply`/`rf_cmd_post` while holding it. Unlocked access can corrupt the AGC table until a chip reset.
- **Never write back a register snapshot**; reading 0x70/0x78/0x7B wedges RX, touching 0x10/0x14/0x27 wedges the synth. Restore only what you changed, then a stock retune. Reset recipe without a power cycle: `docs/rf.md`.
- **Every RX re-entry (`rf_cmd_apply_lo`) reloads the channel profile** and undoes custom chip setup: mods wrap that call in p7 or detect it by reading back a register.
- **Tuning:** `at1846_set_freq` alone does nothing, and a host retune through `rx_freq_a/b` bypasses the region clamp: never key up after one. `_a`/`_b` = main/sub, not side A/B. Pause power save and dual watch before measuring.
- **Calibration** is in NAND at 0x2F60000: every knob step in factory test mode saves it at once, and a missing signature at 0x2FE0000 gets it overwritten with defaults. Keep a dump.
- **The 220 band tables only count in region 14** (`region_info[3]`), which boot resets to 0 without a factory code; see `band220`.
- **Band changes must keep all 14 calibration lookups clamped** (stock has no range guards).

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

- **DMR repeater access:** in repeater mode (`dmr_repeater_mode`) TX first sends call type 0x0D = BS activation CSBK (`dmr_csbk_tx`, our ID, no talkgroup) and parks the real call in `dmr_tx_pending_type`; **once the repeater syncs, the state machine starts that call by itself**. For a wake-up only, use `dmr_repeater_wake_send` (sets `dmr_wake_only`), then check `dmr_bs_synced` + `sct_ev_dmr_cc`. RX and TX colour codes are separate record bytes (+0x20 / +0x43). Read `dmr_own_id_be24` before keying: it lags `dmr_own_id_bcd` until a digital channel is applied.

- **QX CMD remote commands (`docs/dmr_qx_commands.md`):** AnyTone's undocumented DMR remote-command set, carried as DMR text messages `QX CMD 0nn` — position request/reply (`003`/`004`/`009`), emergency alarm (`008`), relay-to-PC (`002`). `qx_cmd_parse` 0805D8F2 → `dmr_rx_text_dispatch` 0805B560 → events in `task_p11_event_handler`; reply `qx_gps_reply_send` 0805C574.

- **Remote triggers / DMR control (`docs/remote_triggers.md`):** full map of what a received signal can do. DMR CSBK kill/wake/monitor/call-alert via `dmr_csbk_match` 0808F446 (templates 0x080DE598) → `dmr_rx_event_sm` 080671F8; kill gated `radio_settings[0x3C]`, monitor `[0x3E]`, both off by default. **Analog signalling (DTMF/2-Tone/5-Tone) is decoded in software** (`sigdec_select_for_channel` picks a TIM6/ADC mode by `rf_chan_rec[0x1A]>>4`; `sigdec_poll` → `dtmf_rx_done` / `tone5_rx_done`) and **can kill, stun and wake the radio if codes are programmed** (default: none), with no settings gate. `region_info[0]` = killed, `[1]` = stunned, saved in the factory block. No RX path writes the codeplug.
- **Emergency alarm:** `alarm_sm_step` (p14) on `alarm_cfg`; started by key, man-down or Work Alone (`alarm_source`).

## Mods (`docs/mods.md`; per-mod `patches/mods/<name>/OVERVIEW.md`)
- Baseline = band-unlock r1 + debug channel. Everything else is a mod: `mod.py` (NAME, VERSION, RAM, SOURCES, HOOKS, `test()`, optional `prebuild`) + one C file; `patches/modbuild.py [--model uvii] [--hw-aprs] A B…` → `out/D878UV_V4.00_base+A+B/` (non-default APRS-board choice adds `_hwaprs`/`_swaprs` to the stem). **Always include `selfflash`.** `DEFAULT_MODS` (`snake`, an easter egg: keep it out of README and `docs/`) go into every image unless `--no-snake`, which adds `_nosnake` to the stem; the directory name lists only the mods you named.
- Mod area: header `D878MODS` at 0x080E7800, code from 0x080E7C00; RAM slices from the image's initial SP (UV 0x20015720, ~10 KB total; UVII 0x20015858; `tnc`+`ais`+`scope`+`fastscan` leave ~1.5 KB). Boot-RAM slices (`RAM_BOOT`, 1632 B pool, zeroed every boot, use only after boot: scope's 1088 B task stack and peak trace + fastscan's 312 B cache + snake's 112 B: 120 B left); the header stores only their length in the entry's spare u16 and readers derive addresses in table order, so header format 1 and old tools still work. Host tools find mod RAM via `radio.py mods` / `mods.map`, never hard-coded.
- Toolchain: clang 14 (`hcfg.clang()`; the pinned hashes need that version) `thumbv7em-none-eabi` soft-float `-Os`, one object linked by `elflink.py` (no writable sections). Firmware symbols resolve from `annotations/` via `fw.h`: **naming in Ghidra is what makes a function usable from a mod.**
- Hooks: keystone asm, exactly len(orig) bytes, must match stock and not overlap baseline/other mods. Same site = either/or unless chainable (`next` + `stock`; the site branches to the last mod on the command line). `snake` is in every build, so new hooks on its sites (p10 key and PTT calls, p12 `ui_render`) must chain.
- `test()` runs under unicorn (`modemu.py`). Emulation counts instructions, not flash wait states: time hot paths on hardware.
- **Traps:** `MOD_RAM` must be `aligned(8)` (else byte-wise access everywhere). Mod RAM isn't zeroed at boot but survives warm resets. Hot ISRs → RAM copy + self-stop on overrun. **Screen IDs: 0x22 only** — any `screen_id` > 0x22 makes `radio_quiesce_for_pc` enter PC-programming mode (radio looks dead, reset only).
- **NAND map: `docs/nand.md`** (check another radio or version with `tools/nandmap.py`). PC reads (`R`, `radio.py dump`) return address + 0x20000 for any block not marked active: everything below 0x800000 is shifted, so a dump is a view, not a chip image.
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
- **APRS board** (`--hw-aprs`; default on for UVII, a few UVs have one too): hooks marked `sw_aprs=True` (demod, sigdec, FCS bypass, board-present force) are dropped, sources get `HW_APRS=1`, `RAM_HW_APRS` replaces `RAM` (tnc), `aprs_rx` is refused (`HW_APRS_REFUSE`). `tnc` keeps only the p14 hook: it CRC-checks the board's frame in `aprs_rx_frame` before stock parses it (every parser path clears `aprs_rx_frame_ready`, so each frame is seen once). Board frames only arrive on APRS Receive channels and cut at a 0x7E in the info (stock stream framing); the board's own RX limit is unknown.

## UI / menus (full map `docs/ui.md`)
- `ui_key_handler` = switch on key × if-chains on `screen_id` 0x20000951 (0x0D menu). `ui_render` switches on the same ID; paints nothing for 0x13, 0x22, >0x28.
- KeyTab 0x080AE958: 11 groups of 7 = menu depth L1–L11 → `menu_L<n>_{show,up,down,…}`. `menu_L<n>_show` nests switches over the breadcrumb 0x20007DF0[]. Descriptors: `{en[], cn[], desc[2]}` by language; 706 listed by `tools/menumap.py` → `work/cache/menus.txt`. Items hide by shrinking `count` or remapping visible → logical index.
- Chan Set: `chanset_vis_to_field`, option table in RAM `.data` 0x200006C8; `chanset_commit` writes back + `rf_cmd_post(1)`. Region 1 or digital forces Narrow-only bandwidth.
- Keys: knob via `EXTI9_5_IRQHandler` → `encoder_pending_key11/12` → `encoder_poll` (p14). Keys dropped on screen 0x11. Long presses exist only for `*`, 0, Menu, Up/Down, P1/P2 (`keypad_scan`) and PF1–3; for others time `key_matrix_now` in p14. **A key hook bypassing `ui_key_handler` must call `ui_activity_wake`.**
- `key_fn_table` 0x200001B4 (RAM, 112 entries, index = PF function ID; `[57+id]` release handlers). ID 55 "Predicting" is a nop: free for a mod (scope uses it).
- LCD: landscape in software on a portrait panel (`lcd_set_window` swaps x/y; HW scroll moves along x). No readback. LCD shares its data bus with the keypad: **draw only under `lcd_bus_sem`, in p12.**

## APRS (`docs/aprs.md`)
- Stock has the whole stack except the demodulator (expected on an external board). `aprs_rx` mod supplies it: AFSK1200 in TIM6 mode 5 on PC0, hands frames to the stock parser and forces `aprs_board_present`=1 (unhides menus; safe: BT paths also check `bt_module_ok`). Dev: `capture` mod + `scripts/aprscapctl`, reference `tools/afsk1200.py`, `patches/mods/aprs_rx/bench/replay.py` (built mod vs reference). `tnc` builds on it.
- RX: `aprs_rx_frame_byte` → `aprs_rx_frame` 0x2000C10F + ready flag (only if channel APRS Receive, analog, holdoff 0, audio open). `aprs_rx_frame_process` (p14) does FCS, filters, Mic-E, auto-ack, NAND inbox 0x2BC0000 (512 recs), popup screen 0x0C. Stock is stream-delimited: a 0x7E in the info field truncates; inject by writing `aprs_rx_frame` directly and setting ready.
- TX is MCU-generated: `rf_cmd_post(0x14/15/16)` → `rf_tx_aprs_afsk` keys on `aprs_tx_freq_10hz` (the channel's APRS slot, not the channel) → `aprs_tx_frame_prepare` builds `aprs_tx_frame`; bit pump `afsk_next_bit`/`afsk_bit_advance`.
