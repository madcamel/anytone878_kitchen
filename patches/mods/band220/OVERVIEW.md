# band220 mod — agent notes
Receive 200–286 MHz in VFO and channels, whatever the region byte. Transmit there stays refused.

- **Stock gate:** the 200 MHz tables (`rx_region_220`, `tx_region_220`) only count in **region 14**; in every other region
  `freq_clamp_to_region` and `vfo_step` force 200–309 MHz to the top of VHF. Region 14 in turn is reset to 0 at boot unless the factory
  option code matches (`option_220_ok`), so stock treats 220 MHz as a factory option. Band-unlock's region 1 row alone opens nothing.
- **Hooks:** the `bne` after each `region == 14` test → `nop` (6 sites), receive rows 200–286 for all regions except 1 (the baseline
  owns that row), `vfo_step` splits VHF/200 at 190 instead of 200.000 (else a step down from 200.000 bounces back),
  `rf_squelch_cal_apply` takes the VHF path so the squelch level counts (stock: one fixed threshold).
- `tx_freq_region_check` is left alone on purpose: PTT gives the out-of-band popup (0x11). It covers PTT and the call keys
  (callers: `xrefs.py tx_freq_region_check`). **Not proven for every automatic transmission** (alarm, DMR replies) on a 200 MHz channel.

## Receive
- The chip's data sheet lists 200–260 MHz; `0x0F[7:6]` switches to `10` there by itself. Front end = the VHF one (GPIO4).
- **No new filter curve is needed.** Stock's 220 table is a straight line from the 174 MHz point to the PWM maximum, not a measurement, but
  RSSI on 222–225 rises all the way to the maximum, so the maximum is the best there is, and 200–222 and 225–286 get the same. Entry 5
  of the table is never filled: 224.0–224.9 computes a PWM above 4095, which the timer treats as full.
- **Sensitivity is close to 2 m** (`bench/sens.py`, FM quieting, so independent of the RSSI scale; antennas included): 223.46 and 224.90
  need 1–8 dB more signal than 145.65 and 147.90, which differ by 4 dB themselves. 222.05 was worse and didn't repeat (raised idle level there).
- RSSI reads ~20 lower than on VHF for the same signal; idle RSSI falls further above 230 MHz. Nothing above 225 was tested with a signal.

## Transmit
One radio, HackRF beside it, antennas on both (so cross-band numbers carry a few dB of antenna error; same-frequency ones don't).
- It locks and transmits on frequency, but **~25 dB weaker than 2 m at the same PA drive** (147.9 against 222.05, 145.65 against 223.46;
  222–225 flat within 1 dB) while the battery sags ~80 % as much. The receive comparison went through the same antennas and lost
  at most ~8 dB, so the radio itself loses ~17 dB or more and most of the supply power stays in it as heat. No harmonic at 2f or 3f accounts for it.
- **A better antenna doesn't close the gap:** with a second antenna that receives 223.46 about 1 dB better than 147.90, transmit at drive 45 is still ~22 dB
  below 2 m. Output levels off towards drive 54 (+4, +2.7, +1.7 dB per 3 steps), so more drive buys little. Estimate from stock's 2 m levels, not
  measured: tens of mW.
- **GPIO7 does nothing:** stock drives it high for transmit on 165–300 MHz, but forcing it either way changes the level by ≤ 0.1 dB on 147.9 and
  222.05 (write confirmed by readback). No switched filter seems to be fitted.
- Stock has one drive value for all power levels (`cal_tx_power_220`, 54): "low" is not low. The PA opens at about 42 there (37 on 2 m).
- **The UHF transmit path is far worse:** GPIO5 forced high at 222.05 drops the level by more than 30 dB against the VHF path at the same drive (45–54;
  stock's UHF low power is 44, so that drive is enough to open the PA on UHF). Only GPIO5 was changed; the other pins stayed as stock sets them for 220.
- Untested: real output power and temperature (needs a dummy load and a power meter).
- To transmit for a test without reflashing: region byte = 14 in RAM (`bench/lib.py`).

## bench/
Run from the repo root with a HackRF: `rx220.py` filter sweep, `sens.py` sensitivity, `recip.py` signal over noise on both bands, `g7.py` stepped key-up under 1.5 s (drive,
GPIO7, GPIO5, harmonics), `verify.py` check of a flashed image. They transmit: ham bands only, they listen first and need your call sign.
