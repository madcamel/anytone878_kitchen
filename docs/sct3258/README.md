# SCT3258 baseband firmware notes

The D878UV does its DMR work on a second processor, not the main MCU: the SICOMM **SCT3258TD**
baseband chip, which also holds the AMBE+2 voice codec. The MCU drives it over an 8-bit HPI bus
(packet protocol in `docs/ref/SCT3258/`). This directory is about the code that runs *on the
SCT3258 itself*.

This is reverse engineering of a radio we own, to understand how it works and to see what custom
firmware would take. It is almost all static analysis; the one tool that talks to the live chip
(`tools/sct_peek.py`) does so over the normal programming cable. Vendor firmware images are
copyrighted and are never committed — every tool takes the image path as an argument. Our radio
runs `V2.01.05NJ`.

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

## The DSP and the tooling

The chip's DSP is an **LSI/VeriSilicon ZSP400 "G1"** core: 16-bit words, little-endian, separate
code and data memories, word-addressed. It is not the ZSP "Nano"/G5 core that the one public Ghidra
ZSP module targets.

To analyse it with the same workflow as the MCU firmware:

- **`ghidra_zsp/`** — a Ghidra (SLEIGH) processor module for ZSP400 G1. It loads from the repo, so
  nothing is installed into the Ghidra tree.
