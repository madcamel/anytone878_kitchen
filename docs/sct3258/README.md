# SCT3258 baseband firmware notes

The D878UV does its DMR work on a second processor, not the main MCU: the SICOMM **SCT3258TD**
baseband chip, which also holds the AMBE+2 voice codec. The MCU drives it over an 8-bit HPI bus
(packet protocol in `docs/ref/SCT3258/`). This directory is about the code that runs *on the
SCT3258 itself*.

This is reverse engineering of a radio we own, to understand how it works and to see what custom
firmware would take. It is almost all static analysis; the one tool that talks to the live chip
(`tools/sct_peek.py`) does so over the normal programming cable. Vendor firmware images are
copyrighted and are never committed — every tool takes the image path as an argument.

**Version:** names, addresses and mechanisms here and in `annotations/sct3258/` describe `V2.01.07BA`, the
update BridgeCom ships for the D878UV. Anything tested on hardware says with which version. What changed
since `V2.01.05NJ`, with the addresses that moved, is in [VERSIONS.md](VERSIONS.md).

## What runs where

- **AT1846S** (the RF chip): RF and FM demodulation. The SCT3258 never sees RF — it gets
  discriminator audio through the codec.
- **SCT3258**: all the DMR signal processing — symbol timing, 4FSK slicing, sync, the slot/burst
  state machine, every FEC and CRC in both directions, and AMBE+2 encode/decode.
- **MCU**: the higher layers — contacts, talkgroups, SMS/GPS, roaming, screen, codeplug. For voice
  it mostly just gets events (caller/target IDs, sync, sync-lost) and opens the speaker; the chip
  plays the audio itself.

## Can it do IMBE / P25? (short answer)

- The modem is plain DSP and already runs at P25's symbol rate. P25 **receive** looks reachable by
  replacing the receive filter taps and sync patterns; P25 framing and its FEC would be new code.
- The voice codec is **AMBE+2 only** — there is no IMBE on the chip. Adding IMBE would mean writing
  new code and adding about 780 words of tables, and the current voice buffers are too narrow for a
  144-bit IMBE frame. More in [INTERFACE.md](INTERFACE.md).

## Other digital modes

- The chip rejects NXDN, DCR and dPMR mode packets (`17 06`; `tools/sctprobe.py`, checked with `V2.01.05NJ`). An accepted
  field 0x77 proves nothing: TYPE is ignored there.
- Receive route for another mode: demodulate on the MCU from PC0, then `VOCODER_IO_SET` 8 and 36-byte `CHAN_D` packets into the
  chip's AMBE+2 decoder, as stock recording playback does (`sct_voice_io_start`).
- 4FSK transmit through PB9 is untested; it needs response down to a few tens of Hz.
- Don't boot loader variants 2 and 3: what they do is unknown, and they may write the chip's flash.
- A permanent change to the baseband goes into the loader inside the MCU image, as the `novoiceid` mod does.

## The DSP and the tooling

The chip's DSP is an **LSI/VeriSilicon ZSP400 "G1"** core: 16-bit words, little-endian, separate
code and data memories, word-addressed. It is not the ZSP "Nano"/G5 core that the one public Ghidra
ZSP module targets.

To analyse it with the same workflow as the MCU firmware:

- **`ghidra_zsp/`** — a Ghidra (SLEIGH) processor module for ZSP400 G1. It loads from the repo, so
  nothing is installed into the Ghidra tree. It does not model rounding, saturation,
  circular buffers, loads and stores in code memory or the shadow registers, so the decompiler does not show them:
  look for writes to `%fmode` and `%smode` in the listing, and use the emulator for exact results.
