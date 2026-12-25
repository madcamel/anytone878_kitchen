# SCT3258 ↔ MCU interface, mapped from firmware

The host-packet interface of the `V2.01.05NJ` baseband's `main` (DMR) app, read out of both sides' firmware
(chip: `scripts/sct main|alt|boot …`; MCU: the stock D878UV V4.00 project). This is the mechanism;
`docs/ref/SCT3258/OPCODE_FIELD_MAP.md` is the vendor-spec view and the two now agree except where
noted under "Corrections" at the end. Claims here were read in code unless tagged *(inf)*. FID 3F read
and write are **confirmed on a live chip** (§7); everything else is static only.
The dPMR app (`alt`) is only summarised (end of §2).

Addresses: chip code words are bare hex (`7aaa`), chip data memory is `dXXXX`, MCU addresses are
32-bit (`0808xxxx`). Field names and the frame format come from `OPCODE_FIELD_MAP.md`.

## 1. Transport (chip side)

- **Two host ports**, chosen by `d2197`: `0` = polled "fb" port (`Datafb00` TX / `Datafb01` RX,
  status `Datafb02`: b10 RX-ready, b11 TX-ready); nonzero = DMA-ish "fa" port (`Datafa30` data,
  status `Datafa36`, control `fa32/33/34`, `f81x/f837/f840`). The D878UV uses the fb port. *(fa bit
  meanings inf.)*
- **RX ISR `isr_host_rx` (059e)** is a word state machine on `d1c5c`, keyed on a lead opcode (high
  byte): `a880` arm inbound, `a781` disarm, `a382` 2-word control (dropped), `a583` store-one-word,
  `a984` begin outbound-echo capture (host reading our reply), `61a9` post a canned wake event.
  Inbound bytes fill the ring `d1c62…d1eec`; `host_events|1` is posted per packet.
- **A TYPE-4 program record reaching the running app is skipped in the ISR** (pointer += 0x288) and
  never programs memory. Code RAM is written by the `boot` program (§6) and by the app's own overlay
  loader (§5).
- **`host_rx_dequeue_packet` (285e):** finds lead byte `0x61`, reads the 2-word header,
  `payload = ((lenhi|lenlo)+1)>>1` words. **LEN above 0x50e (1294 bytes) is answered `17 02`** by the
  parser. Above 0x28a payload words the dequeue also returns early without advancing the ring pointer, so
  the oversize packet is not consumed. Empty ring → −1.
- **TX:** `host_tx_packet` stages into the `d1ef4…` ring; cap `d1ef0+len+1 < 0x28b`; overflow →
  `host_tx_overflow_restart` (783e) drops the buffer and restarts the TX engine. `isr_host_tx` (0432)
  drains one word per IRQ.
- **Parser `host_packet_parse` (7aaa):** word0-low `0x61` marker, `word0-hi|word1-lo` = LEN, TYPE in
  `d217f`. Routing uses only: **b7** (AMBE bypass → `17 0D` if a vocoder is loaded (`d0168`≠0), else
  `83a4`, a bare `ret`: no reply), **b6** (codec bypass → I²C passthrough `7a2a`, one write per byte pair, `17 07` on NAK,
  `17 05` on odd LEN), **(TYPE&7)==4** (program → dropped), **b5** = read (pick R-handler `d15d8[i]`
  vs W-handler `d1658[i]`), **b4** = far. The DMR/dPMR/NXDN nibble is otherwise ignored — which is
  why a bogus TYPE "works".

### Dispatch rules (apply to every field)

- **Descriptor `d16d8 + 3i` = `[FID][write length incl. FID][read-request length incl. FID]`.** The
  third word is a *length*, not an access code — `field_dispatch`/`7a6c` add it to the read cursor
  (e.g. 3F=3, 1E=2, 6A=4). *(This corrects the README.)*
- **Gate `d1858[FID]`:** bit0 blocks writes, bit1 blocks reads → `17 0E`. **Not always 0:**
  `field_gates_analog_only` (2adc) sets both bits on `06 26 3C 3D 42` and read-only on `05 39`.
  `VOCODER_SEL` of a voice codec (type <0x10) calls it with 3; `VOCODER_SEL 0x10` (analog) and boot
  clear it. Reason: those handlers live in code (`cd50+`) that the AMBE+2 overlay overwrites — so
  **every analog field answers `17 0E` while AMBE+2 is loaded.**
- **Error remap:** any handler result other than `{0, 0D, 0E, 10}` becomes `17 06`. This includes
  "field too short" (internal 5). A plain `<FID> 05` is sent when a variable-length field's own count runs
  past LEN.
- **Not activated:** if `license_check` left `chip_activated` (`d2192`) = 0, every field except `38`
  returns `17 0C`. A license blob that does not decrypt gives the all-ones default and counts as activated;
  one that decrypts but whose serial does not match the chip's leaves it not activated. Which case our chip
  is in is unread (`23 34` returns the license word).
- **Unknown FID → `17 04`.**

