# Errata: hidden and remotely triggered behaviour

Covers the stock AT-D878UV V4.00 firmware (MCU) and the SCT3258 baseband V2.01.07BA. Addresses are for those versions.
How each point was checked is stated; nothing here was tried over the air.

## Baseband (SCT3258)

### Tone challenge/reply in the voice codec

Routine `tone_challenge_reply` (`929e` in the codec overlay, `voc`). Callers: `dec_params_or_conceal`
8e7e (decoder) and `enc_quantise_frame` d00a (encoder).

It keeps the tone IDs of the last 17 frames (ID x 31.25 Hz, one frame = 20 ms). If at least 16 of the 17 match a fixed
sequence, the next 32 frames with a tone ID of 19-22 are replaced by a fixed reply.

| Side | Sequence that sets it off (tone IDs) |
|---|---|
| Decoder (received frames) | 21 20 20 20 20 20 21 21 22 22 21 21 22 22 22 21 21 |
| Encoder (microphone audio) | 21 20 20 21 21 20 20 20 21 21 22 22 22 22 22 21 21 |

- IDs 20 / 21 / 22 = 625 / 656.25 / 687.5 Hz.
- **Reply:** the 32 bits of `0294E0E3h`, least significant first (`11000111000001110010100101000000`);
  1 = ID 20, 0 = ID 21. One bit per frame, 640 ms in all.
- The reply ends at the first frame without such a tone, so the sender has to keep a tone going.
- **Decoder side:** the reply is only heard in the received audio. The routine transmits, mutes and stores nothing.
- **Encoder side:** the reply goes into the transmitted frames, but only if the tones reach the microphone during a
  transmission.
- The reply is the same in every copy, so it doesn't identify a radio. Purpose unknown; it looks like a way to recognise
  the codec library (a guess).
- The constants are in the codec overlay of all five versions at hand: 05NJ, 06PN, 07B5, 07BA, 07BF.

Checked: disassembly, and the routine itself run in `tools/zsp400emu.py`. The exact sequence and one with 1 wrong frame
set it off; 2 wrong frames, the other side's sequence and speech frames don't.

### Voice ID

- **Sending:** the chip puts one bit of `chip_id ^ C6B8E294h` into its voice every 16 frames (32 bits = 10.24 s).
- **Receiving:** `voice_id_check_bit` 26f6 takes one bit from each frame and compares 32 of them, 16 frames apart, with this
  chip's own pattern, at each of the 16 possible frame phases. All 32 must match.
- **Effect:** after a match, and once 1500 frames (30 s) have passed since the decoder started, bytes 1 and 2 of every
  frame are inverted before decoding, which garbles the audio. Voice from other chips is untouched.
- With AMBE FEC on, the copy of the frame sent to the host is taken before this check. With FEC off it is taken after.

Checked: disassembly and decompile; the sending side also on air. The mod `novoiceid` removes the sending side.

### Everything that reads received voice frames

The frame sits at `d0009` (9 words, one byte each). `xrefs` misses it, because the address is a small immediate value; this list
comes from a sweep of the disassembly for that constant and the burst buffers.

| Reader | Purpose |
|---|---|
| `dmr_rx_voice_burst` 3310 | bit error count, only in test mode 0Bh |
| `voice_rx_frame_route` 0d5e | fills the marked silent burst (1 in 18) with the previous frame |
| `host_send_ambe_frame` 74e2 | copy to the host, only if `VOCODER_IO_SET` asks for it |
| `voice_id_check_bit` 26f6 | voice ID, above |
| decoder (`voc` 85a6 / 8590) | normal decoding |
| `voc` 929e | tone challenge, above; sees the decoded tone ID |

A scan of the 121 functions in the decoder's call tree for large constants showed no other sequence matcher. They were
not all read in full.

### Rest of the receive path

No other deliberate over-the-air trigger found: only the nine standard sync patterns, no special values in the LC, CACH,
embedded signalling, reverse channel or data header decoders, and no receive code that starts a transmission by itself.

## MCU (stock AnyTone V4.00)

### `QX CMD 004` returns the position whatever the GPS setting says

A received DMR text starting with `QX CMD` is treated as a command (parser `0805d8f2`, dispatch `0805b560`).

| Text | Action | Setting |
|---|---|---|
| `QX CMD 003` | replies with the GPS position | Get GPS Positioning (`radio_settings[0x3F]`), default off |
| **`QX CMD 004`** | **replies `QX CMD 009` + latitude and longitude** | **none** |
| `QX CMD 008` | alarm, with optional text | Receive Alarm (`alarm_cfg[0x15]`, `20002B03`), default on |
| `QX CMD 002` | passes the message to the PC port | none |
| `QX CMD 009` | handled as the reply to `004` | none |

