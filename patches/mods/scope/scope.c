/* scope: on-radio spectrum waterfall for the band the radio is tuned to (VHF / mid / UHF).
 *
 * Open:  assign key function 55 "Predicting" (a no-op in V4.00) to any PF/P key in the radio's key
 *        menu; this mod installs scope_open in key_fn_table[55]. Opens from the standby screen.
 * Keys:  knob CW/CCW (0x11/0x12) move the cursor (accelerated: fast turning moves up to 8 columns/detent); Up/Down (0x0F/0x10) waterfall speed (160/80/40/20
 *        measurements per row); P2 (0x14) zooms in x8 around the cursor, and at
 *        the finest level tunes the main VFO (RAM) to the cursor and exits; P1 (0x13) zooms out,
 *        exits at the full band; Exit (0x0E) exits; PTT exits (radio restored) and then transmits.
 * Screen (160x128, screen_id SCOPE_ID = 0x22, see the define for why exactly that value):
 *        y 0-15 span (or exact frequency at the finest level), y 16-43 spectrum of the latest
 *        sweep with cursor and zoom bracket, line at y 45, y 48-111 waterfall (newest on top: 64
 *        sweeps, or 32 drawn 2 px tall at 160 measurements per row), y 112-127 cursor frequency,
 *        dB and speed.
 *
 * Hooks (task_p10_keys_ui, task_p12_display): bl ui_key_handler -> scope_key, bl ptt_press ->
 * scope_ptt, bl ui_render -> scope_render. Each passes through to stock unless the scope is open.
 * Scanning runs in its own uC/OS task (priority SCAN_PRIO, created on first open) and drives the
 * AT1846S under at1846_bus_sem: write 0x29/0x2A, RX restart via 0x30, wait DWELL_MS (fast AGC 0x33,
 * RSSI averaging 2, timed on the DWT cycle counter), check the synthesizer readback, read RSSI
 * (median of 3). On open it loads the stock 12.5 kHz analog profile, so a 25 kHz channel (or a
 * dual-watch peek's profile) can't skew the readings. Drawing happens only in p12 under lcd_bus_sem
 * (the LCD shares PE7-14 with the keypad matrix). While open: dual watch and power save paused,
 * squelch thresholds maxed (0x49), the band's RX front end on. Stock RF re-entries (task_p7) can
 * reload a channel profile over the scope's setup mid-scan; measure() detects it on the 0x33 AGC
 * sentinel and re-arms. Exit restores through the stock path
 * (sides_reload_freqs + chan_apply + rf_cmd_post(1)), done by the scan task.
 * Integer only. Measurements behind the numbers: OVERVIEW "RF path" (scanning, front ends). */
#include "fw.h"

#define SCOPE_ID   0x22          /* ui_render paints nothing for it, and no code tests for it. NOT above
                                    0x22: radio_quiesce_for_pc treats any screen_id > 0x22 as PC programming
                                    mode and freezes the OS (pc_mode_active). >= 0x21 pauses battery_monitor_step. */
_Static_assert(SCOPE_ID <= 0x22 && SCOPE_ID != 0x13 && SCOPE_ID != 0x21, "screen id collides with stock modes");
#define FN_ID      55            /* key function "Predicting" */
#define SCAN_PRIO  15
#define DWELL_MS   15            /* RSSI settle after an RX restart with AGC_33 and averaging AVG: the floor
                                    and strong carriers are true from ~6 ms, a +15 dB carrier only from ~13-15 ms
                                    (single reads at 13 ms still 10 dB low now and then). Stock AGC is still
                                    7 dB low on it at 27 ms; the old 20 ms dwell read it 8 dB low.
                                    regprobe/README.md */
#define EARLY_MS   7             /* adaptive dwell: first read. Empty channels and strong carriers are already
                                    true here, so they stop; only readings between floor+EARLY_EMPTY and
                                    floor+EARLY_STRONG (a weaker carrier still rising) wait for DWELL_MS.
                                    Full sweeps: mean ~8 ms instead of 15, steady carriers (+11..+40 dB)
                                    within +-3 dB of an 80 ms reference, ~11% of channels take the long wait */
#define EARLY_EMPTY  2           /* dB above the running raw floor */
#define EARLY_STRONG 18
#define FLOOR_N    40            /* raw final readings kept for that floor (30th percentile) */
#define AVG        2             /* AT1846S 0x5A[11:10] RSSI averaging while scanning (stock: 3) */
#define AGC_33     0x44DD        /* AT1846S 0x33 ("AGC number") while scanning: the stock DMR-profile value.
                                    With the analog profile's 0x4493 the AGC hunts after every RX restart
                                    (floor +20 dB, carriers -15 dB at 5 ms; true only after ~27 ms). The stock
                                    exit (profile reload) restores it. */
