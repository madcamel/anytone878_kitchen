# tools/

Command-line tools for the radio and its firmware. Run them from the repo root, e.g.
`.venv/bin/python tools/radio.py info`. The full usage is at the top of each file; most also take `--help`.

**Day to day you need four:** `flash.py` (flash a build), `radio.py` (talk to the radio), `trace.py`
(understand a function) and `ren.py` / `globs.py` (name what you found).

**Looking for something?** `tools/find.py WORDS` searches these tools, the mods' own test scripts (`patches/mods/*/bench/`) and the
functions inside them, and names matches on other branches. `tools/find.py --list` shows every script. The selftest fails if a
file in `tools/` isn't listed here.

Marks: **TX** = can transmit, on the radio or a HackRF. **W** = writes to the radio's flash or saved settings.
**R** = the radio reboots at the end.

## Using the radio

Except for `flash.py` in bootloader mode, `scanlist.py`, and `radio.py info` / `dump` / `read`, these need the debug
channel, which every image built here has. The port is `/dev/ttyACM0`; set `D878_PORT` to change it.

| Tool | What it does | |
|---|---|---|
| `flash.py` | flash a firmware build; picks buttonless or bootloader mode itself | W R |
| `radio.py` | the general tool: dump the NAND, peek / poke / call, press keys, read the screen, list mods. `info`, `dump` and `read` reboot the radio; `key` and `call` can do anything, including key the transmitter | TX R |
| `scanlist.py` | show scan lists, or set their Revert Channel (stock PC link) | W R |
| `scope.py` | spectrum waterfall in the terminal, using the radio's own receiver | |
| `txaudio.py` | transmit a WAV file or spoken text over USB, no audio cable | TX |
| `kiss.py` | control the `tnc` mod: on/off, status, send and receive packets | TX |
| `dmrmodem.py` | the radio as a DMR modem (`dmrmodem` mod): monitor, text messages, UDP, ping, network adapter | TX |
| `watchdog.py` | restart the radio from the PC, set its clock; in scripts, `Guarded()` instead of `Radio()` makes a hung radio power cycle itself | R |
| `taskmap.py` | every RTOS task on the running radio and the calls it waits in | R |
| `selfflash.py` | back end of `flash.py`, plus developer commands; to flash, use `flash.py` | W R |

## Reverse engineering the main firmware

These need the Ghidra service (`scripts/ghidractl start`), except those marked *offline*. Most also
work on the DMR baseband chip's firmware: `scripts/sct main trace 0834`.

| Tool | What it does |
|---|---|
| **Look** | |
| `trace.py` | start here: a function's callers, callees, globals and decompile in one go |
| `xrefs.py` | who reads, writes or calls something, by name or address |
| `fnprofile.py` | guess what an unnamed function is about from its callees, strings and menus |
| `topunnamed.py` | unnamed functions ranked by number of callers: what to name next |
| `decr.py` / `dec.py` | decompile: in full / only the first N lines, compact |
| `disas.py` | disassembly of a function |
| `ramref.py` | who touches a RAM address, including as a field of a struct (`-r`) |
| `callsweep.py` | every call to a function, with its constant arguments |
| **Name** (saved in `annotations/`) | |
| `ren.py` | rename functions; run `names_snapshot.py` afterwards |
| `check_names.py` | fails on unnamed functions and globals in docs, code and annotations (part of the selftest) |
| `names_snapshot.py` | save the project's function names and boundaries |
| `globs.py` | name RAM globals |
| `note.py` | add a comment |
| **Extract tables and caches** | |
| `dump.py`, then `showrange.py` | save every decompile to `work/cache/` for grepping; view an address range of it (*offline*) |
| `menumap.py` (*offline*), then `menuxref.py` | find the menu tables, then the functions that use them; `fnprofile.py` needs both |
| `raminit.py` | rebuild the RAM contents at startup (*offline*) |
| `sctfields.py` | list every packet the firmware sends to the baseband chip |

