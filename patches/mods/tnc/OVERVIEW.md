# tnc mod — agent notes
KISS TNC on the USB port; AFSK1200 RX via `aprs_rx.c`, TX through the stock APRS AFSK path. User/host side: `docs/aprs.md` "The tnc mod", `tools/kiss.py`.

## Structure
- `#include`s `../aprs_rx/aprs_rx.c` through its `APRS_DEMOD_ON` / `APRS_ON_FRAME` override points; `MAXF` raised to 332 (full-length AX.25). So it shares aprs_rx's hooks: either/or with `aprs_rx` and `capture`, chains with `ais`.
- RAM 2624 B. Mod RAM survives warm resets (`flash.py reset`); detect a reboot as `OSTime` going backwards.

## Hooks
| Site | Call replaced | Purpose |
|---|---|---|
| 0x08081158 | `usb_pc_link_step` → `usb_cdc_rx_arm` | In TNC mode consume the packet as KISS, zero `usb_rx_pending_len` (no CPS dispatch), re-arm only when the decoder has room → host NAK flow control. `usb_rx_done` stays 1 so stock re-calls the hook every loop |
| 0x080813E4 | p3 → `radio_quiesce_for_pc` | 10 ms tick: KISS out ≤63 B/packet via `usb_ep_tx_start` (no ZLP; first packet copied at once) + CSMA/TX state machine |
| 0x0806ED56 | `aprs_tx_frame_prepare` → `aprs_build_tx_frame` | our frame when keyed |
| 0x080452A8 | `menu_L1_show` → `menu_top_hide_count` | +1 top-menu row. Logical ID 12 = row after the last visible one for every hide combination; label in a RAM copy of `list_items` |
| 0x08045A50 | `menu_L1_enter` → `menu_goto_node` | toggle mode; redraw event 0x607E5 |
| 0x08038C0A / 0x08038C34 | `menu_icon_row` | icon slot 11/12 is erased SPI flash: paint our 16×16 after the stock draw |
| 0x0803F8D8 | `paint_standby` → `status_bar_paint` | red "TNC" at x 0x58–0x6F |

## Mode and TX
- `tnc_mode_apply` runs in p3 only; menu and `kiss.py on` just post `req`. It turns dual watch off and clears main channel mode bits (RAM), storing originals + on-flag in spare `radio_settings` 0x54–0x56 persisted with `settings_save_nand` → survives power cycles, re-applied 100 p3 loops after boot.
- TX: `aprs_tx_freq_10hz` ← `tx_freq_a`, `rf_cmd_post(0x16)`, `aprs_tx_restore_after`=1. Refused unless main is pure analog with `tx_freq_a`==`rx_freq_a`.
- Turning TNC on while `ais` is active saves ais's paused dual-watch setting as the "original".

## Gotchas
- The debug channel is served before the hook, so it coexists. A mid-frame 64-byte KISS chunk that is byte-identical to a D1 poke packet would be executed as a poke (~1e-7).