#define CYC_PER_MS 120000u       /* SYSCLK 120 MHz (DWT cycle counter) */
#define SPEEDS     4             /* row = COLS >> speed measurements; Up/Down change it */
#define COLS       160
#define ROWS       64            /* waterfall height in pixels */
#define WF_ROWS    32            /* history rows, drawn 2 px tall */
#define WF_BYTES   (WF_ROWS * COLS / 2)   /* one 4-bit level per column, at every speed */
#define STACK_W    288           /* scan task, 1152 B in the boot-RAM slice (mod.py RAM_BOOT): the STOP path
                                    runs stock chan_apply here (static worst case ~800 bytes plus exception
                                    frames; measured high-water 328 B, hwtest.py). Zeroed at boot, painted at
                                    task creation. */
#define WF_Y       48
#define SP_Y       16
#define SP_H       28            /* spectrum y 16..43, separator line y 45 */
#define SEP_Y      45
#define FT_Y       112
#define FINAL_SPAN 400000u       /* 10 Hz units (4 MHz): <= 25 kHz per column = finest level */
#define SLOT       2500u         /* 25 kHz sub-slot at coarse levels */
#define STEP_TUNE  1250u         /* tune rounding: 12.5 kHz */
#define DECAY      2             /* dB per sweep, peak hold at coarse levels */
#define POST_BIT   0x40000000u   /* app_event_post bit for "scope changed" */
#define MAGIC      0x31706353u   /* "Scp1" */

enum { ST_IDLE, ST_RUN, ST_STOP, ST_HALT, ST_HALTED };   /* STOP: task restores; HALT: p10 does */
enum { D_FULL = 1, D_ROW = 2, D_CUR = 4, D_COLS = 8 };   /* D_COLS: spectrum columns sp_lo..sp_hi only */
#define QUICK      8             /* first sweep of a new view: one measurement per 8 columns, no waterfall row */
#define POST_EVERY 4             /* live spectrum: wake the renderer every 4 measurements (~30 Hz) */

struct state {
    uint32_t magic;
    volatile uint8_t state;       /* ST_* */
    volatile uint8_t dirty;       /* D_* for the renderer */
    volatile uint8_t to_standby;  /* exit: also return the screen to standby */
    volatile uint8_t cursor;      /* column 0..COLS-1 */
    volatile uint8_t level;
    uint8_t  acquired, div, nrows, head;
    uint8_t  saved_dw, saved_ps, col;
    volatile uint32_t gen;        /* bumped by every zoom: the scan restarts its sweep */
    volatile uint32_t start, span;/* view, 10 Hz units */
    uint32_t lo, hi;              /* band, 10 Hz units */
    volatile uint32_t tune;       /* != 0: tune the main VFO here on exit */
    uint32_t row_gen, rows_done, v30;
    int32_t  floor;               /* dB, smoothed noise floor (x4) */
    uint8_t  cur[COLS];           /* latest sweep, dB (0 = no data); peak-held at coarse zoom */
    uint8_t  hist[WF_BYTES];      /* 4-bit palette indices, ring of WF_ROWS full-width rows, newest at head */
    volatile uint8_t speed;       /* 0..SPEEDS-1: each measurement covers 1 << speed columns */
    uint16_t v5a;                 /* stock 0x5A (RSSI averaging), restored on exit */
    uint8_t  fl_ring[FLOOR_N];    /* last raw final readings (not peak-held): the adaptive dwell's floor */
    uint8_t  fl_n, fl_i;          /* fill count (reset on open and every new view), next slot */
    uint32_t knob_t;              /* DWT cycle count at the last knob detent (knob acceleration) */
    uint8_t  knob_dir;            /* its direction: 1 CW, 2 CCW */
    volatile uint8_t sp_lo, sp_hi;/* spectrum columns measured since the last draw (lo > hi: none) */
    volatile uint8_t quick;       /* the coarse first sweep of a new view is running */
    uint8_t  npost;               /* measurements since the last renderer wake-up */
};
#define S ((struct state *)MOD_RAM)
#define STK ((uint32_t *)MOD_BOOT_RAM)   /* the scan task's stack: dead AppTaskStart stack, free after boot */
_Static_assert(STACK_W * 4 <= MOD_BOOT_RAM_SIZE, "scan stack doesn't fit the boot-RAM slice");
_Static_assert(sizeof(struct state) <= MOD_RAM_SIZE, "struct state doesn't fit the RAM slice");
/* layout pinned for patches/mods/scope/mod.py (test reads the state by offset) */
_Static_assert(__builtin_offsetof(struct state, gen) == 16 && __builtin_offsetof(struct state, start) == 20 &&
               __builtin_offsetof(struct state, tune) == 36 && __builtin_offsetof(struct state, cur) == 56 &&
               __builtin_offsetof(struct state, hist) == 216 && __builtin_offsetof(struct state, speed) == 2776 &&
               __builtin_offsetof(struct state, sp_lo) == 2829 &&
               __builtin_offsetof(struct state, quick) == 2831,
               "struct state layout changed: update mod.py");