- The radio shows "Replying GPS" while it answers `004`. With GPS off it sends "GPS No Open", without a fix "No GPS Position".
- `004` appears to belong to the distance feature ("Measure Period"), so this may be an oversight.
- `003` and `004` must be exactly those 10 characters (length byte 0Bh).
- A radio disabled by Radio Kill ignores all of these.
- No check for private or group messages was seen in this path; not verified.
- **Workaround:** turn GPS off.

Checked: the stock dispatch and parser run in emulation with the settings off and on. The reply's content was read in the
decompile (`0805c574`).

### Control packets (CSBK) addressed to our ID

Matched against fixed 4-byte prefixes by `0808f446`. No password or sender check found.

| Command | Prefix | Action | Setting |
|---|---|---|---|
| Kill | `A4 10 00 7F` | disables the radio; saved, survives a reboot | Remote Stun&Kill (`[0x3C]`), default off |
| Wake | `A4 10 00 7E` | clears the disabled flag | none found |
| Remote monitor | `9D 10 00 01` | transmits microphone audio, apparently up to 30 s | Remote Monitor (`[0x3E]`), default off |
| Radio check | `A4 10 00 00` | replies silently | none found |
| Call alert | `9F 10 00 00` | replies and shows an alert | none found |

- With kill or remote monitor off, the radio still sends a refusal, so it still shows that it is on.
- One channel flag (record byte 0x34, bit 3, probably `DataAck Forbid`) stops these replies.

Checked: decompile only.

## Further checks (follow-up)

### The tone reply cannot reach a remote sender, even via relay

07BA adds a voice-burst relay: `dmr_rx_burst_poll` stores received bursts in a ring (`burst_ring_store` 35de,
ring `d1166`), replayed into the transmitter by `dmr_tx_voice_frame` 5846. It forwards the **raw received channel
bursts**, not decoded audio, so the decoder-side tone reply (applied when producing speaker audio) never reaches
the air through it. The relay is gated by `_dmr_relay_en`, bit 5 of the host-sent `DMR_CALL_OPTION` (FID 79,
`fid79_dmr_call_option` 403a); the chip only relays when the MCU turns it on. The encoder never sources frames from
the decoder (`voice_tx_frame_route` 0bde takes host AMBE/PCM only), except the test loopback `audio_loop == 3`.
Conclusion: the tone reply is local-only on receive; no normal path puts it back on the air.

Checked: decompile of the relay store/playback and `fid79`.

### QX CMD family, full picture

- Outbound (this radio polling another, from the Measure Period / ranging menu — `key_pf_ranging`, `menu_L5/L7_show`
  via `0805d9fe` / `0805bb5a`): `QX CMD 003` and `004` ask another radio for its position.
- Inbound (answering — `qx_cmd_parse` 0805d8f2 → `qx_gps_reply_send` 0805c574): as in the MCU section above;
  `004` answers with position regardless of the Get GPS Positioning setting.
- `QX CMD 008` is the Emergency Alarm feature (settings in `alarm_cfg`, state machine `alarm_sm_step` 0800eeb0).
- `QX CMD 00E / 00F / 010` strings exist in flash but have no code reference in this build.

### No over-the-air reprogramming path

Every caller of `settings_save_nand` 08026f76 and `nand_ab_sync_all` 0802139a is a UI, menu, key or factory-test
function, so received RF cannot write the codeplug that way. `factory_block_save` 08027b72 **is** reached from
reception: the kill, stun and wake commands save the `region_info[0]` / `[1]` flags with it. The `fUfUPROGRAM..FALTORY..UPDATE` bytes at 0x80DDB08 are an unreferenced data blob of
boot / PC-mode labels, not a trigger.

Checked: caller lists (`xrefs`) and the string's (absent) references.

### Remote triggers found, in total

Baseband: voice ID, the tone challenge/reply. MCU: the CSBK set (kill, wake, monitor, radio check, call alert),
the QX CMD DMR-text set (position, alarm), and DTMF / 5-tone kill, stun and wake (next section). All but voice ID and the ungated `004` reply are standard AnyTone
commercial features with CPS settings. No self-triggering (host-independent) transmit was found on either side.

### Analog kill, stun and wake (DTMF, 5-tone)

A received DTMF or 5-tone code can disable the radio. The Remote Stun&Kill setting (`radio_settings[0x3C]`) only
covers the DMR command; nothing on the analog path reads it.

- DTMF: `dtmf_rx_kill_check` 0800cb6c and `dtmf_rx_stun_check` 0800cc6e compare the digits with the Remotely Kill /
  Remotely Stun codes; the code followed by `#` wakes the radio.
- 5-tone: `tone5_rx_function` 0800bb52 runs the Function Option of the matching information ID.
- Kill and stun are saved and survive a reboot. A PC read or write session clears them.
- Needs an analog channel with DTMF or 5-tone optional signalling and a programmed code. The factory default has none.
- **Workaround:** leave the kill / stun codes empty.

Checked: decompile only.