## 2. Field table (chip handlers, 05NJ `main`)

Len columns are the descriptor's write/read lengths incl. FID. "payload" is bytes after FID as the
handler parses them. u16 = big-endian. Stub = `mov r4,1; ret` → `17 06` (05, 42, 6D are a bare `ret`, which
leaves a nonzero argument in r4: also `17 06`). "W" = write, "R" = read.

| FID | name | handler | payload / effect | notes vs map |
|-----|------|---------|------------------|--------------|
| 00 | — | 4bd8 | ignored, ACK 0 no-op; read → `06` | undocumented, harmless |
| 01 | CHAN_D | 4b72 | `[n][n B]` into decode buffer `d2afc+bank*0x30` (ping-pong `d3b79`); **`[FF][opt]`** = config: opt b0 → 12-byte frames (9+3 FEC-tag bytes), b1 → 3 frames/packet else 4 (`d4022`) | **`FF` form & frame-count undocumented**; `n` **not bounds-checked** (>48 spills, >96 leaves buffers) |
| 02 | VOCODER_CMODE | 2d70 | `d3e19`, dflt 0x08. b0 AGC, b1 tone det, b3 noise-suppr, **b4=1 turns AMBE FEC OFF** (raw bits), b7 → `15b7/8` | b2/b5/b6 meaning unsettled *(inf)* |
| 03 04 09 11 13 28 3a 3b 40 44–4b 52–67 73–75 80–82 90–95 | — | stub | W and R → `17 06` (R of 65/66 → `17 0D`) | 3B/73 have MCU senders but are stubs here; `alt` implements many of these |
| 05 | AFC_CONFIG | stub | → `17 06`; read gated | SCT3700 only |
| 06 | COMPANDER | e45e | `[interval][u16 tx_ref][u16][u16]` → `d62dx` | analog only → `0E` with AMBE |
| 08 | VOCODE_TONE | 2c16 | `[cfg][tone][amp](+u16 freq if cfg b2)` → `d3e16`; freq used only with an external vocoder, parsed-and-dropped for AMBE+2 | read returns `[cfg][tone][amp]` |
| 0a | ANALOG_FEATURE | 4ccc | u16: b2 MSK, **b8 DTMF-det, b9 DTMF-after-deemph** (both read by analog RX) | bits 0/1/3 of the map are not read |
| 10 | VOCODER_SEL | 2b4a | `[type]`: 1/3/4/6 are license-gated; clears tone/carrier/auto state, sets `process_mode`, sets gates, loads the overlay whose trailer carries that type (§5). `4` AMBE+2, `10` analog, **`0C` = reload only the AMBE+2 half that analog overwrites; reported active type is 4**. `FF` = set `d0168=FF` only, no load | → `0D` if unlicensed or load fails; read `[d0168]` |
| 12 | VOCODER_INI | 4bda | `[any]` → re-inits enc+dec | always 0 |
| 14 | CHIP_RESET | 4c74 | sets bit15 of `%c9` = soft reset *(inf)* | |
| 15 | CHIP_LOWPWR | 4bda | `[mode]`: b5 ext-voc pin, b4 codec down, b3:0 1/2 stop work-mode, 3 periph off, 4 idle, 5 sleep (clocks gated, full reinit on wake), 6 halt | undone by a later write with b3:0=0 |
| 16 | PARITY_ENABLE | 2d70 | **parsed and ignored — no parity code in the parser.** Must be the last field: anything after it → `17 06`. A `2F xx` trailer is taken as SYNC_MISS_COUNT | the spec implies parity works; it does not |
| 17 | ACK_MESSAGE | stub(W) | write → `06`; read → `17 0F` | report-only in practice |
| 18 | WORK_MODE | 2c62 | `[mode][loops][debug]`: mode b3:0 (0 idle/1 rx/2 tx/3 duplex), b7 two-point off, **b5 modem-loop-en = skip all re-init if already set**; debug b3:0; f808 b3 set for debug 2 | read `[mode b3:0][modem<<4|audio][debug b3:0]` |
| 19 | CARRIER_READY | 4fae | `d4019`: b1:0 state, b2 mute, **b3 (chip SQ) assume carrier open & hold 7 frames**, **b5 (with CALL_OPTION SQ) 1=chip SQ off** | 0 stops RX, nonzero starts it |
| 1a | PROCESS_MODE | 4bda | `<0x80` stored unchecked; `≥0x80` needs analog vocoder (else `0E`). 0x80 analog; 0x81+ = m&0x7F + analog auto-detect, except 0x84 = 4 without auto. So 0x82 = L2+auto, 0x83 = easy+auto | no read |
| 1c | DEMOD_GAIN | 4ccc | u16 `d2591`, 0 = auto | read (len 1) returns **gain in use** `d2592`, not the setting |
| 1d | REPORT_FIELD | 4bda | `[mask]` → `d4025` (init 0x70) — **stored, no reader found.** The report filter actually used is CALL_OPTION byte o3 | **FID 1D has no effect on this firmware** |
| 1e | BER_REPORT | — | read `[dur]` (window max 30 s, 0=all); dur change clears counters | reply **11 B** `[valid][secs u16][errs u32][ppm u32]` — doc's "10" is wrong |
| 1f | ANALOG_TONE | 4da8 | `[ctrl][f11 f12 f21 f22 u16][a×4 u8][len1 len2 u16 ms]`; ctrl b7→MOD port, b6:0 repeats; **f11≥0x8000 selects a warble/sweep generator** | |
| 20 22 23 24 25 | dPMR call ctl | 54f6/2408 | **stub in `main`** | `alt` implements |
| 21 | CALL_STOP | 4e94 | analog: start tail/stop. **DMR L2: queues a terminator burst** (takes LC from current buffer, may be stale — prefer `43 02 09 LC`). PROCESS_MODE 1 rejects | works in DMR L2, not only easy mode |
| 26 | ANALOG_SUBAUDIO | e4fc | `[cfg][code](+u16 DCS/freq[+a1 a2])`; reports `30 26 [cfg&F8|status][code]…` | analog only → `0E` with AMBE |
| 27 | CALL_MATCH | none | **not in the table and emitted by no code path — does not exist on this firmware** | easy-mode concept only |
| 29 36 | (DMR_)GROUP_ID | 4e72 | **explicitly rejected both ways** | `alt` implements 29 |
| 2a | SCRAMBLER_SEED | 50b8 | `[0]` off; `[4][u16 seed]` (seed^0xF8F8, 16-bit repeating XOR over voice bits); **`[0x90][5..32 key B]`** stored but unused | type 1 (32-bit) rejected `0D`; key>32 `0D`, <5 `06` |
| 2b | MODEL_SEL | 4bda | b0 baud (1=4800, 0=2400 sym/s); b1/b3/b4 are stored to `d4018`/`d3640`/`d2ac0` but have no effect: b1/b4 have no reader, and b3 (2400-baud TX interpolator choice) is zeroed by `modem_tx_init` in the same handler | only b0 has effect |
| 2c | MOD_GAIN | 4ccc | u16 `d2a99`, dflt 0x0800 | |
| 2d | CODEC_SELECT | 2d38 | b3:0 picks I²C addr (1→0x30, 2→0x34, 3→0x20, other→none) + writes init table; **b4 inverts MOD out, b5 inverts speaker out** (explains codec `0x31`) | I²C fail → `17 06` |
| 2e | SET_I2C_ADDRESS | 2d70 | `d2191`; 2D overwrites it, so send 2E after 2D | |
| 2f | SYNC_MISS_COUNT | 4bda | `[n]` `d3fe4`, **default 3** (not 255) | |
| 30 31 32 | Q_PRO/HW/SW | — | read `[n][ascii]`: "SCT3928   ", "V2.01.02", "V2.01.05NJ" | |
| 33 | Q_CID_SN | — | read 3 B BCD customer + 5 B BCD serial | |
| 34 35 | — | — | **read-only, undocumented:** 34 → u32 license word (high half first); 35 → two 4-byte BCD license numbers | |
| 38 | — | 26b2 | len 0x31 blob, ignored (no-op 0) — **the only field accepted when not activated** | undocumented |
| 39 | DC_OFFSET | 513e | `[adcL adcR dacL dacR s16][gainL gainR u16]`; MOD path uses dacR/gainR | read gated |
| 3c | ANALOG_CONFIG | e490 | flags u8 + 5×u16 → analog params | analog only → `0E` |
| 3d | CTC_PARAM | 5438 | **22 B** CTCSS thresholds + 55 Hz tail cfg | **read is unsafe** (length/pointer unset → stack overrun, *(inf)*). The "VOX_ENERGY u16" form is too short → `17 06` |
| 3e | VOCODER_IO_SET | 4bda | `[b]` `d4024`: b2 demod→host, b3 dec-in from host, b5:4 enc-out, b6 mod-in from host (analog equivalents if licensed) | frames go out as `20 01 n…` (enc) / `30 01 n…` (demod-only) |
| 3f | READ_MEM | 2d9c (W) / 2dae (R) | **W `[addr u16][val u16]` → `*(data+addr)=val`; R `[addr u16]` → `[val u16]`. Any data address; the address is not range-checked.** | the custom-firmware lever (§7) |
| 41 | MODOUT_CONFIG | 53ea | `[s8 MOD delay][s8 → RX symbol-timing offset `d4056`][3 ignored]` | **byte 1 is an RX timing offset**, "reserved" in the doc |
| 42 | IQCOMP_COEF | 703e | stub (bare ret) | SCT3700 → `06`/`0E` |
| 43 | DIGC_DATA_FRAME | 4cb6→405a | the data path; see §4 | in PROCESS_MODE 0x80 it goes to the MSK writer `f302` instead |
| 4c | DIGC_FS1 | 50a0 | 6 B → `d1a94` test pattern for WORK_MODE debug 2 | 4D/4E/4F/5C share the handler but are rejected |
| 50 51 | DIGC_(CALLED/OWN)_ID_BIN | 4c7e | u24 **accepted then discarded — nothing stored**; TYPE b4 set → error; read → 3 uninitialised bytes | IDs travel only in the 43 LC |
| 68 | DIGI_MIC_GAIN | 4ccc | u16 `d3528`; **`[FF][nn]` = mute mic for nn×20 ms** and clear mic buffers | `FF` form undocumented |
| 69 | DIGI_SPEAKER_GAIN | 4ccc | u16 `d33b7` | |
| 6a | I2C_OPERATION | 4d3c/4d72 | W `[dev][reg][n][n B]`, R `[dev][reg][n]`, n≤30 | `06` on n>30 or NAK |
| 6b | MISC_GAIN | 52e8 | only the 3rd u16 (CTCSS/DCS RX gain) kept; p10 b4/b3:0 = manual DC trim | doc puts DC bits in p8 |
| 6c | SQ_LEVEL | 5318 | W `[s8 adj][--][--][intv][hiD loD hiA loA u16]` (0xFFFF pair disables that detector) | **read = 3×u16 detector energies** (noise, noise2, in-band), not the doc's `[NB][WB]` RSSI bytes |
| 6d | SPI_OPERATION | 6ef6 | stub (bare ret) | SCT3700 → `06` |
| 6e 76 7d 7e | DMR_SLC/FLC/ID_BCD | 3e34/3e32/3fe0 | **writes stubbed; 7D/7E/76 reads rejected** | FLC and ID-matching absent in this build |
| 6f | DMR_CALL_SLOT | 3ec0 | b7 TX, b6 take-TX-timing-from-RX, **b5 direct-TDMA (TS1/TS2 syncs), b4 same for RX sync search**, b3:0 slot | b5+b4 together rejected; TX+b5+slot0 rejected |
| 70 | EQUALIZER_FILTER | 5290 | `[b5 TX, b4 en, b1:0 filter 1-3][5×u16 biquad]` | **filter 0 writes through a stale pointer into parser state — never send** |
| 71 72 | — | f28c/f1ac | **stub in `main`, but in the overlay code range and NOT gated** | **never send with AMBE+2 loaded: jumps into vocoder code, likely crash** *(inf)* |
| 77 | DMR_CC | 4a9a | CC low 4 bits → header/EMB templates | read has no data source → garbage |
| 78 | DMR_CALL_START | 3dde | **analog TX start only** (PROCESS_MODE 0x80/auto + vocoder 16); DMR → error | **not a DMR call start** |
| 79 | DMR_CALL_OPTION | 3f34 | 5 B, see below | o0 b5 (IQ-RX) needs a license bit |
| 7a | DMR_OFFSET | 3e36 | **8 B**: `[s16 TX offset −719..720][u16 240..1200][s16 −60..60][s16 −60..60]`; out-of-range silently skipped; ignored while transmitting | **needs 8 bytes; the map's "5" is wrong** (doc's 9 incl FID is right) |
| 7f | DMR_SLOT_FOUND | report (3616) | not host-writable | |
| 00 1b 38 96 | — | `mov r4,0; ret` | W accepted and ignored; R → `17 06`, except 1B, which returns `[d3fe9]`. 90–95 are stubs (list above) | in `alt` too; nothing in the 90 range touches flash |