static const uint16_t PAL[16] = {
    0x0000, 0x0008, 0x0010, 0x0018, 0x001F, 0x021F, 0x041F, 0x05FF,
    0x07FF, 0x07EF, 0x07E0, 0x5FE0, 0xAFE0, 0xFFE0, 0xFD20, 0xF800,
};

/* ---------------- helpers ---------------- */
static int running(void) { return S->magic == MAGIC && S->state == ST_RUN; }

static uint32_t colfreq(uint32_t c)  /* centre of column c */
{
    return S->start + (S->span * (2 * c + 1)) / (2 * COLS);
}

static uint32_t clamp_start(uint32_t centre, uint32_t span)
{
    uint32_t s = centre > span / 2 ? centre - span / 2 : 0;
    if (s < S->lo) s = S->lo;
    if (s + span > S->hi) s = S->hi - span;
    return s;
}

static uint32_t col_of(uint32_t f)
{
    if (f <= S->start) return 0;
    uint32_t c = (f - S->start) * COLS / S->span;
    return c >= COLS ? COLS - 1 : c;
}

/* History layout: every row holds all COLS columns whatever the speed (coarser speeds repeat each
 * measurement across its columns, as cur[] does), so a speed change needs no conversion: old rows stay
 * as they were, new rows come at the new resolution. */
_Static_assert(WF_ROWS * 2 == ROWS, "rows are drawn 2 px tall");

static uint32_t level_of(uint32_t db)
{
    int32_t v = ((int32_t)db - (S->floor >> 2) + 2) / 3;
    return v < 0 ? 0 : v > 15 ? 15 : (uint32_t)v;
}

/* ---------------- LCD (only from p12 inside scope_render, lcd_bus_sem held) ---------------- */
#define GPIOB_BSRR (*(volatile uint32_t *)0x40010C10)
#define GPIOB_BRR  (*(volatile uint32_t *)0x40010C14)
#define GPIOE_ODR  (*(volatile uint32_t *)0x4001180C)

static void px_begin(uint32_t x0, uint32_t y0, uint32_t x1, uint32_t y1)
{
    lcd_set_window(x0, y0, x1, y1);   /* screen y -> CASET (fast axis), x -> RASET */
    lcd_write_cmd(0x2C);
    GPIOB_BRR = 1u << 12;             /* CS low */
    GPIOB_BSRR = 1u << 10;            /* D/CX = data */
}

static void px_byte(uint32_t b)
{
    GPIOE_ODR = (GPIOE_ODR & 0x807Fu) | (b << 7);
    GPIOB_BRR = 1u << 13;             /* WR pulse */
    GPIOB_BSRR = 1u << 13;
}

static void px(uint32_t c) { px_byte(c >> 8); px_byte(c & 0xFF); }
static void px_end(void) { GPIOB_BSRR = 1u << 12; }

static void fill(uint32_t x0, uint32_t y0, uint32_t x1, uint32_t y1, uint32_t c)
{
    px_begin(x0, y0, x1, y1);
    for (uint32_t n = (x1 - x0 + 1) * (y1 - y0 + 1); n; n--)
        px(c);
    px_end();
}

static char *put_mhz(char *p, uint32_t f, int dec)   /* f in 10 Hz units */
{
    uint32_t mhz = f / 100000, frac = f % 100000, d = 10000;
    char t[4];
    int n = 0;
    do { t[n++] = (char)('0' + mhz % 10); mhz /= 10; } while (mhz);
    while (n) *p++ = t[--n];
    *p++ = '.';
    for (int k = 0; k < dec; k++) { *p++ = (char)('0' + frac / d); frac %= d; d /= 10; }
    return p;
}

static void text(int y, const char *s)
{
    uint16_t fg = ui_fg_color, bg = ui_bg_color;
    fill(0, y, COLS - 1, y + 15, 0);
    ui_fg_color = 0xFFFF;
    ui_bg_color = 0x0000;
    lcd_text_centered(0, COLS - 1, y, 16, s, 0);
    ui_fg_color = fg;
    ui_bg_color = bg;
}

static void draw_header(void)
{
    char b[24], *p = b;
    if (S->span <= FINAL_SPAN) {
        p = put_mhz(p, colfreq(S->cursor), 4);
    } else {
        p = put_mhz(p, S->start, 3);
        *p++ = '-';
        p = put_mhz(p, S->start + S->span, 3);
    }
    *p++ = ' '; *p++ = 'M'; *p++ = 'H'; *p++ = 'z'; *p = 0;
    text(0, b);
}

