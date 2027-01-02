/* Firmware symbols for mods (D878UV V4.00). Every name here is resolved at link time from
 * annotations/names.txt (functions) and annotations/globals.txt (RAM globals) by patches/modbuild.py,
 * so a declaration only works if the name exists there. Add declarations as mods need them.
 * Builder symbols: MOD_RAM / MOD_RAM_END = this mod's private RAM slice (zeroed by nothing: the
 * mod must initialise it; at boot it holds whatever was there). MOD_BOOT_RAM / MOD_BOOT_RAM_END = the
 * mod's boot-RAM slice (mod.py RAM_BOOT; empty without it): dead stock stack, zeroed at every boot,
 * usable only after boot (never by code that can run while AppTaskStart is still starting tasks). */
#ifndef FW_H
#define FW_H
#include <stdint.h>

extern uint8_t MOD_RAM[] __attribute__((aligned(8)));   /* the builder aligns slices to 8 */
extern uint8_t MOD_RAM_END[];
extern uint8_t MOD_BOOT_RAM[] __attribute__((aligned(8)));
extern uint8_t MOD_BOOT_RAM_END[];

/* RAM globals */
extern volatile uint16_t adc_pc0_rx_audio;     /* RX audio, 12-bit, refreshed by ADC DMA */
extern volatile uint8_t  aprs_tx_on;           /* 1 while a packet (APRS, TNC) is being transmitted */
extern volatile uint8_t  ana_sq_open;          /* analog squelch (+CTCSS/DCS) open */
extern volatile uint8_t  ana_rx_audio_open;
extern volatile uint8_t  tim6_audio_mode;
extern volatile uint8_t  rf_tx_active;
extern volatile uint32_t rx_freq_10hz;
extern uint8_t *volatile rf_chan_rec;
extern volatile uint8_t  aprs_rx_frame_ready;
extern volatile uint8_t  aprs_rx_in_frame;
extern volatile uint8_t  aprs_rx_frame_len;
extern volatile uint8_t  aprs_rx_frame[300];
extern volatile uint16_t aprs_tx_holdoff;
extern volatile uint8_t  aprs_board_present;

/* functions */
void tim6_audio_zero_cross_period(void);
void tim6_set_rate(uint32_t period, uint32_t prescaler);
void TIM_Cmd(void *tim, int enable);
int  chan_is_digital(void);
void aprs_rx_frame_process(void);
void sigdec_select_for_channel(void);
int  ax25_fcs_check(volatile uint8_t *start, uint32_t offset);

#define TIM6 ((void *)0x40001000)

/* --- UI / keys / display (docs/ui.md) --- */
extern volatile uint8_t  screen_id;
extern volatile uint8_t  key_code;
extern volatile uint8_t  key_post_code;            /* key_post_wait posts this to p10 */
void key_post_wait(void);
extern volatile uint8_t  key_long_press;           /* 1 = this key event is a long press or its repeat */
extern volatile uint8_t  key_matrix_now;           /* matrix key held right now, 0 = none (~10 ms refresh) */
void encoder_poll(void);                           /* p14: posts pending knob detents as keys 0x11/0x12 */
void quick_picker_close(void);                     /* screens 0x0E/0x0F back to standby (or the running DMR call) */
extern const char *const *volatile popup_desc;      /* the popup's text: {line 1, line 2} */
uint32_t lcd_text_width(const char *s, uint32_t h, uint32_t max_chars, uint32_t max_px);   /* px, as lcd_text_centered centres by */
void ui_popup_show(uint32_t id);                   /* id = icon and layout; most show popup_desc's two lines */
extern volatile uint8_t  popup_id;                 /* stock popup drawn over any screen, 0 = none */
extern volatile uint8_t  factory_test_mode;
extern volatile uint8_t  radio_settings[256];
extern volatile uint32_t disp_dirty_bits;
extern volatile uint16_t ui_fg_color, ui_bg_color;
extern void (*volatile key_fn_table[112])(void);  /* RAM dispatch, index = key function ID */
extern void *volatile lcd_bus_sem;                 /* OS_EVENT*: LCD + keypad share PE7-14 */
void ui_key_handler(void);
void ui_render(void);
void ui_activity_wake(void);
void ptt_press(void);
void app_event_post(uint32_t bits);
void lcd_set_window(uint32_t x0, uint32_t y0, uint32_t x1, uint32_t y1);
void lcd_write_cmd(uint32_t cmd);
void lcd_text_centered(int x0, int x1, int y, int font_h, const char *s, int flag);