FIDs with no table entry (07 0B–0F 27 37 7B 7C 7F …) → `17 04`. 7F is report-only.

**`alt` (dPMR app)** has the same descriptor table with its own handlers. It implements 09 20 22–25 28 29
46 47 4B 52–57 5A 5F–62, which `main` stubs, and stubs the DMR set 6E 6F 76–7A 7D 7E. Payloads not mapped.

### DMR_CALL_OPTION 0x79 (the real report/behaviour control)

- **o0:** b7 random-fill idle slot; b6 SQ; b5 IQ-RX (licensed); b2 → sync correlator; b1:0 0=BS else direct; b3/b4 no reader.
- **o1:** b7 IQ-TX; b6 → RX slot filter for repeater bursts; b5:0 voice delay (if <0x28; forced 9/18 while encryption on).
- **o2:** b7:4 CACH verify count; b3:0 LC-header repeats (stored, never read).
- **o3 = repeat-report mask:** a burst is reported when its type changes, and again only if its bit is set — b0 LC header, b1 terminator, b2 CSBK, b3 idle, b4 SLC, **b5 report bad-CRC bursts**, b7 type-15. b6 = delay TX until slot timing known.
- **o4 (doc: reserved):** b0 slot-window logic; **b1 report reverse-channel bursts**.