- **`tools/sct_fwunpack.py`** — unpacks a vendor `.hex` update image into per-stream code/data
  images and a record list. The image is stored scrambled per word; this reverses it (the
  descrambler is the chip's own boot loader, read out of the firmware). `selftest` checks it against
  the chip's own unpack code in emulation.
- **`tools/zsp400emu.py`** — a small ZSP400 interpreter used to check the unpacker and run short
  routines.
- **`scripts/sct`** — the front end. `scripts/sct bootstrap` builds the Ghidra project (~25 s);
  `scripts/sct start|stop|status`; then `scripts/sct PROG TOOL args…` runs any `tools/*.py` against a
  baseband program, e.g. `scripts/sct main trace 0834`. Code addresses are bare hex words; data
  memory is `d2192` or `data:2192`.

Annotations live in `annotations/sct3258/<prog>/`, shared with collaborators like the MCU ones.

### The five programs (memory states)

The chip boots a main app, then loads modem/vocoder overlays into RAM from its flash, so there is no
single memory image — the project keeps one Ghidra program per state:

| program | what it is |
|---|---|
| `main` | the DMR application (normally booted) |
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

- **`sched_run_one_task` (1e2a)** — a simple cooperative scheduler over a 32-entry task table
  (`d3022`); pending bits pick the next task, lowest first.
- **`poll_host_events` (1390)** — handles packets arriving from the MCU over the host port.
- **`isr_audio_sample` (02de)** — the one time-critical interrupt, once per codec sample (24 kHz;
  480 samples make one 20 ms frame). It queues the modem/vocoder tasks each frame.

## Reading and writing the chip's data memory (FID 3F)

Host-packet field `0x3F` lets the MCU read and write the chip's **data** memory while the normal app
is running. `tools/sct_peek.py` uses it — peek / poke / call, the same vocabulary `tools/radio.py`
uses for the MCU — and it is confirmed on hardware. Because it reaches data memory, it can read and
adjust filter coefficients, sync tables, and the code-pointer tables (the task table and
field-handler tables), which is enough to retune the modem or point a task at code already on the
chip, without reflashing. The field itself cannot write code memory, which is a separate space.
Addresses are not range-checked, so a bad write can crash the chip; that is a hazard to handle, not
a security claim. Per-field detail is in [INTERFACE.md](INTERFACE.md).

## Getting new DSP code onto the chip

- **FID 3F** (above): data memory only, live, no reboot.
- **Boot-loader records**: code and data memory, at reset. The MCU supplies the loader's first 1024
  words at every boot, so a modified loader should be able to load the stock app from flash, add our
  code, then start the app. Not tried yet.
- **From the running app**: `ram_write_words` (2aaa) writes code RAM when its last argument is 0. It
  sets `%c15` bit 4, which sends the stores to code memory; the vocoder overlay loader uses it every
  time it runs. Nothing exposes it to the MCU, so it needs a small routine of ours on the chip first.

The firmware image is stored scrambled per word (several schemes, all reproduced in
`tools/sct_fwunpack.py`); code you author yourself can use the loader's plain, unscrambled record
class.

### Memory budget

- **Code RAM** is full once the vocoder is loaded. A receive-only P25 mode can reuse the encoder half,
  `cd50`–`f7db` (10,892 words): only encoder code calls into it. The analog overlay uses the same
  space. An app without DMR would free roughly 12,800 words more.
- **Data RAM** appears to be 32K words (sampled addresses from `d8000` up all read `ffff`).
  `d6aa2`–`d7383` (2274 words) is free: on a running radio it still held power-up noise, unchanged
  between two reads. The stack grows down from `d7b7e` and had reached about `d7384`, so stay well
  clear of the top of that range. `d5cb0`–`d6aa1` belongs to analog mode and is probably reusable in a
  digital-only mode.
- **Chip flash**: the dPMR app at `6:8000` is about 88 KB and the radio never starts it, so its slot
  could store a P25 app, started with loader variant 3. It is storage, not extra RAM, and switching to
  it restarts the chip. Writing the chip's flash is untested.
- **Time**: the receive task's latest finish since boot (`d3538`) was 107 of the frame's 200 ticks
  (10.7 ms of 20). Whether that included DMR voice decoding is not known.

## Modem and vocoder (for the IMBE / P25 question)

**Modem (`main`).** RX is `modem_rx_demod_20ms` (18be): prefilter + RRC, timing recovery, a slicer
into a dibit ring; sync correlates against RAM pattern tables that decode to the ETSI words. TX maps
dibits to symbols through the same RRC. The FEC blocks are identified by structure — BPTC(196,96),
RS(12,9), Golay, QR, rate-¾ trellis, embedded-LC. Simulated P25 C4FM passes the stock RX
filters with reduced margin; replacing the 51 taps at `d2f83` (prefilter kept) gave no symbol errors
at 14 dB SNR. TX uses the same taps, so they would have to be swapped for transmit. NID, deinterleave
and P25 FEC would be new code.

**Vocoder (`voc`).** AMBE+2 only, mapped end to end. The synthesiser has been run from hand-made
parameters in emulation, which pinpoints where an IMBE dequantiser would attach
(`ambe_params_decode` ad48 → `synth_10ms` 9054). An IMBE path could reuse the synthesiser,
interpolation, the DCTs, the bit I/O and the Golay/PN pieces, but would need new f0/voicing/gain
coding, Hamming(15,11), 144-bit framing, about 780 words of IMBE tables, and wider voice buffers (the
current hand-off is 72 bits). A table search found no IMBE tables resident on the chip.

## Open threads

- Not yet tried: changing a table the modem is actively using mid-run; running custom code; whether custom boot-loaded code can coexist with the stock app.
- Stack depth with P25 code added, and the cycle cost of DMR voice decoding.
- The `alt` (dPMR) field payloads, and the type-17 overlay in later images.

## Tools (committed)

- `ghidra_zsp/` — ZSP400 G1 Ghidra processor module (SLEIGH).
- `scripts/sct` + `scripts/sct_bootstrap.py` — build and serve the baseband Ghidra project and run
  the RE tools against it.
- `tools/sct_fwunpack.py` — unpack a vendor `.hex` into per-stream images and record lists;
  `selftest`.
- `tools/zsp400emu.py` — ZSP400 interpreter: integer, 32-bit and MAC ops, no Viterbi/dmac/circular
  buffers (ISA semantics in its docstring).
- `tools/sctprobe.py` — live query of the chip's firmware version and mode acceptance (reboots the
  radio).
- Shared MCU tools run against the baseband via `scripts/sct PROG …` (`trace`, `xrefs`, `decr`,
  `dec`, `disas`, `glob`, `note`, `ren`, `names_snapshot`).