static void draw_footer(void)
{
    char b[24], *p = b;
    uint32_t c = S->cursor, db = S->cur[c];
    p = put_mhz(p, colfreq(c), S->span <= FINAL_SPAN ? 4 : 3);
    *p++ = ' '; *p++ = ' ';
    if (db) {                                     /* RSSI register value (chip dB scale) */
        if (db >= 100) *p++ = (char)('0' + db / 100);
        if (db >= 10) *p++ = (char)('0' + db / 10 % 10);
        *p++ = (char)('0' + db % 10);
        *p++ = 'd'; *p++ = 'B';
    } else {
        *p++ = '-'; *p++ = '-';
    }
    *p++ = ' '; *p++ = ' '; *p++ = 'x';           /* waterfall speed (Up/Down) */
    *p++ = (char)('0' + (1 << S->speed));
    *p = 0;
    text(FT_Y, b);
}

static void draw_cols(uint32_t c0, uint32_t c1)
{
    uint32_t cur = S->cursor, half = S->span <= FINAL_SPAN ? 0 : COLS / 16;
    px_begin(c0, SP_Y, c1, SP_Y + SP_H - 1);
    for (uint32_t c = c0; c <= c1; c++) {
        uint32_t db = S->cur[c], lv = db ? level_of(db) : 0, h = db ? (lv + 1) * SP_H / 16 : 0;
        uint32_t edge = half && (c + half == cur || c == cur + half);
        for (uint32_t y = 0; y < SP_H; y++) {
            uint32_t col;
            if (c == cur) col = 0xFFFF;
            else if (SP_H - y <= h) col = PAL[lv];
            else if (edge) col = 0x8410;
            else col = 0x0000;
            px(col);
        }
    }
    px_end();
}

static void draw_spectrum(void) { draw_cols(0, COLS - 1); }

static void draw_waterfall(void)
{
    px_begin(0, WF_Y, COLS - 1, WF_Y + ROWS - 1);
    for (uint32_t c = 0; c < COLS; c++) {
        for (uint32_t i = 0; i < ROWS; i++) {
            uint32_t age = i >> 1, r = (S->head + WF_ROWS - age) % WF_ROWS;
            uint32_t v = age < S->nrows ? (S->hist[r * (COLS / 2) + (c >> 1)] >> ((c & 1) * 4)) & 15 : 0;
            px(PAL[v]);
        }
    }
    px_end();
}

/* ---------------- RF (scan task; bus semaphore held around chip access) ---------------- */
#define DEMCR      (*(volatile uint32_t *)0xE000EDFC)
#define DWT_CTRL   (*(volatile uint32_t *)0xE0001000)
#define DWT_CYCCNT (*(volatile uint32_t *)0xE0001004)

/* Sleep most of the dwell (other tasks run), spin the last few ms on the cycle counter for an exact
 * DWELL_MS instead of rounding up to whole 5 ms ticks. Without a running counter (emulator) the
 * OS sleep alone is used. */
static void dwell(uint32_t t0, uint32_t ms)
{
    uint32_t el = (DWT_CYCCNT - t0) / CYC_PER_MS;
    if (ms >= el + 5)
        OSTimeDly((ms - el) / 5);                 /* whole 5 ms ticks that fit (the first sleeps 0..5 ms),
                                                     then spin; only idle runs below prio 15 */
    uint32_t now = DWT_CYCCNT;
    if (now == t0)
        return;
    while (DWT_CYCCNT - t0 < ms * CYC_PER_MS)
        ;
}
static void bus_take(void) { uint8_t e; OSSemPend(at1846_bus_sem, 0, &e); }
static void bus_give(void) { OSSemPost(at1846_bus_sem); }

/* Chip configuration for scanning: stock 12.5 kHz analog profile, fast AGC, max squelch thresholds,
 * band front end. Re-run when the stock RF path re-enters (see measure). */
static void chip_setup(void)
{
    bus_take();
    at1846_profile_analog();                      /* 12.5 kHz analog profile (incl. the page-1 AGC table),
                                                     whatever the channel or a dual-watch peek left loaded */
    S->v30 = (at1846_read_reg(0x30) & 0xFFFF) & ~0x3000u;   /* 12.5 kHz filter/DSP band mode */
    at1846_write_reg(0x5A, (S->v5a & ~0x0C00u) | (AVG << 10));
    at1846_write_reg(0x33, AGC_33);               /* fast-settling AGC */
    at1846_write_reg(0x05, 0x8763);               /* normal reference mode (readback scale) */
    at1846_write_reg(0x49, 0x3FFF);               /* squelch thresholds max: keep audio shut */
    if (S->lo < 30000000u) { at1846_uhf_frontend_set(0); at1846_vhf_frontend_set(1); }
    else { at1846_vhf_frontend_set(0); at1846_uhf_frontend_set(1); }
    bus_give();
}