## 3. Chip-initiated reports — `host_send_field` (77ac) callers

| builder | FID / TYPE | payload | trigger |
|---------|-----------|---------|---------|
| `host_send_new_event` 7bc6 | 1B / 30 | `[event]` | sync/carrier state |
| `report_ack_near` 7bda | 17 / 20 | `[code]` | command ACKs |
| `analog_tx_task` e5b6 | 17 / 20 | `[0x0A]` | TX finished (~400 ms after end) |
| `report_tone_near` 1ed6 / `_far` 1f0c | 08 / 20,30 | `[cfg][tone][amp]` | DTMF/tone detect |
| `report_analog_subaudio` 77d0 | 26 / 30 | `[arg]` | CTCSS/DCS found/tail |
| `report_voice_lc_header` 3580 | 77+43 / 30 | CC, prop 0x11/0x91, 9 B LC | voice LC header RX (L2 only) |
| `report_reverse_channel` 3912 | 77+43 / 30 | CC, prop 0x20/0xA0, 2 B | reverse-channel burst, only if CALL_OPTION o4 b1 is set and the value changed |
| `host_send_ambe_frame` 74e2 | 01 / 20,30 | `[n][n B]` | voice frames to host per VOCODER_IO_SET (§5) |
| `host_take_ambe_frame` 7536 | 01 / 20 | 1 B | ready for the next inbound CHAN_D packet |
| `report_slot_found` 3616 | 7F / 30 | `[bits]` | CACH/slot sync |
| `report_dmr_slc` 3710 | 6E / 30 | 4 B short-LC | BS short-LC decoded (dedup) |
| `dmr_rx_data_decode` 4748/405a | 43 / 20,30 | `[prop][len][payload]` | decoded data/voice burst up to MCU |
| BER read 515a | 1E / 23 | `[valid][secs][errs][ppm]` | response to `23 1E` |