/* --- RF / channel (OVERVIEW "RF") --- */
extern volatile uint32_t rx_freq_a, rx_freq_b;     /* a = main side, b = sub (rf_freq_select_active) */
extern volatile uint32_t tx_freq_a, tx_freq_b;
extern uint8_t chan_rec_a[128];                    /* side A channel/VFO record */
extern uint8_t *volatile cur_chan_rec;             /* main side's channel/VFO record */
extern void *volatile at1846_bus_sem;              /* OS_EVENT*: AT1846S bus */
uint32_t at1846_read_reg(uint32_t reg);
void at1846_write_reg(uint32_t reg, uint32_t val);
void at1846_vhf_frontend_set(int on);              /* unlocked: hold at1846_bus_sem */
void at1846_uhf_frontend_set(int on);
void at1846_profile_analog(void);                  /* unlocked: 12.5 kHz analog register profile, incl. page 1 (0x7F) */
void sides_reload_freqs(void);
void chan_apply(void);
void settings_save_nand(void);                     /* radio_settings[0..0xEF] (+ zone channels) -> NAND 0x2500000 A/B */
void chan_rec_save_current(void);                  /* cur_chan_rec -> NAND (VFO block or its memory channel) */
void rf_cmd_post(uint32_t cmd);
void rf_chan_rec_select(void);                     /* rf_chan_rec = cur_chan_rec or the other side's, by rf_side */
extern volatile uint16_t at1846_reg1f_shadow;      /* chip GPIO pins: [9:8] VHF front end, [1:0] UHF (3 on, 2 off) */
extern volatile uint8_t  rf_side;                  /* side the RF is on now: 0 A, 1 B */
uint32_t ana_squelch_level_get(uint32_t side);      /* the user's analog squelch level, 0 = open */
void at1846_set_freq(uint32_t f);                  /* regs 05, 29, 2A; takes effect on the next RX start. Hold at1846_bus_sem */
void rf_freq_select_active(void);                  /* rx_freq_10hz/tx_freq_10hz from the _a or _b pair, by rf_side */
void freq_10hz_to_bcd(uint32_t f, uint8_t *out);
void ui_draw_text_centered(uint32_t font, uint32_t x0, uint32_t x1, uint32_t y0, uint32_t y1, uint32_t h,
                           const uint8_t *txt);   /* (arg roles from the standby painters' calls) */
void frontend_tune_pwm_write(uint32_t v);          /* RX tracking filter (TIM3 CCR1) */
extern volatile uint16_t rf_tune_cal_vhf[39], rf_tune_cal_220[6], rf_tune_cal_uhf[13];
void ui_popup_close(void);
void key_pf_main_ch_switch(void);                  /* stock A/B switch of the main side (screen 0/9 only) */
void key_pf_vfo_mr(void);                          /* stock VF/MR toggle of the main side (screen 0/9 only) */

