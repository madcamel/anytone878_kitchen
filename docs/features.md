# Features: how to use them

All the mods below work together. Build the ones you want, always with `selfflash`
(e.g. `patches/modbuild.py tnc ais scope knobmenu fastscan scanstay selfflash`), and flash with
`tools/flash.py out/<build>`. `tnc` already contains `aprs_rx`, so pick one of those two.

## Waterfall scope

Flash an image with the `scope` mod (`patches/modbuild.py scope selfflash`). Then give it a key:
Menu → Settings → Radio Set → Key Func → pick any PF1/PF2/PF3/P1/P2, short or long press → **Predicting**.
"Predicting" does nothing on V4.00, so the mod hijacks it. Yes, it still says Predicting in the menu.
Stock firmware hides it from the key lists; the mod puts it back, second from the bottom (just above Sq Level),
for short and long presses alike. Do this on the radio itself: the CPS key list stops at CDT Scan and doesn't offer it.

From the standby screen press that key. You get a waterfall of whichever band you're on (VHF, the 220 band or UHF).
- Knob moves the cursor; spin it faster to move faster (up to 8 columns per click), slow down for single steps
- Up/Down change the waterfall speed (x1 full resolution .. x8 coarse but fast), shown bottom right. The waterfall keeps the 32 newest rows, drawn double height, always at full width: changing speed doesn't disturb it (old rows stay as they were, new rows come at the new speed's resolution); zooming starts a fresh one
- The spectrum updates as the scan moves along, and a new view (opening, zooming) first gets a quick outline of every 8th column (about 0.2 s), then fills in. Zooming shows the old picture stretched to the new view straight away, blocky until the scan reaches it.
- P2 zooms in 8x around the cursor. At the closest zoom, P2 again tunes the VFO there and drops you out. If you were in channel mode it switches you to VFO first.
- P1 zooms out, and exits from the full band. Exit also exits.
- PTT kicks you out of the scope and transmits as normal on your usual frequency.

Leave without tuning and the radio is exactly as you left it. A row takes about 0.7 s at the default x2 speed and about 1.4 s at x1 full resolution (estimated: ~9 ms per measurement on average, about 2.3x faster than before). While open, the scope switches the chip's AGC to its fast DMR setting and reads each channel early, waiting longer only when a reading might be a weak signal still rising; weak signals now read about 8 dB more accurately than before. This receiver can only measure one 25 kHz channel at a time, so it's never going to be an SDR. `patches/mods/scope/regprobe/` is the kit that found the AGC setting; re-run it on another radio if the scope looks off there.

## Knob scrolls menus

Build the `knobmenu` mod into your image and flash it. Then the channel knob scrolls the menu and the quick pick lists like Up/Down:
clockwise moves down, counter-clockwise moves up. Everywhere else the knob does what it
always did (channel/VFO steps in standby, cursor in the scope). Nothing to set up on the radio. To flip the direction,
swap `KEY_DOWN`/`KEY_UP` in `patches/mods/knobmenu/knobmenu.c`.

## Fast scan

Build the `fastscan` mod into your image and flash it. Nothing to set up: memory scan and VFO scan just run faster. Start, stop and
resume a scan exactly as before.

- **How:** stock checks one channel every ~0.2 s because it fully switches to each one. The mod takes a quick
  signal-strength reading of the channels ahead (~16 ms each) and only lets the radio switch to ones that might
  hold a signal. The radio's own squelch, tone and resume settings still decide whether it stops.
- **Speed:** about 4x on a quiet memory list (a 50-channel lap in about 2.4 s instead of 10.5 s; the channel-name
  display costs a little, 1.5 s without it) and about 6x on a VFO range (600 kHz at 12.5 kHz in about 2.3 s instead
  of 15 s).
- **Display:** while it skips quiet channels the screen shows the channel being checked, about 10 a second
  (name or frequency, whichever your display mode is). With the backlight off it skips those updates and
  scans a bit faster.
- **Squelch level:** the cut-off was measured at the squelch level the radio had during testing (a channel
  must read 6 dB over the noise to be checked by the radio). At a much lower squelch level, very weak signals
  that would open your squelch can be skipped. If you run squelch wide open, lower `MARGIN` in
  `patches/mods/fastscan/fastscan.c` (re-measure with `patches/mods/fastscan/sqsweep.py`).
- With priority channels on, stock still checks the priority channel every other step, so expect about half
  the speedup.
- Not sped up: priority channel checks, and the one step where a VFO scan without a scan range jumps to the
  next band (stock speed).

## Stop a scan where it is

Build the `scanstay` mod into your image and flash it. Stock firmware returns to the channel the scan started from when
you stop a memory scan. With the mod, the radio stays on the channel the scan was on.

