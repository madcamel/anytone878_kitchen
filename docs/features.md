# Features: how to use them

All the mods below work together. Build the ones you want, always with `selfflash`
(e.g. `patches/modbuild.py tnc ais scope knobmenu fastscan scanstay selfflash`), and flash with
`tools/flash.py out/<build>`. `tnc` already contains `aprs_rx`, so pick one of those two.

## Signal scope

Flash an image with the `scope` mod (`patches/modbuild.py scope selfflash`). Then give it a key:
Menu → Settings → Radio Set → Key Func → pick any PF1/PF2/PF3/P1/P2, short or long press → **Predicting**.
"Predicting" does nothing on V4.00, so the mod hijacks it. Yes, it still says Predicting in the menu.
Stock firmware hides it from the key lists; the mod puts it back, second from the bottom (just above Sq Level),
for short and long presses alike. Do this on the radio itself: the CPS key list stops at CDT Scan and doesn't offer it.

From the standby screen press that key. The scope sweeps a frequency range over and over, marks every signal it
hears and keeps them in a list, so you find the ones that only pop up now and then too.

**The screen**, top to bottom: the range; a mark over each signal (green = on the air, orange = gone quiet); live
levels with a yellow peak line that stays for at least 30 seconds; a frequency scale; the waterfall, newest on top;
the frequency under the cursor (a magenta line in a strip of smoked glass), its level above the noise (`--` = nothing there) and how often that signal came up. Dark grey in the waterfall means
"wasn't looking there then".

| Key | Scanning | Listening |
|---|---|---|
| Knob | move the cursor, faster if you spin it; lands on the signal in that column | 2.5 kHz up/down, faster if you spin it; stops at signals it has heard (keep spinning to go past) |
| Menu | jump to the next signal in view; hold = forget all signals, also those out of view | next signal |
| # | listen to the signal under the cursor | back to scanning |
| * | list of the signals in view, by frequency; green = on the air | |
| 0 | ignore this signal, or stop ignoring it | |
| Up / Down | change the range | other signal |
| P2 | zoom in, 1 MHz at the closest | keep it in VFO A and leave |
| P1 | zoom out | back to scanning |
| Exit | leave | back to scanning |

It opens on the narrowest range that holds your frequency:

| Range | MHz | One pass |
|---|---|---|
| VHF | 131-178 | 11 s |
| 2M | 144-148 | 0.8 s |
| PS-V (public safety) | 150-162 | about 3 s |
| WX | 162-163 | 0.2 s |
| 220 | 200-286 | about 20 s |
| 1.25M | 222-225 | 0.6 s |
| UHF | 393-572 | about 40 s |
| 70CM | 420-450 | about 7 s |
| PS-U (public safety) | 450-470 | about 5 s |

- **To catch short transmissions, use a small range or zoom in.** With a pass of 1.3 s, all test transmissions of half a
  second were caught, and about half of those of 0.2 s. A signal heard lately is also looked at in between.
- Zoomed in, the count, the list and Menu cover only what is in view, and those signals come first when the list is full.
  The others are kept for when you zoom out, and so are the peaks and the waterfall.
- **Listening plays narrow FM and DMR**, whichever it is, and says so: `FM`, or `DMR CC6` with the colour code. During a DMR
  call the bottom line shows time slot, talkgroup (`TG`) or called ID (`ID`), and the caller's ID. Any colour code, slot
  and talkgroup is heard, whatever Digi Monitor is set to. Encrypted calls and other digital modes aren't decoded. FM
  tones are ignored. The sweep stands still meanwhile.
- **P2 while listening keeps what you hear:** it goes into VFO A as FM or DMR with its colour code, simplex and without
  tones, replacing what was there. VFO A is selected and saved, whichever side or channel you came from. DMR put there
  plays every talkgroup on that frequency even with Digi Monitor off; on any other frequency your Digi Monitor setting
  counts. If nothing was heard yet it takes both FM and DMR. To leave without touching the VFO, press Exit twice.
- Otherwise the scope changes no settings: switch the radio off in the middle of it and it comes back as you left it.
- Left alone for 10 minutes it closes, because the radio can't save power while it is open. It stays open while you
  listen to something. The signals it heard are kept.
- **PTT does nothing in the scope.** Leave first, or press P2 while listening.
- **It won't open while AIS is receiving or TNC mode is on** ("AIS is on: no scope"): change the channel or switch TNC
  off first. APRS isn't received while the scope is open.
- The list holds 40 signals until you switch the radio off; when full, the one silent longest goes. With more than 40
  at once in view, the bottom line says "40+ heard, zoom in": it then lists the strongest and still draws the rest.
- Something very wide, such as a TV channel, shows as a block but isn't listed as signals.
- Some entries are the radio hearing itself: steady weak carriers on round frequencies such as 150.0 MHz. Ignore those
  with 0.

Leave without tuning and the radio is exactly as you left it. It measures one 12.5 kHz step at a time, so it's never going to be an SDR.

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
  `patches/mods/fastscan/fastscan.c` (re-measure with `patches/mods/fastscan/bench/sqsweep.py`).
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

## Finer volume control

Build the `finevol` mod into your image and flash it. Stock firmware splits the volume knob into 15 steps plus mute,
and they are uneven: 1 dB apart near the top, up to 9 dB apart near the bottom. With the mod every step is 1 dB.

- The number of steps depends on **Max Vol Level** (or **Ear Max Vol** with an earphone plugged in):

  | Setting | Indoor, 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 |
  |---|---|---|---|---|---|---|---|---|
  | Steps | 21 | 24 | 26 | 28 | 30 | 32 | 34 | 36 |

- The quietest step, the loudest step and mute are the same as before. The middle of the knob's travel is quieter
  than it was, because the volume now rises evenly instead of mostly in the first part of the turn.
- FM broadcast radio and Bluetooth audio keep the stock steps.

## Battery voltage

Build the `volts` mod into your image and flash it. The upper right corner then shows the battery voltage, such as
`7.92`, instead of the battery icon.

- It turns red at the same point where the stock icon would be empty.
- It updates while you transmit too, so you can see how far the battery sags under load.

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

## 1.25 m and the rest of 200-286 MHz (`band220`)

Build the `band220` mod into your image and flash it. You can then type a frequency starting with 2 in VFO mode, and the knob
goes from VHF through 200-286 MHz to UHF. Without the mod the radio jumps to the top of VHF instead.

- **Receive only.** PTT gives the out-of-band message. The radio's transmitter has very little output on 222-225 MHz and turns most of the
  power into heat.
- Reception was tested on 222-225 MHz. The synthesizer locks on the whole range, but expect less sensitivity above 230 MHz.