static void acquire(void)
{
    S->saved_dw = radio_settings[0x2D];
    S->saved_ps = radio_settings[0x0B];
    radio_settings[0x2D] = 0;                     /* dual watch: would retune over the scan */
    radio_settings[0x0B] = 0;                     /* power save: sleeps the front ends */
    DEMCR |= 1u << 24;                            /* TRCENA, then the DWT cycle counter */
    DWT_CTRL |= 1u;
    bus_take();                                   /* stock 0x5A (RSSI averaging): saved once, profile
                                                     reloads don't rewrite it, so it must not be re-read */
    S->v5a = (uint16_t)at1846_read_reg(0x5A);
    bus_give();
    chip_setup();
    S->acquired = 1;
}

static int main_is_vfo(void) { return radio_settings[0x15 + (radio_settings[0x2C] & 1)] == 1; }

/* Give the radio back: settings, optional tune, stock retune (front end, filter, 0x49, profile).
 * A tune goes to the main VFO only: from channel mode the stock V/M toggle runs first (needs the
 * standby screen), and if the side is still not in VFO mode the tune is dropped rather than written
 * into a memory channel. No tune: the mode is left as it was. */
static void restore(void)
{
    if (S->acquired) {
        radio_settings[0x2D] = S->saved_dw;
        radio_settings[0x0B] = S->saved_ps;
        bus_take();
        at1846_write_reg(0x5A, S->v5a);           /* the stock profile reload doesn't rewrite it */
        bus_give();
        S->acquired = 0;
    }
    uint32_t t = S->tune;
    S->tune = 0;
    if (S->to_standby && screen_id == SCOPE_ID)
        screen_id = 0;
    if (t && screen_id == 0 && !main_is_vfo())
        key_pf_vfo_mr();                          /* stock: VF/MR flag, VFO record load, reload, apply */
    if (t && cur_chan_rec && main_is_vfo()) {
        uint8_t bcd[4];                           /* RX freq of the VFO record, RAM only */
        freq_10hz_to_bcd(t, bcd);
        for (int i = 0; i < 4; i++) cur_chan_rec[i] = bcd[i];
    }
    sides_reload_freqs();
    chan_apply();                                 /* DMR reconfig + RF retune (profile, 0x49, front end) */
    rf_cmd_post(1);
    app_event_post(0xFFFFFFFFu);
}

/* RX tracking-filter PWM for f, as stock rf_frontend_tune_from_tables computes it (same tables and
 * integer maths, clamped to the calibrated edges like the band-unlock patch). Without it the filter
 * stays parked at the VFO frequency and readings far from it are skewed. */
static uint32_t interp(volatile uint16_t *t, uint32_t i, uint32_t frac)
{
    return (t[i] + ((((uint32_t)(t[i + 1] - t[i]) & 0xFFFF) * frac) & 0xFFFF) / 10) & 0xFFFF;
}

static uint32_t track_pwm(uint32_t f)
{
    uint32_t g, i;
    if (f < 31000000u) {
        if (f <= 17400000u) {
            g = (f < 13600000u ? 13600000u : f) - 13600000u;
            i = g / 100000u;
            return i < 38 ? interp(rf_tune_cal_vhf, i, g / 10000u % 10) : rf_tune_cal_vhf[38];
        }
        g = (f < 22000000u ? 22000000u : f) - 22000000u;
        i = g / 100000u;
        return i < 5 ? interp(rf_tune_cal_220, i, g / 10000u % 10) : rf_tune_cal_220[5];
    }
    g = (f < 40000000u ? 40000000u : f) - 40000000u;
    i = g / 1000000u;
    return i < 12 ? interp(rf_tune_cal_uhf, i, g / 100000u % 10) : rf_tune_cal_uhf[12];
}

/* One measurement at f (10 Hz units). Returns dB, 0 if the step was disturbed. */
static uint32_t rssi3(void)                       /* median of 3 0x1B reads (drops a bus-glitch read) */
{
    uint32_t a = at1846_read_reg(0x1B) >> 8 & 0xFF, b = at1846_read_reg(0x1B) >> 8 & 0xFF,
             c = at1846_read_reg(0x1B) >> 8 & 0xFF;
    return a > b ? (b > c ? b : (a > c ? c : a)) : (a > c ? a : (b > c ? c : b));
}

/* 30th percentile of the recent raw readings, 0 while fewer than 10 are known */
static uint32_t raw_floor(void)
{
    uint32_t n = S->fl_n, k = n * 3 / 10, below = 0;
    if (n < 10)
        return 0;
    for (uint32_t v = 1; v < 256; v++) {          /* smallest v with more than k readings <= v */
        for (uint32_t i = 0; i < n; i++)
            below += S->fl_ring[i] == v;
        if (below > k)
            return v;
    }
    return 255;
}