**NEW_EVENT codes actually sent:** 0C/0D carrier on/off, 08 sync-lost (slot 1), **0x11 sync-lost
(slot 2)**, 01 bad-LC (easy mode), **0x10 analog detector** (e670, meaning unknown). **Events 4, 5,
14, 15 are never sent** — call-start is inferred from 7F and 77+43. (0x10/0x11 are undocumented.)

## 4. DIGC_DATA_FRAME 0x43 (TX path 405a)

`[prop][n][n B]`. Rejected `17 06` when: WORK_MODE < 2; PROCESS_MODE 3; wrong `n`; unknown type;
analog vocoder at first frame with no test mode. In PROCESS_MODE 0x80 none of this applies: `f302` takes
MSK data instead (prop low nibble 4 with b7 set, n 1–48).

- **prop & 0x30:** `00` data (type in b3:0); `10` voice (n=9 LC, PROCESS_MODE 2 only, starts
  superframes); **`20` = standalone reverse-channel burst (n=2, 11 bits, undocumented)**; `30`
  accepted, no-op. prop b7/b6 ignored on TX.
- **payload by data type:** 0 PI **rejected**; 1 LC-hdr / 2 term = 9 B (RS(12,9)+BPTC, LC remembered);
  3 CSBK / 4 MBC-hdr / 6 data-hdr = 10 B (CRC-CCITT + BPTC); 5 MBC-cont / 9 idle = 12 B; 7/8/10 =
  12/18/24 B (rate ½ / ¾ / 1); **15 = CSBK-coded, slot type 15 (undocumented)**; 11–14 rejected.
- **Conflict with the MCU:** stock's encrypted-voice sequence (§8) sends `43 00 0A` (PI) and `43 1F 02`,
  which this code rejects (type 0; voice with n≠9). Unresolved: needs a live check of what the chip answers.
- **No raw/no-FEC type.** Rate-1 (type 10, 24 B) is the least-coded but only follows a type-6 header.
- **RX** reports as `30 77 cc 43 prop n data`, with prop b7 = slot 2, b6 = CRC error, b4 = voice LC,
  0x20/0xA0 = reverse channel.
- **Flow control:** no immediate reply; `20 43` for voice is sent at once, for data when the burst is
  encoded. **Two payload buffers, an event ring of 9, no overflow check → keep at most 2 unacked
  frames.** `20 17 0A` when TX has drained.

## 5. CHAN_D / AMBE hand-off (4b72 / 74e2 / 7536)