- **`tools/sct_fwunpack.py`** — unpacks a vendor `.hex` update image into per-stream code/data
  images and a record list. The image is stored scrambled per word; this reverses it (the
  descrambler is the chip's own boot loader, read out of the firmware). `selftest` checks it against
  the chip's own unpack code in emulation.
- **`tools/zsp400emu.py`** — a small ZSP400 interpreter used to check the unpacker and run short
  routines.
- **`scripts/sct`** — the front end. `scripts/sct bootstrap` builds the Ghidra project
  (`work/ghidra_sct_07BA`, ~25 s) from the image `scripts/get_firmware.py --download sct` fetches;
  `scripts/sct start|stop|status` runs its service (:8083); then `scripts/sct PROG TOOL args…` runs any `tools/*.py` against a
  baseband program, e.g. `scripts/sct main trace 0834`. Code addresses are bare hex words; data
  memory is `d2192` or `data:2192`.

Annotations live in `annotations/sct3258/<prog>/`, shared with collaborators like the MCU ones.

### The five programs (memory states)

The chip boots a main app, then loads modem/vocoder overlays into RAM from its flash, so there is no
single memory image — the project keeps one Ghidra program per state:

| program | what it is |
|---|---|
| `main` | the DMR application (normally booted), with the block-coder overlay it loads once |
| `voc`  | `main` plus the full AMBE+2 overlay resident |
| `fac`  | `main` plus the partial AMBE+2 overlay |
| `alt`  | the dPMR application |
| `boot` | the boot loader / flash programmer |

Use `voc`, not `fac`, to read vocoder code.

## Firmware architecture

No operating system. Start-up at `0800` zeroes bss and calls `main` at `0834`, which then loops
forever:

```
while (1) { sched_run_one_task(); poll_host_events(); }
```

- **`sched_run_one_task` (1ef2)** — a simple cooperative scheduler over a 32-entry task table
  (`d2f3b`); pending bits pick the next task, lowest first.
- **`poll_host_events` (140a)** — handles packets arriving from the MCU over the host port.
- **`isr_audio_sample` (02fc)** — the one time-critical interrupt, once per codec sample (24 kHz;
  480 samples make one 20 ms frame). It queues the modem/vocoder tasks each frame.

## Reading and writing the chip's data memory (FID 3F)

Host-packet field `0x3F` lets the MCU read and write the chip's **data** memory while the normal app
is running. `tools/sct_peek.py` uses it — peek / poke / call, the same vocabulary `tools/radio.py`
uses for the MCU — and it is confirmed on D878UV hardware with 05NJ. It asks the chip for its
version first, because most addresses differ between versions. Because it reaches data memory, it can read and
adjust filter coefficients, sync tables, and the code-pointer tables (the task table and
field-handler tables), which is enough to retune the modem or point a task at code already on the
chip, without reflashing. The field itself cannot write code memory, which is a separate space.
Addresses are not range-checked, so a bad write can crash the chip; that is a hazard to handle, not
a security claim. Per-field detail is in [INTERFACE.md](INTERFACE.md).

## Updating the chip's firmware

`tools/sct_flash.py` does what the vendor's Windows tool (SCT_PORT) does, plus a backup and a read-back
check. `scripts/get_firmware.py --download sct` gets the image. Tested on D878UV hardware.

1. Radio off; hold `#` and the orange key, switch on: "WARNING This is Boot Mode for Sct!!!". Plug in USB
   after that. If `sct_flash.py probe` gets no reply, repeat this step.
2. `tools/sct_flash.py flash --yes`, about two minutes. Keep the radio on until it says `done`.
3. Switch off and on; `tools/sctprobe.py` prints the running version.

How it works: in this mode the MCU only relays USB to the chip's HPI bus (`sct_pc_passthrough`), and the chip
runs its own updater from flash `3:9000` (it reports `V2.01.06PE`). The updater is in no update image and the
tool refuses one that would touch it, so a failed update should be repeatable (not tested).

- Hex files use chip addresses: a length-0 type-4 record holds the bank in its *address* field.
- Fields: `93 (type<<1|1)` opens a session and erases one region (type 0 erases nothing; needed before reads
  too), `93 00` ends it. `94 [addr24] [n] [data]`, TYPE 03, writes up to 254 bytes; TYPE 23 without data reads.
  Reads below `0:0100` are refused (`17 06`). Region erase types: `ERASE` in the tool.
- Writes run with parity on (`16 01`): each packet then ends in `2F` and an XOR over length, TYPE and body.

## Getting new DSP code onto the chip

- **FID 3F** (above): data memory only, live, no reboot.
- **Boot-loader records**: code and data memory, at reset. The MCU supplies the loader's first 1024
  words at every boot, so a modified loader loads the stock app from flash, adds our code, then starts
  the app. This works on hardware with 07BA (`tools/sct_run.py`, `INTERFACE.md` §6): the chip boots normally,
  runs our code when the MCU calls it, and nothing is written to flash. Keying the radio after such a reboot hangs
  the MCU, with the stock loader too. The mod `novoiceid` puts a patched loader in the MCU image instead, so the
  chip gets it at every normal boot; that transmits fine.
- **From the running app**: `ram_write_words` (2a4e) writes code RAM when its last argument is 0. It
  sets `%smode` bit 4, which sends the stores to code memory; the vocoder overlay loader uses it every
  time it runs. Nothing exposes it to the MCU; `code_write` in `tools/sct_asm/sct_ram.s` is our equivalent, so
  with `sct_run.py`'s boot done, new functions can be loaded and called without another reset.

The firmware image is stored scrambled per word (several schemes, all reproduced in
`tools/sct_fwunpack.py`); code you author yourself can use the loader's plain, unscrambled record
class.

### Memory budget

- **Code RAM** is full once the vocoder is loaded. A receive-only P25 mode can reuse the encoder half,
  `cd50`–`f7db` (10,892 words): only encoder code calls into it. The analog overlay uses the same
  space. `0088`–`02d2` (587 words) is the app's debug monitor, reached only from the debug interrupt: free for our
  code. `fb1c`–`fb47` looks empty in the image but is not free: the app still calls the loader's record
  routines there to unpack its overlays, and a boot with our code over them gets no reply. An app without DMR would free roughly 12,800 words more.
- **Data RAM** appears to be 32K words (sampled addresses from `d8000` up all read `ffff`; 05NJ hardware).
  In 07BA nothing in the image refers to data between `d6ae2`, the end of the analog mode's variables, and the
  stack, which grows down from `d7b7e`. How deep the stack gets has only been measured with 05NJ: about
  `d7384`, with `d6aa2`–`d7383` still holding power-up noise. So `d6ae2` up to somewhat below `d7384` should
  be free in 07BA; check it on hardware first. `d5cb0`–`d6ae1` belongs to analog mode and is probably reusable
  in a digital-only mode.
- **Chip flash**: the dPMR app at `6:8000` is about 88 KB and the radio never starts it, so its slot
  could store a P25 app, started with loader variant 3. It is storage, not extra RAM, and switching to
  it restarts the chip. The updater can write that slot (see above).
- **Time**: the receive task's latest finish since boot (`d32ac`) was 107 of the frame's 200 ticks
  (10.7 ms of 20) with 05NJ. Whether that included DMR voice decoding is not known.

## Modem and vocoder (for the IMBE / P25 question)

**Modem (`main`).** RX is `modem_rx_demod_20ms` (18e8): prefilter + RRC, timing recovery, a slicer
into a dibit ring; sync correlates against RAM pattern tables that decode to the ETSI words. TX maps
dibits to symbols through the same RRC. The FEC blocks are identified by structure — BPTC(196,96),
RS(12,9), Golay, QR, rate-¾ trellis, embedded-LC. Simulated P25 C4FM passes the stock RX
filters with reduced margin; replacing the 51 taps at `d2e9b` (prefilter kept) gave no symbol errors
at 14 dB SNR. TX uses the same taps, so they would have to be swapped for transmit. NID, deinterleave
and P25 FEC would be new code.

**Vocoder (`voc`).** AMBE+2 only, mapped end to end. The synthesiser has been run from hand-made
parameters in emulation, which pinpoints where an IMBE dequantiser would attach
(`ambe_params_decode` ad48 → `synth_10ms` 9054). An IMBE path could reuse the synthesiser,
interpolation (`bc5c`), the DCTs, the bit I/O and the Golay/PN pieces, but would need new f0/voicing/gain
coding, Hamming(15,11), 144-bit framing, about 780 words of IMBE tables, and wider voice buffers (the
current hand-off, at `data:0009`, is 72 bits). A table search found no IMBE tables resident on the chip.

## Open threads

- Not yet tried: changing a table the modem is actively using mid-run; our own code on the chip during DMR or analog traffic; calling it from the app's tasks
  instead of from the MCU; its cycle cost.
- Stack depth with P25 code added, and the cycle cost of DMR voice decoding.
- The `alt` (dPMR) field payloads.

## Tools (committed)

- `ghidra_zsp/` — ZSP400 G1 Ghidra processor module (SLEIGH).
- `scripts/sct` + `scripts/sct_bootstrap.py` — build and serve the baseband Ghidra project and run
  the RE tools against it.
- `tools/sct_fwunpack.py` — unpack a vendor `.hex` into per-stream images and record lists;
  `selftest`.
- `tools/zsp400emu.py` — ZSP400 interpreter: every instruction of the ZSP400 manual, no interrupts, peripherals or
  timing. Its docstring lists what is easy to get wrong when reading the firmware.
- `tools/zsp400asm.py FILE.s [ORG]` — assembler: the syntax of the Ghidra listing plus labels, `li`, `.org`, `.word`,
  `.equ`; firmware names are known. `tools/sct_asm/zsp_crc16.s` is an example, tested in the emulator and on the chip.
- `tests/zsp400_test.py` — its tests: firmware routines with known answers and the manual's worked examples.
- `tools/sct_run.py` — boot the chip in the radio with our code (`tools/sct_asm/sct_ram.s`) in RAM and call it; `rehearse`
  does it all in the emulator.
- `tools/sct_compare.py` — runs 152 instruction forms, the branches and circular buffers on pseudo-random values on
  the chip and in the emulator (`tools/sct_asm/sct_probe.s`) and compares checksums. They agree. Not covered: cycles, interrupts,
  peripherals, sticky flags, a circular pointer that starts outside its buffer (there they differ). Run it after
  changing the emulator.
- `tools/watchdog.py` — makes the radio power cycle itself if a test hangs it.
- `docs/ref/zsp400_manual.pdf` / `.txt` — the ZSP400 architecture manual (`scripts/fetch_refs.sh`, not committed).
- `tools/sctprobe.py` — live query of the chip's firmware version and mode acceptance (reboots the
  radio).
- Shared MCU tools run against the baseband via `scripts/sct PROG …` (`trace`, `xrefs`, `decr`,
  `dec`, `disas`, `glob`, `note`, `ren`, `names_snapshot`).