static uint32_t measure(uint32_t f)
{
    uint32_t w = (f << 4) / 100, d = S->div;      /* reg 0x29/0x2A = f_kHz x 16 */
    frontend_tune_pwm_write(track_pwm(f));        /* settles within the dwell */
    bus_take();
    at1846_write_reg(0x29, w >> 16);
    at1846_write_reg(0x2A, w & 0xFFFF);
    at1846_write_reg(0x30, S->v30 & ~0x20u);      /* the synthesizer takes the word on RX start */
    at1846_write_reg(0x30, S->v30);
    uint32_t t0 = DWT_CYCCNT;
    bus_give();
    dwell(t0, EARLY_MS);
    bus_take();
    uint32_t rb = ((at1846_read_reg(0x29) & 0xFFFF) << 16) | (at1846_read_reg(0x2A) & 0xFFFF);
    uint32_t agc = at1846_read_reg(0x33) & 0xFFFF;
    uint32_t m = rssi3();
    bus_give();
    /* readback = VCO/6 in 1/4424.6 kHz units: rb*6000 ~ f * div * 44246; tolerance 50 kHz */
    uint64_t got = (uint64_t)rb * 6000u, want = (uint64_t)f * d * 44246u, tol = (uint64_t)5000u * d * 44246u;
    if (got + tol < want || got > want + tol)
        return 0;
    /* Only the scope writes AGC_33, so anything else here means the stock RF path re-entered while
     * open (task_p7 rf_cmd_apply_lo: a key, a popup, the squelch machinery) and reloaded a channel
     * profile. Its slow AGC + 25k gain make every RSSI read high: re-arm and drop this measurement.
     * The history stays (it was measured before the reload); only the raw floor starts over. */
    if (agc != AGC_33) {
        chip_setup();
        S->fl_n = 0;
        return 0;
    }
    uint32_t fl = raw_floor();
    if (!fl || (m > fl + EARLY_EMPTY && m < fl + EARLY_STRONG)) {   /* maybe a weaker carrier, still rising */
        dwell(t0, DWELL_MS);
        bus_take();
        m = rssi3();
        bus_give();
    }
    S->fl_ring[S->fl_i] = (uint8_t)m;
    S->fl_i = (uint8_t)((S->fl_i + 1) % FLOOR_N);
    if (S->fl_n < FLOOR_N) S->fl_n++;
    return m ? m : 1;
}

static void finish_row(void)
{
    uint8_t hist[128];                            /* <= 160 samples per bin: fits a byte */
    for (int i = 0; i < 128; i++) hist[i] = 0;
    uint32_t n = 0;
    for (int c = 0; c < COLS; c++)
        if (S->cur[c] && S->cur[c] < 128) { hist[S->cur[c]]++; n++; }
    if (n) {                                      /* 30th percentile = noise floor estimate */
        uint32_t k = 0, want = n * 3 / 10, fl = 0;
        while (fl < 127 && k + hist[fl] <= want) k += hist[fl++];
        S->floor = S->rows_done ? (S->floor * 3 + (int32_t)fl * 4) / 4 : (int32_t)fl * 4;
    }
    uint32_t h = (S->head + 1) % WF_ROWS;
    uint8_t *row = &S->hist[h * (COLS / 2)];
    for (uint32_t k = 0; k < COLS; k += 2) {
        uint32_t a = S->cur[k], b = S->cur[k + 1];
        row[k >> 1] = (uint8_t)((a ? level_of(a) : 0) | (b ? level_of(b) : 0) << 4);
    }
    S->head = (uint8_t)h;
    if (S->nrows < WF_ROWS) S->nrows++;
    S->rows_done++;
    S->dirty |= D_ROW;
    app_event_post(POST_BIT);
}

/* One column of the current sweep. Coarse levels sample a different 25 kHz slot of each column
 * every sweep and hold peaks, so steady stations fill in and stay; the finest level is direct. */
void scope_scan_step(void)
{
    uint32_t g = S->gen;
    if (g != S->row_gen) {
        S->row_gen = g;
        S->col = 0;
        if (S->quick) {                           /* opened / zoomed: new view, fresh history */
            S->fl_n = 0;                          /* and a fresh floor for the adaptive dwell */
            S->nrows = 0;
            S->head = 0;
            S->rows_done = 0;                     /* cur[] stays: zoom() pre-filled it from the old view */
        }                                         /* speed only: nothing to do, rows are full width */
    }
    if (!S->acquired) acquire();
    uint32_t q = S->quick, st = q ? QUICK : 1u << S->speed, c = S->col, colw = S->span / COLS, k = colw * st / SLOT;
    uint32_t f;
    if (S->span <= FINAL_SPAN || k <= 1) f = S->start + (S->span * (2 * c + st)) / (2 * COLS);
    else f = S->start + c * colw + ((S->rows_done * 7 + c / st) % k) * SLOT + SLOT / 2;
    uint32_t db = measure(f);
    if (S->gen != g) return;                      /* zoomed / speed changed meanwhile: drop */
    uint32_t v = db;
    if (S->span > FINAL_SPAN) {                   /* coarse: peak hold with decay */
        uint32_t p = S->cur[c] > DECAY ? S->cur[c] - DECAY : 0;
        v = db > p ? db : p;
    } else if (!db) {
        v = S->cur[c];                            /* disturbed step: keep the last value */
    }
    uint32_t e = c + st < COLS ? c + st : COLS;
    for (uint32_t i = c; i < e; i++)
        S->cur[i] = (uint8_t)v;
    if (S->sp_lo > c) S->sp_lo = (uint8_t)c;      /* live spectrum: p12 draws just these columns */
    if (S->sp_hi < e - 1 || S->sp_lo > S->sp_hi) S->sp_hi = (uint8_t)(e - 1);
    S->dirty |= S->cursor >= c && S->cursor < e ? D_CUR : D_COLS;
    S->col = (uint8_t)e;
    if (S->col >= COLS) {
        S->col = 0;
        if (q) S->quick = 0;                      /* outline done: no waterfall row from the coarse pass */
        else finish_row();
    }
    if (q || ++S->npost >= POST_EVERY) {
        S->npost = 0;
        app_event_post(POST_BIT);
    }
}