/* --- stock memory scan (driven from task_p14 by scan_tick -> scan_mem_step) --- */
extern volatile uint8_t  scan_mode;                /* 0 off, 1 VFO, 2 memory, 3/4 other */
extern volatile uint8_t  scan_idx;                 /* index into scan_list; 0x32 = the selected-channel slot */
extern volatile uint8_t  scan_list_count;
extern volatile uint8_t  scan_dir;                 /* 1 up, 0 down */
extern volatile uint16_t scan_list[50];            /* channel numbers, 0xFFFF = empty */
extern volatile uint16_t scan_dwell_10ms;          /* per-step countdown (tmr_10ms_dmr_cb) */
extern volatile uint16_t zone_chans_a[250], zone_chans_b[250];   /* current zone's channel numbers per side */
extern volatile uint16_t scan_sel_pos;             /* zone position of the selected channel (the 0x32 slot) */
extern volatile uint8_t  scan_sel_in_list;         /* selected channel is a list member: no 0x32 slot */
void scan_idx_step(void);                          /* scan_idx +/- 1 with wrap (no priority logic) */
uint32_t scan_idx_next_valid(uint32_t idx, uint32_t dir);   /* first used, non-deleted entry from idx */
int  scan_idx_is_priority(void);                   /* scan_idx is a priority channel */
void scan_dwell_reset(void);                       /* end of a stock step: dwell 40 ms, step state cleared */
void scan_rec_load(void);                          /* scan_list[scan_idx] (or the selected slot) -> cur_chan_rec */
void scan_stop(void);                              /* memory: reloads zone_chans[zone_pos_saved()] and applies it */
uint32_t zone_pos_saved(uint32_t zone, uint32_t side);   /* zone's saved position from NAND 0x2500100/0x2500300 */
extern volatile uint8_t  zone_pos_a, zone_pos_b;   /* live zone position per side (chan_rec_save_current target) */
void keypad_scan(void);                            /* p14 key poll: matrix read, debounce, posts released keys
                                                      to p10 and waits until handled (key_post_wait) */
void chan_change_ui_post(void);                    /* standby redraw after a channel change (what stock scan posts) */
extern volatile uint8_t backlight_lit;             /* 1 while the LCD backlight is on */
/* VFO scan (scan_mode 1): scan_vfo_step -> vfo_step(dir, 0): next frequency (step table, range or
 * region edges) -> freq_10hz_to_bcd(f, cur_chan_rec) -> reload, apply, delay, scan_dwell_reset */
extern volatile uint8_t  vfo_scan_range_on;
extern volatile uint32_t vfo_scan_lo, vfo_scan_hi;    /* 10 Hz units */
extern volatile uint8_t  vfo_zone_reload[2];       /* per side: vfo_step reloads the zone channel afterwards */
extern const volatile uint32_t rx_region_uhf[36], rx_region_vhf[36], rx_region_220[36];  /* 18 lo, 18 hi per region */
extern const volatile uint32_t freq_step_table[10];   /* radio_settings[8] -> VFO step, 10 Hz units */
uint32_t freq_step_wrap(uint32_t f, uint32_t hi, uint32_t lo, uint32_t step, uint32_t up);   /* +-step, wraps */
extern volatile uint8_t  region_info[8];           /* +3 = region index (band tables) */
void chan_rec_read_nand(uint32_t chan, uint8_t *dst);   /* raw 0x80-byte channel record (2 x 0x40 SPI reads) */
int  nand_blk_is_active(uint32_t addr);            /* A/B bank select: this 0x40000 block (else +0x20000) */
void spiflash_read_span(uint32_t addr, uint8_t *dst, uint32_t n);   /* takes spiflash_bus_sem; 2 KB page cache */

/* --- USB CDC link (docs/pc_link.md) --- */
extern volatile uint8_t  pc_buf[1024];             /* EP3 OUT packets land at [0..63] */
extern uint8_t usb_cdc_handle[];
extern volatile uint32_t usb_rx_pending_len;       /* low 16 bits = OUT packet length; stock clears it 32-bit */
extern volatile uint8_t  usb_rx_done;              /* OUT transfer complete, EP not re-armed yet */
extern volatile uint8_t  usb_dev_state;            /* 3 = configured */
extern volatile uint8_t  usb_tx_done;
extern volatile uint32_t usb_tx_len;
extern volatile uint8_t  powersave_active;
extern volatile uint16_t powersave_hold;
void usb_cdc_rx_arm(void *handle);
void usb_ep_tx_start(void *handle, uint32_t ep, const void *buf, uint32_t len);   /* copies the first packet at once */
void radio_quiesce_for_pc(void);