## Probing the chips

| Tool | What it does | |
|---|---|---|
| `at1846_survey.py` | RF chip (AT1846S): read all registers and see which change | |
| `at1846_noise.py` | RF chip: change registers and measure the effect on receiver noise (audio spectrum, RSSI); `--state` prints all registers. Receive only | |
| `codec_probe.py` | audio codec: read its registers (needs baseband 05NJ; 07BA refuses the reads) | |
| `nandmap.py` | NAND: block marks and the bad-block table | |
| `sctprobe.py` | baseband chip (SCT3258): which digital modes its firmware accepts | R |
| `sct_peek.py` | baseband chip: read, write and call into its memory (RAM only; a bad write can crash the chip) | |
| `sct_run.py` | baseband chip: run our own code on it, in RAM only; `rehearse` needs no radio. Don't key the radio afterwards, restart it first | R |
| `sct_compare.py` | baseband chip: check the emulator against the real chip, instruction by instruction | R |
| `zsp400asm.py` | assembler for the baseband chip's processor (offline) | |
| `sct_flash.py` | baseband chip: back up its flash, update its firmware, verify (radio in baseband update mode) | |
| `sct_fwunpack.py` | unpack a baseband firmware update file (offline) | |

## Signal work: APRS, AIS, DMR

Decoders and test gear behind the mods. The AIS mod's own measurement scripts are in `patches/mods/ais/bench/`.

| Tool | What it does | |
|---|---|---|
| `afsk1200.py` | APRS: decode WAV files; reference for the `aprs_rx` and `tnc` demodulator | |
| `aprscap.py` | APRS: record received bursts (`capture` mod); start it with `scripts/aprscapctl` | |
| `aprsrx.py` | APRS: status and last frames of the `aprs_rx` mod | |
| `ais.py` | AIS: reference codec; decodes WAV files | |
| `aisrx.py` | AIS: the receiver the `ais` mod implements, for recordings | |
| `aiscap.py` | AIS: record the radio's receive audio, no special mod needed | |
| `aistx.py` | AIS: simulated ships from a HackRF, on an amateur frequency | TX |
| `dmrsniff.py` | DMR: record a repeater's output and input with a HackRF and decode the bursts (receive only) | |

## Building blocks for your own script

`from radio import Radio`: `peek`, `poke`, `call`, `u8`, `u16`, `u32` take firmware names or addresses, e.g. `r.u32("rx_freq_a")`,
`r.call("chan_apply")`. Then, from `tools/kit/`:

| File | What it gives you | |
|---|---|---|
| `kit/chip.py` | `Chip(r)`: read and write the RF chip under its bus lock, RSSI, retune | |
| `kit/bench.py` | `quiet(c)`: dual watch and power save off, everything put back afterwards; `listen_on(c, MHz)` | |
| `kit/hackrf.py` | HackRF: FM tones, DCS, plain carriers, Morse ID; transmit (amateur bands only) and record | TX |
| `kit/dmr.py` | DMR voice calls as samples for the HackRF, handheld or repeater | |
| `kit/__init__.py` | summary of the above | |

`patches/mods/ais/bench/soak.py` is a short example of the first two. A script that tests one mod goes in that mod's `bench/` folder.

## Not run directly

| File | What it is |
|---|---|
| `find.py` | finds tools and functions (see the top); `--check` is part of the selftest |
| `hcfg.py` | shared paths, ports and firmware hashes, with the environment variables that override them |
| `gh.py` | client for the Ghidra service |
| `zsp400emu.py` | small emulator for the baseband chip's processor |
| `sct_asm/sct_ram.s`, `sct_asm/zsp_crc16.s` | our code for the baseband chip, loaded by `sct_run.py` |
| `sct_asm/sct_probe.s` | instruction tester used by `sct_compare.py` |
| `ais_eq25k.json` | equalizer weights for `aisrx.py` and the `ais` mod |