- FID `0x01`. Frame = **9 bytes (no FEC)** or **12 bytes (FEC)**; MSB-first, one byte per ZSP word
  (matches the modem's 72-bit slot). `d4022` frames (3 or 4) accumulate into one packet.
- `[FF][opt]` config frame sets frame size and count. Inbound (`host_take_ambe_frame`) feeds the
  decoder, gated by `VOCODER_IO_SET` dec-in-from-MCU. This is the recording/playback and
  software-encryption tap.

### Vocoder overlays

The overlay loader is the app writing its own code RAM: `overlay_copy_from_flash` (2944) calls
`ram_write_words` (2aaa: r4 dst, r5 src, r6 even word count, stack flag). Flag 0 sets `%c15` bit 4 around
the `stdu` stores, which sends them to code memory; nonzero stores to data. The boot loader's
`rec_store_chunk` (fb1c) is the same routine. `copy_dwords` (2ac0) uses bit 5 with the same flag,
presumably to read code memory *(inf)*.

`vocoder_overlay_load` (2a98 → 2a22 → 2944) tries seven flash addresses (`d3117+3i` = bank, offset high,
offset low: 1:8000 4:0000 5:4000 2:C000 5:1000 6:2000 6:8000) and matches the **type word in the stream's trailer**
(`ab85 <type>`). In the 05NJ image:

| flash | type | content |
|---|---|---|
| 1:8000 | `04` | full AMBE+2: code 8350–F7DB, data 4348–5457 |
| 2:C000 | `0C` | code CD50–F7DB only, word-identical to that part of type 04 |
| 4:0000 | `10` | analog code CD50+ and data 5CB0+ (what `main` boots with) |

Type 0C relies on the 8350–CD4F half still being resident, which is why stock selects `04` once at boot, then
`10`, and afterwards only switches between `0C` and `10`. The later images (06PN, 07xx) add a type `17` stream
at 5:1000, content not looked at.

## 6. Boot / flash protocol (`boot` program)

- Reset: MCU streams **1024 words** over HPI (the loader stub, runs at `0xF800`), then the loader
  boots the app from chip flash, or listens for records. Its first 28 words (`f800`–`f81b`,
  `boot_entry_descramble`) are plaintext and XOR the rest (`f81c`–`fbff`) with `04F2` in place.
- **Record source** = four function pointers in `boot_record_pump`: `flash_src_*` (SPI flash from byte
  address `000100`, command 3, words little-endian) or, if the first flash word is not `4353`,
  `hpi_src_*` (polls `fb02` b10, reads `fb01`; announces itself with `a984 0061 0002 0017`, i.e. `17 00`).
- **Debug monitor `dbg_monitor` (f81c):** register dump and data block read/write over the DSP's debug
  port (`%c31`), not HPI. Nothing in the loader calls it; how it is entered is unknown.
- **Record pump `boot_record_pump` (fa00):** reads a header word; accepts lead `a88x` (code) /
  `a78x` (data); reads count + addr; pumps the record in 0x80-word chunks via `rec_store_chunk`
  (fb1c), then decrypts **in place by class** (`class = header & 0xfe`):
  - **`0x80` → NO cipher, stored verbatim** (verified `fa71`–`fa77`: `and r7,r15; cmp r7,r11;
    bz` with r11 = 0x80 from `fa5c`, skips both decrypt calls).
  - `0x88` → LFSR (`fb48`).
  - `0x8a/0x8c` → DES (`fb9c`, standard DES, block routine `fe9e`; S-boxes `d7be8`, unpacked from
    `d7e98`; E `d7f18`, P `d7e78`, IP `d7fc0`, FP `d7e38`; `0x8a` applies only the FP table).
- **Records must have an even word count:** `rec_store_chunk` copies pairs and silently drops the last
  word of an odd-length record (emulated; no vendor record is odd).
- **Key consequence:** writing custom DSP code to chip RAM via the boot path **needs no cipher** —
  push plaintext class-`0x80` code / `0x81` data records. This happens at reset, but need not
  replace the app: the MCU supplies the stub, so it could pump the flash records, then ours over HPI, before
  the `a382` start record's jump (`fa92`–`fa98`) *(inf, not tried)*.

## 7. The FID 3F access path (live-confirmed)

FID `0x3F` is a general-purpose read/write of the chip's **data** memory from the MCU, accepted at any
time (W `2d9c`, R `2dae`; its gate flag `d1858[0x3f]` is 0, and like the rest of this host protocol it needs
no prior command). It reaches filter taps, sync tables, the dibit rings, and the code-pointer
tables in data memory (`task_table d3022`, field handler tables `d1658/d15d8`), so you can retune the
modem, or point a task/handler table entry at code already resident on the chip, live. It **cannot** write code memory (separate
space). New code goes through §6, or `ram_write_words` (§5) once a routine of ours can call it. The stock MCU API refuses 3F (its length-table entry is 0); a
hand-built packet via `sct_boot_write_buf` bypasses that.

**Confirmed on hardware.** `tools/sct_peek.py` issues exactly this hand-built 3F read over the debug
channel (no TX, no reboot). Run on a D878UV it read `data:0x16D8` = `0000 0003 0002` — the
field-descriptor table's own first three words — so the read behaves as analysed (no gate flag, no prior command needed),
and `work/sct/img/05NJ` matches the fitted chip. `sct_peek.py 3022 +20` then read `task_table` (`d3022`)
back identical to the image, so the code-pointer tables are reachable and correctly mapped. The write half
(`2d9c`) works too: `sct_peek.py --poke-test` writes patterns to `d4025` (`report_field_mask`, stored but
never read by this firmware), reads them back with both neighbours unchanged, and restores it. A write is
TYPE `03`, `3F [addr BE16][val BE16]`, acked `3F 00`; a request takes ~15 ms over the debug channel.
The chip's own reports (e.g. `30`) can arrive before our reply or in the same `sct_rxbuf` read, so match
TYPE + FID across every packet in the buffer. One request moves one word, so a multi-word change is not atomic.

**Calling a resident chip routine via a field handler (confirmed on hardware).** The 3F write reaches the handler
pointer tables (`d1658` write, `d15d8` read), so a resident routine can be called on demand by pointing an
unused field's entry at it and then sending that field. `sct_peek.py --call-test` does this with FID `0x74`
(a stub in `main`; `d1658[108]` = `d16C4` holds its handler `2b48`, the `mov r4,1;ret` stub — the stock MCU
cannot send it, length-table entry 0): as a stub the field answers `17 06`; repointed at `26b2` (a `ret 0`)
the same field answers `00`; repointed at `2d9c` (`fid3f_poke_data`) the field's own payload `[addr][val]`
is stored to data memory. The handler runs with the field body as its argument block (`&cur_fid+1`, i.e.
`d21a0`), so a handler pointed this way can take parameters. Both the pointer and the scratch word are restored
after the test. This is the mechanism to call a future custom routine (e.g. a P25 framer) placed in free
RAM/ROM — placing that code still needs §6 or `ram_write_words` (§5); only inert/stock targets have been run so far.

## 8. MCU side (stock D878UV V4.00)

### Boot variants (`g_sct_boot_mode`, loader XOR-0x4F2)

| var | effect | used when |
|-----|--------|-----------|
| 0 | boot flash `0:0100` = `main` if magic 0x4353 else HPI | normal |
| 1 | skip magic, always boot flash `3:9000` (**not in the 05NJ image** — unknown app) | PC-passthrough mode |
| 2 | never boot flash, listen on HPI for records (branch at `fa2e` patched to `nop`) | no caller |
| 3 | boot flash `6:8000` = `alt` (dPMR) | no caller |

- `sct_hw_reset` only idles the bus; the real reset is `sct_init_step(2)`. `sct_boot_load` streams
  2048 bytes with no per-word handshake, then waits for `17 01` (or `17 00` in var 2).
- **`sct_pc_passthrough` (20001177):** set at power-on by a key combo (code 0xC + PB4 low). Boots
  var 1 and bridges USB↔HPI raw, copying every SCT packet both ways to USB — a stock chip
  tuning/update bridge.

### Message layer

- `sct_msg` at `2000F8F8`. API `sct_msg_set_type` / `sct_msg_add_field(fid,ptr)` /
  `sct_msg_transact(match,polls)` / `sct_msg_query` + `sct_msg_read_field`.
- **`sct_field_len_tab` `080DE48A`** = `{fid,len}` for 00–7F. **len 0 = unsendable:** 0B–0F, 34, 35,
  38, 3A, **3F**, 63–67, 6E, 71, 72, 74, 75, 7C. The 8-bit running index caps TX at <256 B.
- Most setters send **TYPE 0x05** even for control fields (the chip ignores the low bits).
- **No retransmission; parity never enabled; timeouts are poll counts, not ms.** ACK match: 3 = first
  reply FID == last field sent + next byte 0 (TYPE ignored); 4 = `20 43`; 5 = `40 17 00`; 6 =
  `17 0A`; 2 = `20 56`.
- **`sct_ack_error_recover`:** `17 06` → idle; `17 01/0C/0D/0E` → full `sct_reinit(1)`; `17 0F` →
  write one `00` to realign. A queued command failing 10× running watchdog-resets the MCU.

### What stock actually sends (highlights)

- **PROCESS_MODE** (was the open question): digital RX/TX, record, playback = **0x02**; digital/mixed
  standby = **0x82** (→ 0x02 on SLOT_FOUND); analog = **0x80**. **Easy mode 0x03 is never used.**
- **VOCODER_SEL:** `0x04` then `0x10` at boot; then `0x0C` (partial AMBE+2 reload, §5) for digital
  TX/record/playback, `0x10` otherwise.
- **DEMOD_GAIN is always `0x1C 00 00` (auto)** — the setter discards its calibration argument.
- **Subaudio (26):** stock only ever writes zeros (`26 00 00`).
- **Voice encryption is done in the MCU, not the chip:** `sct_enc_key_to_chip` sends
  `00 01 FF 83` / `00 01 1B <27 B>` / `00 01 FF 00`; during encrypted calls the chip passes 27-byte
  CHAN_D blocks (3×9 B) out and the MCU XORs 49 bits/frame and returns them. No key ever reaches the
  chip.
- EQ (70): 6 packets, 3 biquads, one of 4 sets chosen by `20001186`.

**Ordered sequences** (header `84 A9 61 LEN` omitted; `TYPE | FID data`):

- **Init:** reset pulse → loader var 0, wait `17 01` → `00 2D 01` (AIC3204) → `05 79 41 40 4n 44 08`
  → `00 10 04` then `00 10 10` → `00 70`×6, `05 2F 01`, `05 1D FF`, `05 41 …` → keyparam flush
  (6C,1C,69,68,codec,7A,6B,3C) → `05 19 00`, `05 18 00 00 00`, param flush (10/1A,77,19/26/19,3D,2A,
  39,3C/6B,2C,6F,6F,key) → RX start.
- **DMR RX / standby:** `05 18 00 00 00`; `05 18 01 00 00`; `05 1A 82`; `05 6F 0s`; `05 19 02`. On
  `30 7F` → `05 1A 02`; call end → `05 1A 82`; other-slot loss → `05 19 12`/`1A`.
- **DMR voice TX:** `05 19 00`, `05 18 00 00 00`, `00 10 0C`, `05 1A 02`, params; `05 6F 8s`;
  `05 18 02 00 00`; `05 43 01 09 LC`×N; `05 43 11 09 LC`; release `05 43 02 09 LC`; next frame on
  `20 43`; end `17 0A` → idle, `00 10 10`, `05 1A 82`. Encrypted: insert `05 43 00 0A …` (PI) and
  `05 43 1F 02 …` (key-id<<3|alg).
- **DMR data TX:** `05 6F 8s`, `05 18 02 00 00`, preamble `05 43 03 0A …`, header `05 43 06 0A …`,
  blocks `05 43 07 0C`/`08 12`/`0A 18`, all paced by `20 43`.
- **Analog TX:** `05 1A 80`, `05 26 00 00`, `05 18 02 00 00`, `05 78`; stop `05 21`, wait `17 0A`.
- **Record (op 5):** `00 01 FF 00`; `05 19 00`; `05 18 00 00 00`; `00 10 0C`; `00 68 gain`;
  `05 1A 02`; `05 18 03 03 00`; `00 3E 10`. Chip streams CHAN_D n=0x24 (36 B → NAND).
- **Playback (op 1):** same start; `05 1A 02`, `05 18 03 03 00`, `00 2A …`, `00 69 08 00`, `00 3E 08`,
  then `00 01 24 <36 B>`; chip requests the next via CHAN_D. `00 3E` per op:
  0→00 1→08 2→40 3→04 4→20 5→10 6→60 7→0C 8→61 9→0E 10→E0.

### Received fields (`sct_rx_field_dispatch`, event mask `200011C0`)

Stored + an event bit, but **many events have no consumer**: 15, 1E, 27, 4B, 50/51, 76, 7B, 7C, 7D,
7E are latched and ignored. Live-consumed: 01 (voice I/O + encryption rings, b16/b17), 17 (ACK
recovery / poll SM, b0), 1B (b1), 26 (b4), 43 (b10, **only when TYPE 0x20 = TX ack** → `sct_tx_queue_step`),
77 (b3/b6; with a following 43 the frame goes to a 10-entry data ring), 7F (b15 → slot tracking +
RX process-mode switch). **All far-end DMR data/LC arrive as `30 77 cc 43 …`; a bare 43 TYPE 30 is
only counted.**

### Setters present but never called

05, 06, 0A, 12, 14, 16, 2B, 2E, 31, 42, 73, 76, 7D, 7E, 3B (no function body), plus the 2-field combos.
**07, 38, 96 are never sent by anything.** DIGC_FS1 (4C) only in test mode.

## 9. Hazards — do not send live

- **71 / 72 with AMBE+2 loaded** → jumps into vocoder code (likely crash).
- **Read of 3D** → length/pointer unset, probable stack overrun.
- **70 with filter field 0** → writes over parser state.
- **Reads of 50/51/77** → return stack/garbage (harmless but meaningless).
- **Boot loader variants 1–3** → boot another flash address or wait for records; the loader can also program
  flash, so don't exercise blind.

## 10. Corrections to prior docs (all read in code)

- Descriptor word 3 is a **read-request length**, not an access code. 
- **AMBE bypass (TYPE b7):** a vocoder loaded → `17 0D`; none loaded → **no reply**.
- The **record cipher does not gate writing new code** — class `0x80` is plaintext (§6).
- **"Too short" is `17 06`, not `17 05`.**
- **PARITY_ENABLE (16) is ignored**; there is no parity code in the parser.
- **REPORT_FIELD (1D) has no effect**; the real report mask is CALL_OPTION o3.
- **CALL_MATCH (27) does not exist** on this firmware.
- **DMR_OFFSET (7A) is 8 data bytes**, not 4.
- **BER response is 11 data bytes** (12 incl. FID).
- **SQ_LEVEL (6C) read returns detector energies**, not `[NB][WB]` RSSI bytes.
- **The field table is byte-identical across 05NJ/06PN/07B5/07BA/07BF** (main and alt): no field was
  ever added or dropped. In `main`, FID 47 (NXDN/DCR/dPMR CALL_OPTION) is an unconditional reject, which is
  the `17 06` our probes saw; 77 is accepted because TYPE is ignored, so neither probe says
  anything about NXDN support in later images.