/* One iteration of the scan task (exported for the emulation test). */
void scope_service(void)
{
    if (S->magic != MAGIC) { OSTimeDly(20); return; }
    if (S->state == ST_RUN) {
        if (rf_tx_active) { S->to_standby = 1; S->state = ST_STOP; return; }
        scope_scan_step();
    } else if (S->state == ST_STOP) {
        restore();
        S->state = ST_IDLE;
    } else if (S->state == ST_HALT) {
        S->state = ST_HALTED;                     /* between measurements: p10 may take over */
    } else {
        OSTimeDly(10);
    }
}

static void scope_task(void *arg)
{
    (void)arg;
    for (;;)
        scope_service();
}

/* ---------------- entry / exit / keys (task_p10) ---------------- */
void scope_open(void)
{
    if (screen_id != 0 || rf_tx_active)
        return;
    if (S->magic != MAGIC || OSTCBPrioTbl[SCAN_PRIO] == 0) {   /* cold start or after a reset */
        uint8_t *p = (uint8_t *)S;
        for (uint32_t i = 0; i < __builtin_offsetof(struct state, speed); i++) p[i] = 0;
        S->speed = 1;
        S->magic = MAGIC;
    }
    if (S->state != ST_IDLE)
        return;
    uint32_t f = radio_settings[0x2C] & 1 ? rx_freq_b : rx_freq_a;
    if (f < 20000000u)      { S->lo = 13100000u; S->hi = 17800000u; S->div = 6; }
    else if (f < 30000000u) { S->lo = 20000000u; S->hi = 28600000u; S->div = 4; }
    else                    { S->lo = 39300000u; S->hi = 57200000u; S->div = 2; }
    S->start = S->lo;
    S->span = S->hi - S->lo;
    S->level = 0;
    S->fl_n = 0;
    S->cursor = (uint8_t)col_of(f);
    S->tune = 0;
    S->to_standby = 0;
    S->acquired = 0;
    S->floor = 30 * 4;
    if (S->speed >= SPEEDS) S->speed = 1;          /* default 80 measurements per row; kept between opens */
    for (int c = 0; c < COLS; c++) S->cur[c] = 0;  /* last session's band is no guide */
    S->sp_lo = 0xFF; S->sp_hi = 0;
    S->npost = 0;
    S->quick = 1;
    S->gen++;
    S->dirty = D_FULL;
    if (OSTCBPrioTbl[SCAN_PRIO] == 0) {
        for (int i = 0; i < STACK_W; i++) STK[i] = 0xA5A5A5A5u;    /* high-water mark: hwtest.py */
        OSTaskCreate(scope_task, 0, &STK[STACK_W - 1], SCAN_PRIO);
    }
    screen_id = SCOPE_ID;
    S->state = ST_RUN;
    app_event_post(0x80000000u | POST_BIT);
}

/* Exit from p10 (P1 / Exit / tune / PTT): halt the scan task between measurements, then restore
 * here, in the key task, where the stock V/M toggle and screen changes belong. */
static void exit_now(uint32_t tune)
{
    if (S->state == ST_RUN) {
        S->state = ST_HALT;
        for (int i = 0; i < 40 && S->state != ST_HALTED; i++)
            OSTimeDly(1);                         /* <= one measurement (~10 ms) */
    }
    S->tune = tune;
    S->to_standby = 1;
    restore();
    S->state = ST_IDLE;
}