/* --- APRS TX (docs/aprs.md) --- */
extern volatile uint8_t  sig_seq_state;            /* != 0 while the AFSK frame is going out */
extern volatile uint8_t  aprs_tx_restore_after;
extern volatile uint8_t  aprs_tx_frame[500];       /* 0x7E, body, FCS, 0x7E; destroyed while sent */
extern volatile uint16_t aprs_tx_frame_len;        /* total incl. both flags */
extern volatile uint32_t aprs_tx_freq_10hz;
extern volatile uint8_t  aprs_preamble_flags;     /* APRS setting: flags before a frame */
extern volatile uint32_t tx_freq_10hz;
void aprs_build_tx_frame(void);

/* --- volume (patches/mods/finevol/OVERVIEW.md) --- */
extern volatile uint32_t vol_knob_avg, vol_knob_last;
extern volatile uint8_t  vol_level_cur;            /* what battery_monitor_step compares with; 0xFF = refresh */
extern volatile uint8_t  vol_level;                /* 0-15, everything else reads this */
extern volatile uint8_t  vol_pc_override;
extern volatile uint8_t  earphone_plugged;
extern volatile uint8_t  bt_factory_test;
extern const volatile uint8_t vol_gain_idx[135];   /* [Max Vol 0-8][level-1] -> vol_gain_code index */
extern const volatile uint8_t vol_gain_code[36];   /* codec gain codes, -6..+29 dB */
void battery_volume_init(void);
uint32_t vol_knob_level(void);                     /* 0-15; changes vol_knob_avg */
void vol_level_set(uint32_t level);                /* popup + vol_level_apply */

/* --- battery (patches/mods/volts/OVERVIEW.md) --- */
extern volatile uint16_t battery_10mv;             /* battery voltage, 10 mV units */
void battery_icon_level_update(void);

/* --- menus (docs/ui.md) --- */
extern const char *const *volatile list_items;
extern volatile uint32_t list_count;
extern volatile uint32_t list_cursor;
uint32_t menu_top_hide_count(uint32_t n);
uint32_t menu_top_vis_to_id(uint32_t vis);
void menu_goto_node(uint32_t node, uint32_t redraw);
extern volatile uint8_t  menu_icon_shift;          /* top-menu icon slot +1 for IDs >= 8 */
/* one menu row's icon: clears around it, blits the 16x16 RGB565 icon at SPI flash addr to (ix, iy) */
uint32_t menu_icon_row(int x0, int y, int w, int h, int ix, int iy, uint32_t addr);
void lcd_bus_put_byte(uint32_t b);                 /* LCD 8080 bus: caller drives CS PB12, RS PB10, WR PB13 */
void GPIO_SetBits(void *port, uint32_t pins);
void GPIO_ResetBits(void *port, uint32_t pins);
#define GPIOB ((void *)0x40010C00)
void status_bar_paint(void);                       /* top status row, screens < 0x0D */
uint32_t lcd_draw_text(uint32_t x, uint32_t y, int w, int h, int font, const char *s, int a7, int a8);
void lcd_fill_rect_rounded(uint32_t x0, uint32_t y0, uint32_t x1, uint32_t y1, uint32_t color);
void paint_standby(void);
void standby_sub_layout(void);              /* row offsets of the standby screen for the sub-channel setting */

/* --- APRS popup painter (paint_screen_0c) and record on screen --- */
extern volatile uint8_t  aprs_rec_call[6];         /* source call drawn on the ID line */
void ui_text_field(uint32_t x, uint32_t y, uint32_t w, uint32_t h, uint32_t x2, uint32_t y2, uint32_t fh,
                   const char *s, uint32_t color);
