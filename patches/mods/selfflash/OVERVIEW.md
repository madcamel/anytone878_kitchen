# selfflash mod + flasher — agent notes
Buttonless whole-image flashing over the debug channel; the bootloader is never touched. Flasher source `patches/selfflash/flasher.c`; host back end `tools/selfflash.py` (always go through `tools/flash.py`).

## Delivery
- The mod carries the flasher (~1.5 KB, `-Oz`) in flash, pre-linked at 0x20003000 by `prebuild` (generated header). No hooks, no RAM.
- The host `call`s the mod's code start = `sf_loader` (register-only: `cpsid i`, DMA off, copy to 0x20003000, jump). **The loader must be the mod's first code.** Nothing is uploaded, so mod RAM stays free.
- An image without this mod can't self-flash (needs PTT+PF3 bootloader); `selfflash.py flash` refuses images lacking it. Build it into every image.

## Flasher runtime
- Never returns: `cpsid i`, all DMA off, SP 0x20001F00, 4 KB block buffer at 0x20002000 (dead app RAM).
- **Polls the USB peripheral and keeps the app's enumeration**, so the same tty stays open. STM32F1-style USBD: EP3R bulk OUT, EP1R bulk IN, BTABLE 0, PMA at 0x40006000 with 2× address stride; the host checks that layout first.
- EP0 must answer cdc_acm open/close (ZLP status, GET_LINE_CODING); otherwise a reopened port fails and a crashed host can't resume.

## Protocol
- 12-byte `SF op 0 a32 x32`: P ping, C crc32 of a 4 KB block, B begin block + 4096 data bytes → D status, X reset. Anything else → `SF?`, which is also how the host detects a running flasher (it sends a debug peek).
- Blocks only in 0x08004000–0x080F4FFF (enforced on the radio): the 4 KB block at 0x080F5000 holds the app-managed area.
- Per block: erase both 2 KB halves, program, verify, retry once (correct for 2 KB and 4 KB pages). Bank1 (≥0x08080000) FMC regs are at +0x40; bank1 erase also writes ADDR0, like the app's `FLASH_ErasePage`.
- Host skips blocks whose CRC already matches; short images are padded 0xFF. A full 241-block image takes ~35 s.
- Reset = SYSRESETREQ: SRAM survives, USB re-enumerates.

## Testing
Selftest emulates the whole flash under unicorn with USB-register and FMC models. Unicorn trap: a store stopped inside an MMIO callback re-executes on resume, so stop only in idle reads.