static void zoom(int in)
{
    uint32_t centre = colfreq(S->cursor), span = S->span;
    if (in) {
        if (span <= FINAL_SPAN) {                 /* finest level: tune here and leave */
            exit_now((centre + STEP_TUNE / 2) / STEP_TUNE * STEP_TUNE);
            return;
        }
        S->level++;
    } else {
        if (S->level == 0) { exit_now(0); return; }
        S->level--;
    }
    span = (S->hi - S->lo) >> (3 * S->level);     /* band / 8^level: exact both ways */
    uint32_t o_start = S->start, o_span = S->span;
    S->span = span;
    S->start = clamp_start(centre, span);
    S->cursor = (uint8_t)col_of(centre);
    uint8_t carry[COLS];                          /* the new view drawn at once from the old sweep: blocky */
    for (uint32_t c = 0; c < COLS; c++) {         /* zooming in, partial zooming out, then the scan sharpens it */
        uint32_t f = colfreq(c);
        carry[c] = f >= o_start && f < o_start + o_span ? S->cur[(f - o_start) * COLS / o_span] : 0;
    }
    for (uint32_t c = 0; c < COLS; c++) S->cur[c] = carry[c];
    S->quick = 1;
    S->gen++;
    S->dirty = D_FULL;
}

static void install(void)
{
    if (key_fn_table[FN_ID] != scope_open)
        key_fn_table[FN_ID] = scope_open;
}

/* Knob acceleration: detents in the same direction less than 120/60/30 ms apart move the cursor 2/4/8
 * columns (one fast spin crosses the 160 columns in ~25 detents); a slow turn or a reversal is 1 column.
 * Timed on the DWT cycle counter (running once the scan task has started; 0 = not running: 1 column). */
static uint32_t knob_step(uint32_t dir)
{
    uint32_t now = DWT_CYCCNT, ms = (now - S->knob_t) / CYC_PER_MS, step = 1;
    if (now != S->knob_t && dir == S->knob_dir)
        step = ms < 30 ? 8 : ms < 60 ? 4 : ms < 120 ? 2 : 1;
    S->knob_t = now;
    S->knob_dir = (uint8_t)dir;
    return step;
}

void scope_key(void)
{
    install();
    if (S->magic == MAGIC && S->state == ST_STOP && screen_id == SCOPE_ID) {
        restore();                                /* exit pending and the scan task hasn't taken it: */
        S->state = ST_IDLE;                       /* the user pressed again, so do it here (p10) */
        return;
    }
    if (!running() || screen_id != SCOPE_ID) {
        ui_key_handler();
        return;
    }
    ui_activity_wake();                           /* stock does this first: backlight, power save */
    switch (key_code) {
    case 0x11: { uint32_t c = S->cursor + knob_step(1); S->cursor = (uint8_t)(c < COLS ? c : COLS - 1);
                 S->dirty |= D_CUR; break; }
    case 0x12: { uint32_t st = knob_step(2); S->cursor = (uint8_t)(S->cursor > st ? S->cursor - st : 0);
                 S->dirty |= D_CUR; break; }
    case 0x0F:                                    /* Up: faster waterfall (fewer, wider columns) */
    case 0x10:                                    /* Down: slower, full resolution */
        if (key_code == 0x0F ? S->speed + 1 < SPEEDS : S->speed > 0) {
            S->speed = (uint8_t)(key_code == 0x0F ? S->speed + 1 : S->speed - 1);
            S->gen++;
            S->dirty = D_FULL;
        }
        break;
    case 0x14: zoom(1); if (S->state != ST_RUN) return; break;   /* P2 */
    case 0x13: zoom(0); if (S->state != ST_RUN) return; break;   /* P1 */
    case 0x0E: exit_now(0); return;               /* Exit */
    default: break;
    }
    app_event_post(POST_BIT);
}

void scope_ptt(void)
{
    if (S->magic == MAGIC && S->state != ST_IDLE)
        exit_now(0);                              /* scan halted, radio restored, then stock TX */
    ptt_press();
}

/* ---------------- display (task_p12) ---------------- */
void scope_render(void)
{
    install();
    if (!running()) {
        ui_render();
        return;
    }
    if (screen_id != SCOPE_ID) {                  /* stock took the screen (call alert, popup) */
        S->to_standby = 0;
        S->state = ST_STOP;
        ui_render();
        return;
    }
    uint8_t e, d = S->dirty;
    S->dirty = 0;
    if (disp_dirty_bits & 0x80000000u) d |= D_FULL;
    uint32_t lo = S->sp_lo, hi = S->sp_hi;        /* p12 preempts the scan task, never the reverse */
    S->sp_lo = 0xFF; S->sp_hi = 0;
    OSSemPend(lcd_bus_sem, 0, &e);
    if (d & D_FULL) {
        fill(0, 0, COLS - 1, 127, 0);
        fill(0, SEP_Y, COLS - 1, SEP_Y, 0x8410);  /* line between spectrum and waterfall */
        draw_header();
        draw_spectrum();
        draw_waterfall();
        draw_footer();
    } else {
        if (d & (D_ROW | D_CUR)) draw_spectrum();
        else if ((d & D_COLS) && lo <= hi && hi < COLS) draw_cols(lo, hi);
        if (d & D_ROW) draw_waterfall();
        if (d & D_CUR) { draw_footer(); if (S->span <= FINAL_SPAN) draw_header(); }
    }
    OSSemPost(lcd_bus_sem);
    disp_dirty_bits = 0;
}
