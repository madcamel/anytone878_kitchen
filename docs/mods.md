# Mods

A **mod** is a self-contained piece of new firmware code: its own C source, its own RAM, its own
hooks into the stock firmware, and its own emulation test. Mods are built on top of the **baseline**
(band-unlock r1 + the USB debug channel), which every patched image has.

```sh
patches/modbuild.py --list               # available mods
patches/modbuild.py capture              # -> out/D878UV_V4.00_base+capture/  (.CDD/.CDI/.spi/.bin, mods.map)
patches/modbuild.py A B                  # several mods in one image (if their hooks don't overlap)
tools/flash.py out/D878UV_V4.00_base+capture   # add selfflash to the build to keep buttonless flashing
tools/radio.py mods                      # what a running radio has installed
```

Needs `clang-14` (`hcfg.clang()` picks it; it only compiles, the harness links).

## Where mods live

| | Address | Notes |
|---|---|---|
| Mod area header | flash 0x080E7800 | `D878MODS`, format, count, then one 32-byte entry per mod (name, version, boot-RAM length, code and RAM ranges) |
| Mod code | flash 0x080E7C00 … 0x080F57FF | ~55 KB; past the end of the stock image, never touched by the firmware |
| Mod RAM | initial SP … 0x20017FFF | above the image's initial stack pointer: 0x20015720 on the D878UV (~10 KB), 0x20015858 on the D878UVII (312 B less); each mod gets its own slice |
| Boot RAM | 0x200018A0 … 0x20001EFF | 1.6 KB of the startup task's stack, unused once the radio has booted; zeroed at every boot. For buffers only needed after boot (scope's task stack, fastscan's frequency cache) |

RAM budget: `tnc` + `ais` + `scope` + `fastscan` leave about 1.5 KB of mod RAM. Boot RAM is 1632 B: scope's task stack and peak
trace take 1088 B, fastscan's cache 312 B, the default mods 112 B, which leaves 120 B. The header stores only the *length* of a mod's boot RAM, in
the entry's spare u16; readers derive the addresses in table order, so header format 1 and older tools still work.

Patched images are therefore longer than stock (the area is padded with 0xFF, which also wipes
whatever older firmware left there). The bootloader accepts that: it writes any address it's sent and
doesn't check the image at boot. Flashing a stock image afterwards leaves the old mod code in that
area, but nothing calls it.

## Writing a mod

```
patches/mods/<name>/
  mod.py      NAME, VERSION, RAM (bytes), optional RAM_HW_APRS (RAM for --hw-aprs builds), optional RAM_BOOT (bytes), SOURCES (one .c file), HOOKS, test()
  <name>.c    the code; #include "fw.h"
  bench/      optional: scripts that test or measure the mod on a real radio
```

- **Firmware access by name.** `patches/mods/fw.h` declares firmware functions and globals; the
  builder resolves each name from `annotations/names.txt` / `globals.txt`. To use something new,
  name it in Ghidra (`tools/ren.py`, `tools/globs.py`), then declare it in `fw.h`.
- **State** goes in the mod's RAM slice: `MOD_RAM` … `MOD_RAM_END`, typically
  `#define S ((volatile struct state *)MOD_RAM)`. No writable C globals (the build refuses them).
  The slice isn't cleared at boot; initialise it yourself.
- **Hooks** are byte patches at a stock address, written as Thumb assembly where `{symbol}` means a
  symbol of this mod:
  `dict(site=0x08004A4C, orig="032801d106f092f8", asm="nop\nnop\nbl {cap_tim6}", why="…")`.
  The builder checks the original bytes, checks the site isn't touched by the baseline or another
  selected mod, and requires the replacement to be exactly as long as the original.
- **`test(e, m, fw)`** runs the built image under unicorn (`patches/modemu.py`): stub firmware
  functions, enter at the hook site, check the mod's behaviour. A mod without a meaningful test
  shouldn't be flashed.
- **`prebuild(gen)`** (optional, in mod.py) runs before compiling; files it writes into `gen` are on the
  include path (the selfflash mod generates its flasher blob header this way).
- Interrupt code stays integer-only.

## Independence

Mods don't know about each other and don't share RAM. If two mods need the same hook site they are
**either/or** (the builder refuses to combine them), unless the hook is **chainable**: it declares
`next="NAME"` and `stock="function"`, and the mod calls `NAME` for whatever it doesn't handle. The
builder points `NAME` at the previous mod's handler, or at the stock function for the first. `ais`
chains this way with `tnc` or `aprs_rx`.

