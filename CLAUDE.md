# Agent entry point (CLAUDE.md; AGENTS.md is a symlink to this file)

Firmware kitchen for the AnyTone AT-D878UV: build, flash, live-debug and reverse engineer its
firmware. The human owner points you at it and asks for things.

- **Read `OVERVIEW.md` first** (the dense map of the firmware and the harness; its own rules say how
  to keep it current), and `patches/mods/<name>/OVERVIEW.md` before working on that mod.
- `README.md` is the owner's pitch to humans: **don't edit it** unless asked. Agent-written docs go
  in `docs/` (`docs/setup.md`: setup and internals; `docs/features.md`: user guide per feature).
- Run Python as `.venv/bin/python` (`-I` for the builders), never the system python.
- Never commit firmware, builds or radio dumps (`firmware/`, `out/`, `work/` are git-ignored for
  that reason). The vendor firmware is copyrighted, and dumps hold personal data.

## Which tool

**Before writing any script, even a throwaway: check this table, then run `tools/find.py WORDS`** (it also finds the mods' test
scripts, reusable functions, and work on other branches). If something almost fits, import or extend it. All tools: `tools/README.md`.

| To... | Use |
|---|---|
| read or write radio RAM, call firmware, press keys, see the screen | `tools/radio.py peek/poke/call/key/screen` (takes names from `annotations/`) |
| back up the radio's NAND | `tools/radio.py dump` |
| build, then flash | `patches/modbuild.py`, `tools/flash.py` |
| try something that may hang the radio; restart it | `tools/watchdog.py` (`Guarded()` in place of `Radio()`) |
| understand a function; decompile it in full | `tools/trace.py`, `tools/decr.py` |
| see who calls, reads or writes X | `tools/xrefs.py`; struct fields: `tools/ramref.py -r`; calls with constant arguments: `tools/callsweep.py` |
| name a function or global, leave a note | `tools/ren.py` then `tools/names_snapshot.py`; `tools/globs.py`; `tools/note.py` |
| do any of that on the DMR baseband firmware | `scripts/sct main trace ADDR` (any tool name) |
| read or change baseband chip memory; run own code on it | `tools/sct_peek.py`; `tools/sct_run.py` |
| measure what an RF chip register does | `tools/at1846_noise.py`, `tools/at1846_survey.py` |
| record the radio's receive audio | `tools/aiscap.py` |
| transmit from the HackRF (**owner's go-ahead**) | `tools/kit/hackrf.py` (tones, DCS, carriers, Morse ID), `tools/kit/dmr.py` (DMR calls); AIS: `tools/aistx.py` |
| transmit audio from the radio (**owner's go-ahead**) | `tools/txaudio.py` |
| receive or send DMR data; decode DMR off the air | `tools/dmrmodem.py`; `tools/dmrsniff.py` |
| drive the scope mod and get a picture of its screen | `patches/mods/scope/bench/scopeview.py` |
| test | the mod you're changing: `patches/modbuild.py MOD`; docs and host tools: `scripts/selftest.sh --quick`; everything, once before merging: `scripts/selftest.sh` |

In your own script (one-offs: `PYTHONPATH=tools .venv/bin/python FILE`), build on `radio.Radio()` (`peek`, `poke`, `call`, `u32`... take firmware names: `r.call("chan_apply")`) and
`tools/kit/`: `chip` (RF chip under its bus lock), `bench` (borrow the radio, always give it back), `hackrf`, `dmr`. Scripts that
test one mod go in `patches/mods/<mod>/bench/`. A script left in `out/` or `work/` at the end of a session is either moved there
(or to `tools/`) with a docstring, or deleted.

## Bootstrapping a fresh checkout

Run `scripts/setup.sh`, or `scripts/setup.sh --re` if the owner wants reverse engineering (Ghidra). It
does only what's missing, so it's also the way to check or repair a setup; it ends with the self-test's
ALL PASSED. What it can stop on:

- **System packages** (python3 3.10+, clang-14, curl; for `--re` a JDK 21 and unzip): ask the owner before
  installing anything with sudo.
- **Firmware:** downloaded from the distributor and checked by hash. If that fails, their site changed:
  look for V4.00 on the pages in `firmware/README.md`, or ask the owner for the vendor package (zip or
  folder) and pass it to `setup.sh`. Update the URLs in `tools/hcfg.py`. The hashes don't change: other
  versions won't work.
- Ghidra rejects project paths that have a component starting with `.`.

Then:

- `patches/modbuild.py <mods…> selfflash` builds flashable images. `scripts/fetch_refs.sh` gets the
  datasheets.
- **Radio:**
   - The cable shows up as `/dev/ttyACM0`; the user needs `dialout` group access.
   - Back up the NAND before the first flash: `tools/radio.py dump`.
   - The first flash goes through the bootloader (`tools/flash.py out/<build>` prompts for
     PTT+PF3). Once the radio runs an image with `selfflash`, flashing is buttonless.

## Working rules that bite

- Anything that transmits needs the owner's go-ahead: their license, their callsign. Before keying,
  check the frequency, the repeater offset and the channel mode.
- Don't send keys or retune while the owner may be using the radio. RAM pokes are temporary;
  NAND writes are not.
- Name what you learn as you go, also during mod work (`tools/ren.py`, `tools/globs.py`; rules in
  OVERVIEW). `annotations/` is shared with collaborators: commit it as you go.