void ui_text_field_mid(uint32_t x, uint32_t y, uint32_t w, uint32_t h, uint32_t x2, uint32_t y2, uint32_t fh,
                       const char *s, uint32_t color);
void aprs_rx_show(void);
int  ptt_forbidden(void);                          /* ptt_press's TX admit checks: main / other side */
int  ptt_forbidden_other(void);
void rf_cmd_apply_hi(uint32_t cmd);                /* TX side of the RF command task */
void rf_cmd_apply_lo(uint32_t cmd);                /* RX side: reloads the channel's chip profile */

/* --- DMR data calls (mods/dmrmodem/OVERVIEW.md) --- */
extern volatile uint32_t sct_evt_mask;             /* baseband events pending; b6 = frame in sct_data_latched, b10 = chip wants a frame */
extern volatile uint8_t  sct_data_latched[29];     /* last received burst: prop, length, payload */
extern volatile uint8_t  sct_ev_dmr_cc;            /* colour code of the last frame */
extern volatile uint8_t  sct_ev_slot_found;        /* last DMR timing report */
extern volatile uint8_t  dmr_cc_rx;                /* colour code frames must have */
extern volatile uint8_t  dmr_call_phase;           /* 1 = a call is being received */
extern volatile uint8_t  dmr_peer_id_bcd[4];       /* the caller */
extern volatile uint8_t  dmr_rx_dst_group, dmr_rx_dst_be24[3];   /* who is called: 1 = talkgroup, ID */
extern volatile uint8_t  rx_audio_open;            /* received audio reaches the speaker, analog or DMR */
void nand_write(uint32_t addr, const void *buf, uint32_t n);
void tone_mbox_flush_pending(void);
int  dmr_call_type_allowed(uint32_t type);         /* -1 = refused */
void sct_tx_switch_digital(uint32_t want);
extern volatile uint8_t  dmr_call_type;            /* 4 = data */
extern volatile uint8_t  dmr_data_tx_block;
extern volatile uint8_t  dmr_tx_bursts;            /* TX slots after which EXTI0 unkeys a non-voice call */
extern volatile uint8_t  dmr_link_state;           /* start of the 60-byte call status block */
void sct_status_publish(volatile void *status);    /* call status -> MCU tasks and EXTI0 */
extern volatile uint8_t  dmr_msg_call_kind, dmr_msg_retries, dmr_msg_group;
void sct_data_frame_store(void);
void sct_tx_queue_step(void);
void dmr_data_tx_start(void);
void dmr_tx_slot_setup(void);
void sct_set_work_mode(const void *mode3);
void sct_set_digc_data_frame(const void *frame);   /* prop, length, payload */
uint32_t sct_op_dispatch(uint32_t op, uint32_t field, uint32_t bank, const void *data, uint32_t n);
void dmr_rx_quiesce(void);
void dmr_bb_wait_idle(void);
void dmr_bb_cmd_enqueue(uint32_t op, uint32_t arg, uint32_t type, uint32_t extra);
void evt_enqueue(uint32_t ev);                     /* -> p11 */

/* --- uC/OS-II --- */
extern void *volatile OSTCBPrioTbl[64];
extern volatile uint8_t OSPrioCur;                /* priority of the running task (10 UI, 14 housekeeping) */
extern volatile uint32_t OSTime;                   /* 5 ms ticks since boot (also after a warm reset) */
void OSSemPend(void *ev, uint32_t timeout, uint8_t *err);
uint32_t OSSemPost(void *ev);
void OSTimeDly(uint32_t ticks);                    /* 5 ms ticks */
void OSSchedLock(void);                            /* no task switch until OSSchedUnlock; never pend inside */
void OSSchedUnlock(void);
uint32_t OSTaskCreate(void (*task)(void *), void *arg, uint32_t *ptos, uint32_t prio);
#endif
