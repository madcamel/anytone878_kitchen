# SPI NAND map (AT-D878UV V4.00)

From the V4.00 code, checked against a live UV. **Addresses can change with hardware and firmware
version**: the UVII already moves the contact and recording areas (below). On a new version, recheck
the code and run `tools/nandmap.py` (read-only) before writing anything.

## Rules

- 1 Gbit, 128 KB (0x20000) blocks, 2 KB pages. Driver: `spiflash_read_span`, `nand_write`, `nand_erase_block`.
- **Bad blocks:** block 0 holds the remap table (loaded to `nand_bbt` 0x200058B0; tag "CHECKING BLOCK FOR
  VALID." at 0x1FF00). Spares are 0x3000000–0x3FFFFFF. The table is different on every radio, and the
  driver applies it, so all addresses here are logical.
- **A/B pairs:** most data has two blocks, X and X+0x20000. A save writes the inactive one, then flips.
  State is in the last 12 bytes: +0x1FFF4 `22334455` = came from a PC write (valid), +0x1FFF8 `AAAA5555`
  = stale, +0x1FFFC `5555AAAA` = active. Current = active and not stale. `nand_ab_sync_all` tidies pairs
  at boot over 0x800000–0x76FFFFF, except 0x2F00000–0x2FDFFFF (it handles the factory block separately) and
  0x3000000–0x3FE0000.
- **PC reads are not physical.** If a block isn't current, command `R` returns address + 0x20000. For the first
  block of a pair that is the live copy, which is what the CPS wants. Elsewhere it is the *next* block:
  - below 0x800000 (no marks) everything in a dump is shifted: dump offset X holds NAND X + 0x20000;
  - block 0 (bad-block table), the 0x2FE0000 signature and the first recording block can't be read this way;
  - the second block of a pair can show the next pair's data.

  So `radio.py dump` is a view of the live data, not a chip image: never write it back block for block.
- PC writes below 0x800000 are acknowledged and ignored.
- **Signature** at 0x2FE0000: "CHECKING DATA FOR D868S!". If it's missing at boot, `nand_first_boot_init`
  resets everything to defaults, **including the RF calibration**.

## Map

"Pair" = 0x40000 A/B pair. Codeplug field layouts: `docs/ref/anytone-flash-tools/at-d878uv_memory.md`.

| NAND address | Content |
|---|---|
| 0x0000000 | Bad-block table |
| 0x0020000 | Chinese font, 16 px, 32 B per glyph (GBK index, `font_gbk_glyph_read`) |
| 0x00E0000 | Chinese font, 12 px, 24 B per glyph |
| ~0x0190000–0x07FFFFF | Icons, pictures and other graphics (RGB565), addressed by constants in the UI code. Not itemised. 0x200000 = default background, 40960 B |
| 0x0800000–0x0FBFFFF | Channels, one pair per 128; record split 0x40 + 0x40 at +0x2000 |
| 0x0FC0800 / 0x0FC0840 | VFO A / B |
| 0x1000000 | Zone channel lists, 0x200 each |
| 0x1040000 | Roaming channels; +0x2000 used bitmaps, +0x3000 roaming zones |
| 0x1080000–0x147FFFF | Scan lists, 16 per pair, 0x200 each |
| 0x1480000, 0x14C0000 | Call log 1: used flags / order, then 250 × 16 B entries |
| 0x1500000, 0x1540000 | Call log 2, same layout |
| 0x1D00000, 0x1D40000 | Call log 3, same layout |
| 0x1580000, 0x15C0000, 0x1600000, 0x1640000 | SMS indexes, 4 boxes (0x1640000 = the CPS's prefabricated messages) |
| 0x1680000–0x247FFFF | SMS text, 13 pairs per box, 8 messages per pair, 0x100 each (0x1D80000–0x1DFFFFF unused). 0x2140000 = prefabricated |
| 0x2480000 | FM broadcast channels |
| 0x24C0000 | Signalling and keys: 5-tone, 2-tone, DTMF, zone / scan list bitmaps, alarm, encryption (AES at +0x4000, bitmap +0x8000), repeater offsets |
| 0x2500000 | Settings (`settings_save_nand`); +0x100 / +0x300 zone positions, +0x500 DTMF, +0x1000 APRS, +0x1800 APRS filter, +0x4000 32 × 0x20 B records |
| 0x2540000 | Zone names |
| 0x2580000 | Radio IDs; +0x2000 master ID |
| 0x25C0000 | Status messages, hot keys (+0x500), RX group bitmap (+0xB10), ARC4 keys (+0xC00) |
| 0x2600000 / 0x2640000 / 0x2680000–0x28FFFFF | Talk groups: order / used bitmap / records (1000 per pair, 100 B). Order, bitmap, records and 0x4340000 must agree |
| 0x2900000 / 0x2940000 | Analog address book: used list / entries (0x18 B) |
| 0x2980000 | Receive group lists, 0x200 each |
| 0x29C0000 + 0x2A00000 / 0x2A40000 + 0x2A80000 | Positions received over DMR (`$GPRMC` text): index / 100 B records (`dmr_gps_log_append`). The PC reads it as kind 0x80 |
| 0x2AC0000 | Boot picture, 40960 B, then a "present" mark at +0xA000 |
| 0x2B00000 / 0x2B80000 | Background pictures 1 / 2, same format. The chosen one is copied to MCU flash 0x080F5800 (`bg_picture_to_flash`) |
| 0x2B40000 | Bluetooth pairings: 10 × 0x40 B, count at +0x280 |
| 0x2BC0000 + 0x2C00000 / 0x2C40000 + 0x2C80000 | APRS inbox: index (0x20 B) / records (0x100 B), 512 |
| 0x2CC0000 + 0x2D00000 / 0x2D40000 + 0x2D80000 | APRS messages sent from the radio, same layout (`aprs_sent_store_append`) |
| 0x2DC0000 + 0x2E00000 / 0x2E40000 + 0x2E80000 | APRS messages received, same layout |
| 0x2EC0000–0x2F5FFFF | No reference found in the code. Holds old data, not blank |
| 0x2F60000 | **RF calibration** (next section) |
| 0x2FA0000 | Factory block: +3 region, +6 option bits, +0x10 model, +0x30 serial, +0x120 RF chip tag |
| 0x2FE0000 | First-boot signature (single block) |
| 0x3000000–0x3FFFFFF | Spare blocks for bad-block remapping |
| 0x4000000–0x433FFFF | Contact index by DMR ID, 13 pairs, 16000 × 8 B each |
| 0x4340000 | Talk group index by ID, 8 B each |
| 0x44C0000 | Contact count |
| 0x4500000–0x76FFFFF | Contact records, 200 pairs, 100000 B each |
| 0x7700000–0x783FFFF | Recording list: 20000 × 0x20 B, 4000 per pair |
| 0x7840000 | Recording list start counter |
| 0x7900000–0x7FFFFFF | Recordings: 7 MB ring, no A/B, no marks. 36 B per 80 ms of voice = about 4.5 hours; one recording stops at 0xE0000 B (about 34 min) |

**With a Bluetooth/APRS board that answers `bt_probe`** (0x20000DEC = 1) the end of the chip is laid out
differently: 0x7740000–0x79BFFFF = 10 recording slots (pairs, 0x20 B header), 0x79C0000 = log counter,
0x7A00000–0x7F3FFFF = an activity log of 84000 × 0x20 B (type, start time, duration; PC session `kindrecord`).

## Calibration block 0x2F60000

Item names are the test mode labels (`docs/factory_test.md`). U = UHF, V = VHF. u16 little-endian, except
the DSP values (+0x40 to +0x100), which are big-endian.

| Offset | Content |
|---|---|
| +0x00 u16 | FQCU, frequency trim (DAC ch2, PA5), used on both bands |
| +0x02..05 | TX power reference UHF: low, mid, high, turbo (PALU, PAMU, PAHU, PATU) |
| +0x06 / 07 / 08 | MODU deviation / CTCW / DCSW, used on both bands |
| +0x09 / +0x10 / +0x11 | SQTHU squelch / RSSIU reference / VBAT offset |
| +0x0A, 0C, 0E u16 | RX filter tuning, UHF low, middle, high (RXVLU, RXVMU, RXVHU) |
| +0x12 | Region the settings were made for |
| +0x22..25 / +0x33 | TX power reference VHF / 220 MHz (PAMV_2) |
| +0x29 / +0x30 | SQTHV / RSSIV |
| +0x2A, 2C, 2E u16 | RX filter tuning, VHF low, middle, high |
| +0x40 (15 B) | DSP sub-audio settings; +0x44 / +0x46 = D CTCW / D DCSW |
| +0x80 (39 B) | DSP settings UHF; +0x8A / 8C / 8E = FSK low, middle, high; +0x9D D OBHU, 9F D OBLU, A1 A OBHU, A3 A OBLU |
| +0xC0 (39 B) | Same for VHF; +0xE5 = FSKH2 |
| +0x100 (9 B) | DSP levels sent with field 0x12 |
| +0x140 / +0x160 | UHF test frequencies RX / TX: middle, low, high (BCD) |
| +0x180 / +0x1A0 | VHF test frequencies RX / TX |
| +0x200, 280, 300, 380 | UHF power tables, low to turbo: 121 B, 400–520 MHz in 1 MHz steps |
| +0x400, 440, 480, 4C0 | VHF power tables: 39 B, 136–174 MHz |
| +0x500 / +0x520 | Squelch correction tables (`rf_squelch_cal_apply`), 20 and 25 B |
| +0x5C0 (30 B) | DSP equaliser: 3 filters × A0 A1 B0 B1 B2 |
| +0x600 (32 B) | REG0–REG15 |

## UVII differences

From comparing the UVII V4.00 image, not checked on a UVII. The chip is bigger and only the end moves:

| Content | UV | UVII |
|---|---|---|
| Contacts, maximum | 200000 | 500000 |
| Contact index | 0x4000000–0x433FFFF | 0x4000000–0x47FFFFF (size inferred) |
| Talk group index | 0x4340000 | 0x4800000 |
| Contact count | 0x44C0000 | 0x4840000 |
| Contact records | 0x4500000 | 0x5500000 |
| Recording list / counter | 0x7700000 / 0x7840000 | 0xD700000 / 0xD840000 |
| Recordings | 0x7900000–0x7FFFFFF | 0xD900000–0xDFFFFFF |
| Board mode: slots / counter / log | 0x7740000 / 0x79C0000 / 0x7A00000 | 0xD700000 / 0xD980000 / 0xD9C0000 |

`radio.py dump` stops at 0x8000000, so on a UVII it misses most contacts and all recordings.

## Don't restore a codeplug by copying a dump

A `radio.py dump` is the logical view, so writing its blocks back with `W` does not give the old codeplug:

- The talk group list is four structures that must agree: order list 0x2600000, free bitmap 0x2640000 (1 = free), records
  0x2680000, sorted ID index 0x4340000. Reads of a block that isn't marked active return its other half, and the ID index lies
  outside the range such a restore covers.
- If they disagree, every channel's talk group resolves to an empty slot, and deleting a talk group in the menu while the count is
  0 hangs the radio.

Restore with the CPS from a saved codeplug file. A tool would have to rebuild those four structures from the records.