- It only works when that channel is in the zone you're in. A scan list member from another zone still goes back
  to the starting channel (staying on it would need a zone switch, which the mod doesn't do).
- VFO scan already stops on the frequency it was on in stock firmware.
- Transmitting during a scan is a codeplug setting, not this mod: the scan list's **Revert Channel**.
  The factory default, *Selected*, transmits on the starting channel. *Selected + TalkBack* transmits on the
  channel the scan is parked on. `tools/scanlist.py show` lists your scan lists with their setting, and
  `tools/scanlist.py revert 1 --yes` sets *Selected + TalkBack* on all of them (the radio reboots).

## APRS receive

Build the `aprs_rx` mod into your image and flash it (`tnc` includes it). Any 878UV then decodes analog APRS
itself, no Bluetooth module needed, on channels with **APRS Receive** on in the channel settings. Packets pop up
like stock APRS and land in the inbox: Menu → APRS → *Ana APRS Info*.

- **Each inbox entry has several pages.** Open an entry and press **Up/Down** to page through it. Nothing on
  the screen hints at this, so it's easy to miss.
- If nothing shows up, check the APRS *Info Filter* (it only lets listed callsigns through when on).

## KISS TNC

Build the `tnc` mod into your image and flash it. It includes the APRS decoder, so leave `aprs_rx` out. A new last row appears in the
main menu, **TNC Mode: Off** (with its own icon); press Enter to toggle it. While it's on, a red
**TNC** shows in the top status row. Turning it on switches dual watch off and makes the main channel
analog (a DMR channel or VFO keeps its frequency); turning it off puts both back exactly as they were.
TNC mode survives power cycles: it's saved with the radio's settings and comes back on at power-up.

While it's on, the USB serial port is a 1200 baud AFSK KISS TNC. Point any KISS application at
`/dev/ttyACM0` (the baud rate doesn't matter): APRS clients, BBS and Winlink clients, or anything
else that speaks KISS. (Mainline Linux dropped its kernel AX.25 stack in 2026, so `kissattach` is gone
from current kernels; userspace KISS clients are unaffected.) Full-length AX.25 frames work both ways, connected mode
included.

- **Receive:** decodes on the main channel (no need for "APRS Receive"). Frames also still go to the radio's own APRS inbox on channels with APRS Receive on.
  On a radio with the APRS board (every D878UVII, a few D878UVs: built with `--hw-aprs`), the
  frames come from the board instead, so the channel needs APRS Receive on, and a frame with a
  0x7E byte in its text is lost (the board's framing).
- **Transmit:** on the main channel's frequency, after waiting for the squelch to close (KISS P and
  SlotTime are honoured). TXDELAY from the host sets the preamble; until it sends one, the APRS
  setting's preamble is used. The radio **refuses to transmit** (drops the frame) while the channel
  has a repeater offset, so a +5 MHz offset can't send your packets off frequency: use a simplex
  channel or VFO.
- **Leaving TNC mode:** the menu row, or from the PC the KISS frame `C0 06 45 58 49 54 C0`
  (SetHardware "EXIT"; `tools/kiss.py off`). The usual KISS "return" command (0xFF) is ignored on
  purpose, since apps send it when they close.
- The CPS programming software doesn't work while TNC mode is on. The debug channel (`radio.py`,
  `flash.py`) does, but only one program can have the port open at a time.

`tools/kiss.py` drives it without touching the radio: `on` (enter TNC mode over USB), `off`,
`status` (mode, counters, last TX frequency), `listen [seconds]` (received frames in TNC2 format),
`send N0CALL APZTNC -p WIDE1-1,WIDE2-1 ">hello"`.

## AIS ship receiver

See which ships are around you. Receive only, ships only.

Build the `ais` mod into your image and flash it.

### Listening

Tune a VFO or memory channel to **161.975** or **162.025 MHz** and leave it there. There's nothing to
switch on. While you're on one of those frequencies:

- a red **AIS** shows at the top of the standby screen;
- dual watch is paused and the screen shows the one channel. Tune away and dual watch comes back;
- power save is held off, so expect the battery to drain faster;
- the radio refuses to transmit, whatever the channel's repeater offset says (that goes for the
  sub channel's PTT too, and for APRS beacons).

Ships send alternately on the two frequencies, so one channel hears about half of their reports.
Opening the scope stops AIS decoding until you close it.

### What you see

A ship pops up once it has been heard twice (to weed out false decodes), and again when its name
arrives:

| Line | Meaning |
|---|---|
| `Course:` | where the ship is heading |
| `Spd:` | speed in knots |
| `Dst:` and the compass | distance and direction from you (needs a GPS fix) |
| `MMSI:` | the ship's 9-digit identity (in place of altitude) |
| `ID:` | the ship's name, once heard |

Names are sent only about every 6 minutes, so a ship that passes quickly may show just its MMSI.

### Looking a ship up later

Ships are saved in the APRS inbox (Menu → APRS → *Ana APRS Info*), listed by the last 6 digits of the
MMSI, so you can leave the radio listening and check afterwards. A new entry is made when a ship first
appears and when its name arrives, then at most every 10 minutes while it is still heard (without a
popup). Press **Up/Down** inside an entry to see its other pages (see APRS receive). The inbox survives power-off and drops the oldest entries when it fills. If nothing shows up,
turn the APRS *Info Filter* off and make sure position reports are enabled.

The mod itself tracks the 16 most recently heard ships. In a busier spot, a ship that drops off that
list pops up again as new.

APRS decoding (`tnc`, `aprs_rx`) pauses while you're on an AIS frequency. Switch TNC mode on while you're
somewhere else, or it may not restore dual watch.