| Mod | What | Notes |
|---|---|---|
| `aprs_rx` | analog APRS receive on the MCU (`docs/aprs.md`) | either/or with `capture` (TIM6 dispatch) and `tnc`; chains with `ais`; not for radios with the APRS board (UVII, `--hw-aprs`) |
| `tnc` | KISS TNC on the USB port, AFSK1200, full-length AX.25 (APRS, BBS, Winlink); main-menu row "TNC Mode" with its own icon; host tool `tools/kiss.py` (`docs/aprs.md`). With the APRS board (UVII, `--hw-aprs`) it receives the board's frames instead | includes `aprs_rx.c` (same demod and hooks), so either/or with `aprs_rx` and `capture`; chains with `ais` |
| `ais` | AIS receive (ships only) on 161.975/162.025 MHz, shown in the stock APRS popup and inbox (`docs/features.md`) | chains with `tnc` or `aprs_rx`; either/or with `capture`; fits beside `tnc` + `scope` |
| `capture` | squelch-triggered RX audio recorder for APRS development (`tools/aprscap.py`); D878UV only (doesn't fit the UVII's mod RAM) | either/or with `aprs_rx` and `tnc` |
| `scope` | signal finder: sweeps a range, lists the signals it hears, spectrum + peaks + waterfall, listen (FM and DMR), put in VFO; open with key function 55 "Predicting" on any PF/P key (`docs/features.md`). PTT is dead while open; without a tune the radio is left exactly as it was (`patches/mods/scope/bench/hwtest.py` diffs it on hardware) | combines with all; refuses to open while `ais` receives or `tnc` mode is on; hooks p10 key/PTT calls and p12 `ui_render` |
| `fastscan` | faster memory and VFO scan: a quick RSSI probe skips quiet channels, stock still decides every stop (squelch, tones, resume); the display walks through the channels being checked (`docs/features.md`) | combines with all; hooks `scan_mem_step`/`vfo_step` and the standby painter; 280 B RAM + 312 B boot RAM |
| `knobmenu` | the channel knob scrolls the menu (screen 0x0D), quick list pickers (0x0F) and screen 0x1C as Down (clockwise) / Up (counter-clockwise); all other screens get the stock knob keys | combines with all; hooks the two `key_post_wait` calls in `encoder_poll` (p14), no RAM |
| `scanstay` | stopping a memory scan stays on the channel the scan was on (if it is in the current zone) instead of returning to the starting channel (`docs/features.md`) | combines with all; hooks the two `zone_pos_saved` calls in `scan_stop`, no RAM |
| `finevol` | the volume knob sets the speaker gain in even 1 dB steps, 21 to 36 of them depending on Max Vol Level (stock: 15 uneven ones); the volume bar follows (`docs/features.md`) | combines with all; hooks the knob poll, the codec gain write and the volume bar; 8 B RAM |
| `volts` | battery voltage in the status row instead of the battery icon (`docs/features.md`) | combines with all; hooks the icon draw in `status_bar_paint` and the battery poll; 8 B RAM |
| `band220` | receives 200–286 MHz (1.25 m) in VFO and channels, in any region; PTT there is refused (`docs/features.md`) | combines with all; byte patches on the `region == 14` tests, no RAM |
| `novoiceid` | DMR voice goes out without the baseband chip's hidden per-chip ID; patches the boot loader the MCU sends the chip, for baseband 05NJ, 06PN, 07B5, 07BA and 07BF (on any other version nothing changes and the ID is still sent). Confirmed on air with 07BA | combines with all; data patches in the SCT3258 loader, no RAM |
| `dmrmodem` | the radio as a raw DMR modem: every received burst (header, data, CSBK, LC) goes to the host, and the host transmits bursts of its own; IP, texts etc. live in `tools/dmrmodem.py` (monitor, text messages, UDP, ping, TUN network adapter). Stock behaviour while no host tool runs | combines with all; hooks the baseband's frame store, data-call start and next-burst request; no USB hook (debug channel); 288 B RAM |
| `selfflash` | carries the buttonless flasher (`patches/selfflash/flasher.c`, pre-linked at 0x20003000 by `prebuild`) in flash; `tools/selfflash.py` calls its loader instead of uploading the flasher into mod RAM. Build it into every image you want to self-flash from | no hooks, no RAM; the loader must be the mod's first code |
