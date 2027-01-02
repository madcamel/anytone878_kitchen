/* scope: signal finder. Sweeps a frequency range in 12.5 kHz steps, keeps a list of the signals it
 * hears, and shows spectrum, peaks and a waterfall that knows its frequencies.
 *
 * Open:  key function 55 "Predicting" (a no-op in V4.00) on any PF/P key; scope_open goes into
 *        key_fn_table[55]. Opens from the standby screen, on the narrowest range holding the frequency.
 * Keys:  knob = cursor; Menu = next signal (held: forget all); # = listen; * = signal list; 0 = ignore the
 *        signal; Up/Down = range; P2/P1 = zoom; Exit. While listening: Menu/Up/Down = other signal, knob =
 *        +-2.5 kHz, P2 = put it in the VFO and leave, # or Exit = back to scanning. FM or DMR: the baseband tells.
 * Structure: hooks in p10 (keys, PTT) and p12 (render); the sweep runs in its own task (SCAN_PRIO) under
 *        at1846_bus_sem; drawing only in p12 under lcd_bus_sem. Exit restores through the stock path.
 * Integer only. Why the numbers are what they are: OVERVIEW.md next to this file. */
#include "fw.h"

#define SCOPE_ID   0x22          /* ui_render paints nothing for it, and no code tests for it. NOT above
                                    0x22: radio_quiesce_for_pc treats any screen_id > 0x22 as PC programming
                                    mode and freezes the OS (pc_mode_active). >= 0x21 pauses battery_monitor_step
                                    (volume knob, battery): mod.py patches that to 0x21 only. */
_Static_assert(SCOPE_ID <= 0x22 && SCOPE_ID != 0x13 && SCOPE_ID != 0x21, "screen id collides with stock modes");
#define FN_ID      55            /* key function "Predicting" */
#define SCAN_PRIO  15
#define STEP       1250u         /* 12.5 kHz, 10 Hz units: the wide filter hears +-8 kHz */
#define FINE       250u          /* knob while listening: 2.5 kHz, on which every VHF and 12.5 kHz UHF channel lies */
#define CATCH_MS   250u          /* spinning while listening: the first signal holds the knob this long */
#define FAST_US    2000u         /* RSSI settle after a retune; 1.5 ms misses weak carriers at +5..+7 kHz */
#define SLOW_US    3000u         /* recheck and centring reads */
#define R30        0x7026u       /* 0x30: both 25 kHz filter bits, RX on. Bit 12 alone is 3 kHz off centre */
#define AGC_33     0x44DDu       /* AGC that doesn't hunt; see disturbed() */
#define SQ_SHUT    0x3FFFu       /* 0x49: squelch thresholds at the maximum */
#define AVG_5A     0x0400u       /* 0x5A[11:9] = 2 (stock 6): RSSI averaging */
#define CYC_PER_US 120u          /* DWT cycle counter */
#define COLS       160u
#define WF_ROWS    24u           /* drawn 2 px tall */
#define NHITS      40u
#define MIN_STEPS  80u           /* closest zoom: 1 MHz */
#define PRIME      16u           /* readings that seed the noise floor of a new view */
#define FL_UP      1             /* median tracker: 1/8 dB per reading */
#define FL_AT      32u           /* fl0 is taken here: at step 0, a carrier on the first frequency raised it every pass */
#define HOT        8             /* dB over the floor: worth a recheck */
#define KEEP       7             /* ... still there on the recheck */
#define GONE       5             /* a listed signal below this has stopped */
#define WIDE       12            /* steps (150 kHz) in a row off the floor: no signal, but another floor */
#define NEW_S      2u            /* last heard this many clock seconds ago (1-2 s): another transmission, not a fade */
#define ROW_MS     600u          /* shortest waterfall row: several passes share one on narrow views */
#define HOLD_S     30u           /* peak trace; at least two passes */
#define IDLE_S     600u          /* left alone this long it closes: no power save while it is open */
#define REVISIT    16u           /* every so many steps, look at a recently heard signal */
#define LIVE       16u           /* steps between live screen updates */
#define YIELD      128u          /* steps between one-tick sleeps (the sweep spins, only idle runs below) */
#define STACK_W    192           /* scan task, 768 B of the boot RAM: the STOP path runs stock chan_apply on it */
#define POST_BIT   0x40000000u   /* app_event_post bit for "scope changed" */
#define MAGIC      0x37706353u   /* "Scp7": bump on any struct change (mod RAM survives resets) */

#define SP_Y       14u
#define SP_H       32u
#define SC_Y       46u           /* frequency scale strip, 8 px */
#define WF_Y       54u
#define TX1_Y      103u
#define TX2_Y      115u

enum { ST_IDLE, ST_RUN, ST_STOP, ST_HALT, ST_HALTED, ST_LISTEN };   /* STOP: task restores; HALT: p10 takes over */
enum { D_FULL = 1, D_LIVE = 2, D_ROW = 4, D_CUR = 8, D_TEXT = 16 };

struct hit {                     /* 8 bytes */
    uint32_t f : 18;             /* 2.5 kHz units */
    uint32_t cnt : 7, peak : 6, lock : 1;     /* times heard, dB over the floor, ignored */
    uint16_t last;               /* second last heard */
    uint8_t  on : 1, now : 7;    /* on the air at the last look; dB over the floor then */
    uint8_t  fl;                 /* noise floor there (raw RSSI) */
};
struct row { uint16_t vs, vn; uint8_t px[COLS / 2]; };   /* the view it was measured in; vn[15:14] = band */

struct state {
    uint32_t magic;
    volatile uint8_t state, dirty, to_standby, acquired;
    volatile uint8_t range, level, list, rearm;
    uint8_t  div, band, saved_dw, saved_ps;
    volatile uint32_t gen;       /* bumped by every view change: the sweep restarts */
    uint32_t blo;                /* the band's step 0, 10 Hz units */
    volatile uint16_t vs, vn;    /* view: first step and width in steps, from blo */
    volatile uint32_t cursor;    /* 10 Hz units */
    uint32_t tune;               /* != 0: put this into VFO A on exit */
    uint32_t row_gen, t_pass, t_row, knob_t, t0, tuned;
    uint16_t pos, v5a, passes, sec;
    int16_t  fl, fl0;            /* noise floor x8: running, and at the start of the view */
    int8_t   p1, p2;             /* the previous two readings over the floor */
    uint8_t  prime, fails, lastc, knob_dir, head, nrows, pass_s, rr, full;   /* full: signals the list had no room for: bit 0 in this pass, 1 in the last */
    volatile uint8_t sp_lo, sp_hi, lvl, vol;   /* vol: the volume is shown in the bottom line */
    uint8_t  base;               /* inside something wide: the floor around it (raw RSSI), else 0. The picture is drawn over it */
    uint8_t  cur[COLS] __attribute__((aligned(4)));   /* dB over the floor + 1, 0 = not measured. While listening: the record */
    struct hit hits[NHITS];      /* f = 0: free. Survives closing the scope */
    struct row wf[WF_ROWS];
    uint16_t shown[10];          /* what each text line shows (hash): 2 bottom lines, 8 list rows. 0 = redraw */
    uint16_t t_key;              /* second of the last key, knob or volume turn */
    int8_t   run;                /* steps in a row HOT or more above (> 0) or below (< 0) the floor */
    uint8_t  av;                 /* raw RSSI averaged over the last few steps, 0 = none yet */
};
struct boot {                    /* boot RAM: zeroed at every boot, kept while the radio is on */
    uint8_t  hold[COLS], hold_t[COLS];        /* peak trace: dB over the floor, second. Starts afresh with every opening */
    uint32_t stk[STACK_W];       /* last: an overflow would run into the peak trace, not into stock data */
};
/* While listening: what is heard there. Behind the 128-byte channel record in cur[], which is free then */
enum { H_NONE, H_FM, H_DMR };
struct heard {
    uint32_t dst, src;           /* called ID, 0 = no call yet; caller, BCD, first digits in the low byte */
    uint8_t  mode, cc, slot, grp, n;   /* cc: 0xFF = unknown; n: looks since the tuning */
};
#define S ((struct state *)MOD_RAM)
#define HEARD ((struct heard *)&S->cur[128])
_Static_assert(128 + sizeof(struct heard) <= COLS, "no room behind the record");
#define B ((struct boot *)MOD_BOOT_RAM)
_Static_assert(sizeof(struct boot) <= MOD_BOOT_RAM_SIZE, "struct boot doesn't fit the boot-RAM slice");
_Static_assert(sizeof(struct state) <= MOD_RAM_SIZE, "struct state doesn't fit the RAM slice");
_Static_assert(sizeof(struct hit) == 8 && sizeof(struct row) == 84, "packing");
/* layout pinned for mod.py and the host tools, which read the state by offset */
_Static_assert(__builtin_offsetof(struct state, gen) == 16 && __builtin_offsetof(struct state, vs) == 24 &&
               __builtin_offsetof(struct state, cursor) == 28 && __builtin_offsetof(struct state, pos) == 60 &&
               __builtin_offsetof(struct state, cur) == 88 && __builtin_offsetof(struct state, hits) == 248 &&
               __builtin_offsetof(struct state, wf) == 568 && __builtin_offsetof(struct boot, stk) == 320, "struct layout changed: update mod.py");

static const struct { char name[8]; uint32_t lo; uint16_t n; } RANGES[] = {
    { "VHF",     13100000u, 3760 }, { "2M",   14400000u, 320 }, { "PS-V", 15000000u, 960 },
    { "WX",      16200000u, 80 },   { "220",  20000000u, 6880 }, { "1.25M", 22200000u, 240 },
    { "UHF",     39300000u, 14320 }, { "70CM", 42000000u, 2400 }, { "PS-U", 45000000u, 1600 },
};
#define NRANGES (sizeof RANGES / sizeof RANGES[0])

static const uint16_t PAL[16] = {
    0x0000, 0x0010, 0x001F, 0x021F, 0x041F, 0x05FF, 0x07FF, 0x07EF,
    0x07E0, 0x5FE0, 0xAFE0, 0xFFE0, 0xFE60, 0xFD20, 0xFA80, 0xF800,
};
#define CURSOR 0xF81Fu           /* magenta: the one strong colour PAL doesn't use */
#define GLASS  4                 /* the cursor's smoked glass: columns either side of the line */
#define UNSEEN 0x18C3u           /* waterfall outside what the row measured */

/* chained hooks: the next mod's handler, or the stock function (modbuild.py "Hook chaining") */
extern void scope_next_key(void);
extern void scope_next_ptt(void);
extern void scope_next_render(void);

#define DEMCR      (*(volatile uint32_t *)0xE000EDFC)
#define DWT_CTRL   (*(volatile uint32_t *)0xE0001000)
#define DWT_CYCCNT (*(volatile uint32_t *)0xE0001004)

/* ---------------- helpers ---------------- */
/* Our state means something. Mod RAM survives a restart, so without the task (the OS starts with none) it is a leftover:
 * a radio restarted while listening must not go on refusing to transmit or saving the settings of then. */
static int live(void) { return S->magic == MAGIC && OSTCBPrioTbl[SCAN_PRIO] != 0; }
static int is_open(void) { return live() && (S->state == ST_RUN || S->state == ST_LISTEN); }
static uint32_t secs(void) { return (OSTime / 200u) & 0xFFFF; }
static uint32_t hit_f(const struct hit *h) { return h->f * 250u; }
static uint32_t view_lo(void) { return S->blo + S->vs * STEP; }

static uint32_t col_of(uint32_t f)          /* COLS if outside the view */
{
    uint32_t lo = view_lo();
    if (f < lo || f >= lo + S->vn * STEP) return COLS;
    return (f - lo) / 10u * COLS / (S->vn * (STEP / 10u));
}

static uint32_t level_of(int32_t o)         /* dB over the floor -> palette; noise stays black */
{
    int32_t v = o < 7 ? 0 : (o - 5) / 2;
    return v > 15 ? 15 : (uint32_t)v;
}

/* What the count, the list and Menu go by: zoomed in, the other signals are kept but out of sight. */
static int in_view(const struct hit *h) { return h->f && col_of(hit_f(h)) < COLS; }

static struct hit *hit_near(uint32_t f, uint32_t tol)
{
    struct hit *best = 0;
    for (struct hit *h = S->hits; h < S->hits + NHITS; h++) {
        uint32_t g = hit_f(h), d = g > f ? g - f : f - g;
        if (h->f && d <= tol) { best = h; tol = d; }
    }
    return best;
}

/* ---------------- LCD (only from p12 inside scope_render, lcd_bus_sem held) ---------------- */
/* p12 has 512 bytes of stack, and stock's text drawing takes much of it: every page part keeps its own frame */
#define OWN_FRAME __attribute__((noinline))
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

static char *put_s(char *p, const char *s) { while (*s) *p++ = *s++; return p; }

static char *put_u(char *p, uint32_t v)
{
    char t[10];
    int n = 0;
    do { t[n++] = (char)('0' + v % 10); v /= 10; } while (v);
    while (n) *p++ = t[--n];
    return p;
}

static char *put_mhz(char *p, uint32_t f, uint32_t dec)   /* f in 10 Hz units */
{
    uint32_t frac = f % 100000, d = 10000;
    p = put_u(p, f / 100000);
    *p++ = '.';
    while (dec--) { *p++ = (char)('0' + frac / d); frac %= d; d /= 10; }
    return p;
}

static char *put_age(char *p, const struct hit *h)      /* 99s, 99m, 18h: two digits, for the width */
{
    uint32_t s = (S->sec - h->last) & 0xFFFF;
    p = put_u(p, s < 100 ? s : s < 6000 ? s / 60 : s / 3600);
    *p++ = s < 100 ? 's' : s < 6000 ? 'm' : 'h';
    return p;
}

static void text(uint32_t slot, uint32_t y, const char *s, uint32_t color)   /* one 12 px line, 21 characters or so */
{
    if (slot < 10) {                              /* the same as last time: leave it alone */
        uint32_t k = color + 1;
        for (const char *q = s; *q; q++) k = k * 31 + (uint8_t)*q;
        k = (k ^ k >> 16) & 0xFFFF;
        if (!k) k = 1;
        if (S->shown[slot] == k) return;
        S->shown[slot] = (uint16_t)k;
    }
    uint16_t fg = ui_fg_color, bg = ui_bg_color;
    /* glyphs paint their background: clear only beside them, blanking the line first flickers */
    uint32_t w = *s ? lcd_text_width(s, 12, 0xFF, 0) & 0xFFFF : 0, x = w < COLS ? (COLS - w) / 2 : 0;
    if (!w || w > COLS) fill(0, y, COLS - 1, y + 11, 0);
    else {
        if (x) fill(0, y, x - 1, y + 11, 0);
        if (x + w < COLS) fill(x + w, y, COLS - 1, y + 11, 0);
    }
    ui_fg_color = (uint16_t)color;
    ui_bg_color = 0;
    if (w <= COLS)                                /* stock draws a wider one 12 px lower, past the edge in the last row */
        lcd_text_centered(0, COLS - 1, (int)y, 12, s, 0);
    ui_fg_color = fg;
    ui_bg_color = bg;
}

static OWN_FRAME void draw_header(void)
{
    char b[32], *p = put_s(b, RANGES[S->range].name);
    uint32_t lo = view_lo();
    *p++ = ' '; *p++ = ' ';
    p = put_mhz(p, lo, 2); *p++ = '-';
    p = put_mhz(p, lo + S->vn * STEP, 2);
    *p = 0;
    text(~0u, 0, b, 0xFFFF);
}

static char *put_call(char *p)                    /* "TS2 TG2631 3112345": slot, called ID, caller */
{
    const struct heard *d = HEARD;
    uint32_t on = 0;
    if (d->dst < 1000000u) { p = put_s(p, "TS"); *p++ = (char)('0' + d->slot); *p++ = ' '; }      /* for the width */
    p = put_s(p, d->grp ? "TG" : "ID"); p = put_u(p, d->dst);
    *p++ = ' ';
    for (uint32_t i = 0; i < 8; i++) {
        uint32_t x = d->src >> ((i ^ 1) * 4) & 15;
        if ((on |= x)) *p++ = (char)('0' + x);
    }
    return p;
}

static OWN_FRAME void draw_lines(void)                /* cursor / listening line, then the signal under it */
{
    char b[32], *p = b;
    int listening = S->state == ST_LISTEN;
    struct hit *h = hit_near(S->cursor, STEP / 2);
    uint32_t c = col_of(S->cursor), v = listening ? S->lvl : c < COLS ? S->cur[c] : 0;
    if (!listening && h && h->on) v = h->now + 1u;
    if (!listening && v <= 6 && !(h && h->on)) v = 0;              /* noise: a number that only jitters */
    p = put_mhz(p, S->cursor, 4);
    uint32_t mode = listening ? HEARD->mode : H_NONE, cc = mode == H_DMR && HEARD->cc < 16;   /* cc: no room for both */
    p = put_s(p, listening && !mode ? "  RSSI " : cc ? " " : "  ");
    if (cc) ;
    else if (v) {
        if (!listening) { v--; *p++ = '+'; }
        p = put_u(p, v);
        if (!listening) p = put_s(p, "dB");
    } else p = put_s(p, "--");
    if (mode) p = put_s(p, mode == H_FM ? "  FM" : "  DMR");
    if (cc) { p = put_s(p, " CC"); p = put_u(p, HEARD->cc); }
    *p = 0;
    text(0, TX1_Y, b, listening ? 0x07E0 : 0xFFFF);
    p = b;
    if (S->vol) {                                 /* finevol's level is finer than stock's 0-15 */
        p = put_s(p, "volume "); p = put_u(p, vol_level_cur == 0xFF ? vol_level : vol_level_cur);
    } else if (mode == H_DMR && HEARD->dst) p = put_call(p);
    else if (listening) p = put_s(p, "#:scan  P2:VFO");
    else if (h) {
        p = put_s(p, h->lock ? "ignored x" : "heard x"); p = put_u(p, h->cnt);
        *p++ = ' '; *p++ = ' '; if (h->on) p = put_s(p, h->lock ? "now" : "on air");
        else { p = put_age(p, h); if (!h->lock) p = put_s(p, " ago"); }
    } else {
        uint32_t n = 0;
        for (uint32_t i = 0; i < NHITS; i++) n += in_view(&S->hits[i]) && !S->hits[i].lock;
        p = put_u(p, n);
        p = put_s(p, S->full ? "+ heard, zoom in" : " heard");
        if (n && !S->full) p = put_s(p, "  Menu:next");
    }
    *p = 0;
    text(1, TX2_Y, b, h && h->on ? 0x07E0 : 0xC618);
}

/* a quarter of the way to white: 565 colour seen through the glass */
static uint32_t tint(uint32_t c) { return c - (c >> 2 & 0x39E7u) + 0x39E7u; }

static OWN_FRAME void draw_cols(uint32_t c0, uint32_t c1)
{
    uint8_t mark[COLS / 4];                 /* 2 bits per column: 1 = signal listed here, 3 = on the air */
    uint32_t cc = col_of(S->cursor), hs = S->pass_s * 2u, live = S->state == ST_RUN;
    if (hs < HOLD_S) hs = HOLD_S;
    for (uint32_t i = 0; i < sizeof mark; i++) mark[i] = 0;
    for (struct hit *h = S->hits; h < S->hits + NHITS; h++) {
        uint32_t c = h->f && !h->lock ? col_of(hit_f(h)) : COLS;
        if (c < COLS) mark[c / 4] |= (h->on ? 3u : 1u) << (c % 4 * 2);
    }
    px_begin(c0, SP_Y, c1, SP_Y + SP_H - 1);
    for (uint32_t c = c0; c <= c1; c++) {
        int32_t o = live && S->cur[c] ? S->cur[c] - 1 : 0, k = B->hold[c];
        uint32_t m = mark[c / 4] >> (c % 4 * 2) & 3, lv = level_of(o);
        if (((S->sec - B->hold_t[c]) & 0xFF) > hs) k = 0;
        int32_t bar = o > 5 ? o - 4 : 0, pk = k >= HOT ? k - 4 : 0;
        if (bar > (int32_t)SP_H - 4) bar = SP_H - 4;
        if (pk > (int32_t)SP_H - 4) pk = SP_H - 4;
        int32_t off = cc < COLS ? (int32_t)c - (int32_t)cc : COLS;
        if (off < 0) off = -off;
        for (int32_t y = SP_H - 1; y >= 0; y--) {   /* y = height above the base line */
            uint32_t col = 0;
            if (y >= (int32_t)SP_H - 3) col = m == 3 ? 0x07E0 : m ? 0xFD20 : 0;
            else if (c == cc) ;                   /* the cursor: over bars and peaks, under the mark */
            else if (y < bar) col = PAL[lv ? lv : 1];
            else if (y < pk) col = y == pk - 1 ? 0xFFE0 : 0x3186;
            if (c == cc && !col) col = CURSOR;
            else if (off && off <= GLASS && !(m && y >= (int32_t)SP_H - 3)) {
                col = tint(col);
                if (off == GLASS) col = tint(col);        /* the edges a little brighter */
            }
            px(col);
        }
    }
    px_end();
}

/* 3x5 digits, 5 bits per column, top = bit 0 */
static const uint16_t DIG[10] = { 0x7E3F, 0x43F2, 0x5EBD, 0x7EB5, 0x7C87, 0x76B7, 0x76BF, 0x1F21, 0x7EBF, 0x7EB7 };

static OWN_FRAME void draw_scale(void)                /* ticks and MHz labels */
{
    static const uint32_t T[] = { 20000, 50000, 100000, 200000, 500000, 1000000, 2000000, 5000000 };
    uint8_t m[COLS];
    uint32_t lo = view_lo(), hi = lo + S->vn * STEP, k = 0;
    for (uint32_t c = 0; c < COLS; c++) m[c] = 0;
    while (k < 7 && T[k] / 10u * COLS / ((hi - lo) / 10u) < 28) k++;
    for (uint32_t f = (lo + T[k] - 1) / T[k] * T[k]; f < hi; f += T[k]) {
        uint32_t c = col_of(f), x = c;
        char b[8], *e = T[k] % 100000 ? put_mhz(b, f, 1) : put_u(b, f / 100000);
        m[c] |= 3;
        x = x < 8 ? 0 : x - 8;
        for (char *p = b; p < e; p++) {
            if (*p == '.') { if (x < COLS) m[x] |= 0x80; x += 2; continue; }
            for (uint32_t j = 0; j < 3; j++, x++)
                if (x < COLS) m[x] |= (uint8_t)((DIG[*p - '0'] >> (5 * j) & 31) << 3);
            x++;
        }
    }
    px_begin(0, SC_Y, COLS - 1, SC_Y + 7);
    for (uint32_t c = 0; c < COLS; c++)
        for (uint32_t y = 0; y < 8; y++)
            px(m[c] >> y & 1 ? 0xC618 : 0);
    px_end();
}

/* colour level of screen column c in row r, drawn in the current view whatever view it was measured in:
 * the strongest of the row's columns that fall into it. -1 = the row didn't measure there. */
static int32_t row_level(const struct row *r, uint32_t c)
{
    uint32_t rn = r->vn & 0x3FFF, vn = S->vn;
    if (r->vn >> 14 != S->band) return -1;
    if (r->vs == S->vs && rn == vn) return r->px[c >> 1] >> ((c & 1) * 4) & 15;
    int32_t a = (int32_t)(S->vs * COLS + c * vn) - (int32_t)(r->vs * COLS);    /* 1/160 steps from the row's start */
    int32_t b = a + (int32_t)vn - 1;
    int32_t c0 = a < 0 ? 0 : a / (int32_t)rn, c1 = b < 0 ? -1 : b / (int32_t)rn, v = -1;
    if (c1 >= (int32_t)COLS) c1 = COLS - 1;
    for (; c0 <= c1; c0++) {
        int32_t x = r->px[c0 >> 1] >> ((c0 & 1) * 4) & 15;
        if (x > v) v = x;
    }
    return v;
}

static OWN_FRAME void draw_waterfall(uint32_t c0, uint32_t c1, uint32_t rows)
{
    px_begin(c0, WF_Y, c1, WF_Y + rows * 2 - 1);
    for (uint32_t c = c0; c <= c1; c++)
        for (uint32_t i = 0; i < rows; i++) {
            int32_t v = i < S->nrows ? row_level(&S->wf[(S->head + WF_ROWS - i) % WF_ROWS], c) : 0;
            uint32_t col = v < 0 ? UNSEEN : PAL[v];
            px(col); px(col);
        }
    px_end();
}

/* The list, in the order shown: by frequency, so that no row moves when a signal comes or goes. Returns the count. */
static uint32_t sorted(uint8_t *ix)
{
    uint32_t n = 0;
    for (uint32_t i = 0; i < NHITS; i++) {
        if (!in_view(&S->hits[i])) continue;
        uint32_t j = n++;
        for (; j && S->hits[ix[j - 1]].f > S->hits[i].f; j--) ix[j] = ix[j - 1];
        ix[j] = (uint8_t)i;
    }
    return n;
}

static OWN_FRAME void draw_list(void)
{
    uint8_t ix[NHITS];
    uint32_t n = sorted(ix), sel = 0, top;
    struct hit *cur = hit_near(S->cursor, STEP / 2);
    while (sel + 1 < n && hit_f(&S->hits[ix[sel]]) < S->cursor && &S->hits[ix[sel]] != cur) sel++;   /* or the next one up */
    top = sel > 7 ? sel - 7 : 0;
    for (uint32_t r = 0; r < 8; r++) {
        char b[32], *p = b;
        const struct hit *h = top + r < n ? &S->hits[ix[top + r]] : 0;
        if (h) {
            p = put_mhz(p, hit_f(h), 4);
            if (h->lock) p = put_s(p, "  ignored");      /* with the level it would be too wide */
            else {
                p = put_s(p, " +"); p = put_u(p, h->on ? h->now : h->peak);
                *p++ = ' '; p = h->on ? put_s(p, "now") : put_age(p, h);
            }
        } else if (!n && r == 3) p = put_s(p, "nothing heard yet");
        *p = 0;
        text(2 + r, 16 + r * 13, b, h == cur && h ? 0xFFE0 : h && h->lock ? 0x7BEF : h && h->on ? 0x07E0 : 0xFFFF);
    }
}

/* ---------------- RF (scan task; bus semaphore held around chip access) ---------------- */
static void bus_take(void) { uint8_t e; OSSemPend(at1846_bus_sem, 0, &e); }
static void bus_give(void) { OSSemPost(at1846_bus_sem); }

/* Chip configuration for scanning. Re-run when the stock RF path re-enters (see measure). */
static void chip_setup(void)
{
    bus_take();
    if (rf_tx_active) { bus_give(); return; }
    at1846_profile_analog();                      /* 12.5 kHz analog profile incl. the page-1 AGC table, whatever
                                                     the channel left loaded; then only the filters go wide */
    at1846_write_reg(0x5A, (S->v5a & ~0x0E00u) | AVG_5A);
    at1846_write_reg(0x33, AGC_33);
    at1846_write_reg(0x05, 0x8763);               /* normal reference mode (readback scale) */
    at1846_write_reg(0x49, SQ_SHUT);              /* squelch thresholds max: keep audio shut */
    if (S->band < 2) { at1846_uhf_frontend_set(0); at1846_vhf_frontend_set(1); }
    else { at1846_vhf_frontend_set(0); at1846_uhf_frontend_set(1); }
    bus_give();
    S->rearm = 0;
}

static void acquire(void)
{
    S->saved_dw = radio_settings[0x2D];
    S->saved_ps = radio_settings[0x0B];
    S->acquired = 1;                              /* before the change: see scope_settings_write */
    radio_settings[0x2D] = 0;                     /* dual watch: would retune over the scan */
    radio_settings[0x0B] = 0;                     /* power save: sleeps the front ends */
    DEMCR |= 1u << 24;                            /* TRCENA, then the DWT cycle counter */
    DWT_CTRL |= 1u;
    bus_take();                                   /* stock 0x5A: saved once, profile reloads don't rewrite it */
    S->v5a = (uint16_t)at1846_read_reg(0x5A);
    bus_give();
    S->rearm = 1;
}

static void unset_5a(void)                        /* the stock profile reload doesn't rewrite it */
{
    bus_take();
    at1846_write_reg(0x5A, S->v5a);
    bus_give();
}

static int main_is_vfo_a(void) { return !radio_settings[0x2C] && radio_settings[0x15] == 1; }

/* The last 4 bytes of a channel record are unused, always 0, and saved with it. VFO A's hold its frequency (BCD) in
 * disguise when DMR was put there: on exactly that frequency every talkgroup is heard (scope_digi_monitor). */
#define MARK(rec) (*(volatile uint32_t *)((rec) + 0x7C))
#define MARK_OF(rec) (*(volatile uint32_t *)(rec) ^ 0x5C09E5A7u)

/* Make a record hear f: narrow, simplex, no tones, either slot. type: 0 analog, 1 DMR, 2 the baseband finds out */
static void rec_listen(uint8_t *t, uint32_t f, uint32_t type)
{
    freq_10hz_to_bcd(f, t);
    t[8] = (t[8] & 0x0C) | (uint8_t)type;
    t[9] = 0;                                     /* no CTCSS/DCS */
    t[0x19] &= 0x0F;                              /* carrier squelch */
    t[0x1A] &= 0x0F;                              /* no selective calling */
    t[0x21] = (t[0x21] & (uint8_t)~0x2Cu) | 0x10; /* either slot; no APRS receive: with its mute option the speaker stays off */
}

/* What was heard on f, into VFO A and the flash, and VFO A selected. Stock's own key functions do the switching (they
 * need the standby screen); where they refuse nothing is written, so never into a memory channel. */
static void keep(uint32_t f)
{
    struct heard d = *HEARD;
    if (f == 16197500 || f == 16202500) d.mode = H_FM;       /* AIS, which the ais mod wants analog */
    if (popup_id) ui_popup_close();               /* else the V/M key only closes it (volume) */
    if (radio_settings[0x21]) { radio_settings[0x21] = 0; rf_cmd_post(0xC); }    /* FM radio: V/M would be its key */
    if (radio_settings[0x2C]) key_pf_main_ch_switch();
    if (!radio_settings[0x2C] && !main_is_vfo_a()) key_pf_vfo_mr();
    if (!main_is_vfo_a() || cur_chan_rec != chan_rec_a) return;
    rec_listen(chan_rec_a, f, d.mode == H_FM ? 0 : d.mode == H_DMR ? 1 : 2);
    if (d.mode == H_DMR && d.cc < 16) chan_rec_a[0x20] = d.cc;
    if (d.mode == H_DMR && d.dst) chan_rec_a[0x21] = (chan_rec_a[0x21] & 0xFE) | (d.slot == 2);
    MARK(chan_rec_a) = d.mode == H_FM ? 0 : MARK_OF(chan_rec_a);
    sides_reload_freqs();
    vfo_zone_reload[0] = 0;                       /* set after stock's repeater search: then the save does nothing */
    chan_rec_save_current();
    settings_save_nand();
}

/* Give the radio back: settings, optional tune (into VFO A), stock retune (front end, filter, 0x49, profile). */
static void restore(void)
{
    if (S->acquired) {
        radio_settings[0x2D] = S->saved_dw;
        radio_settings[0x0B] = S->saved_ps;
        unset_5a();
        S->acquired = 0;
    }
    sides_reload_freqs();                         /* also points cur_chan_rec back at the real record */
    uint32_t t = S->tune;
    S->tune = 0;
    if (S->to_standby && screen_id == SCOPE_ID)
        screen_id = 0;
    if (t && screen_id == 0) keep(t);
    chan_apply();                                 /* DMR reconfig + RF retune (profile, 0x49, front end) */
    rf_cmd_post(1);
    app_event_post(0xFFFFFFFFu);
}

/* RX tracking-filter PWM for f, as stock rf_frontend_tune_from_tables computes it (same tables and integer
 * maths, clamped to the calibrated edges). Without it readings far from the VFO frequency are skewed. */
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

static uint32_t rssi3(void)                       /* median of 3 0x1B reads (drops a bus-glitch read) */
{
    uint32_t a = at1846_read_reg(0x1B) >> 8 & 0xFF, b = at1846_read_reg(0x1B) >> 8 & 0xFF,
             c = at1846_read_reg(0x1B) >> 8 & 0xFF;
    return a > b ? (b > c ? b : (a > c ? c : a)) : (a > c ? a : (b > c ? c : b));
}

/* Start receiving at f (10 Hz units); the RSSI settles while the caller does something else. */
static void tune(uint32_t f)
{
    uint32_t w = (f << 4) / 100;                  /* reg 0x29/0x2A = f_kHz x 16 */
    if (S->rearm) chip_setup();
    frontend_tune_pwm_write(track_pwm(f));        /* settles within the dwell */
    bus_take();
    if (rf_tx_active) { bus_give(); return; }     /* a packet was keyed while we waited: the chip is the transmitter's */
    at1846_write_reg(0x29, w >> 16);
    at1846_write_reg(0x2A, w & 0xFFFF);
    at1846_write_reg(0x30, R30 & ~0x20u);         /* the synthesizer takes the word on RX start */
    at1846_write_reg(0x30, R30);
    S->t0 = DWT_CYCCNT;
    S->tuned = f;
    bus_give();
}

/* Finish the measurement tune() started: raw RSSI once `us` have passed, 0 if it was disturbed. */
/* Has the stock RF path re-entered (task_p7 rf_cmd_apply_lo: a key, a popup, or rf_pll_lock_watchdog looking while
 * the synthesizer settles) and reloaded the channel? Bus held. 0x33 tells at once, except that the stock DMR
 * profiles below 300 MHz hold the same value: hence the front-end switch, and the squelch the scope keeps shut. */
static int disturbed(void)
{
    uint32_t fe = S->band < 2 ? 0x302u : 0x203u;
    if ((at1846_read_reg(0x33) & 0xFFFF) != AGC_33 || (at1846_reg1f_shadow & 0x303u) != fe) return 1;
    return S->pos % LIVE == 0 && ((at1846_read_reg(0x49) & 0xFFFF) != SQ_SHUT || (at1846_read_reg(0x1F) & 0x303u) != fe);
}

static uint32_t read_rssi(uint32_t us)
{
    uint32_t f = S->tuned, d = S->div, t0 = S->t0;
    if (DWT_CYCCNT != t0)                         /* (the emulator's counter stands still) */
        while (DWT_CYCCNT - t0 < us * CYC_PER_US)
            ;
    bus_take();
    if (rf_tx_active) { bus_give(); return 0; }
    uint32_t lost = (uint32_t)disturbed(), m = rssi3(), rb = 0, hot = m * 8 >= (uint32_t)S->fl + HOT * 8;
    if (hot) rb = (at1846_read_reg(0x29) & 0xFFFF) << 16 | (at1846_read_reg(0x2A) & 0xFFFF);
    bus_give();
    if (lost) {                                   /* set up again, drop this reading */
        chip_setup();
        return 0;
    }
    if (hot) {                                    /* on frequency? readback = VCO/6 in 1/4424.6 kHz units:
                                                     rb*6000 ~ f * div * 44246; tolerance 50 kHz */
        uint64_t got = (uint64_t)rb * 6000u, want = (uint64_t)f * d * 44246u, tol = (uint64_t)5000u * d * 44246u;
        if (got + tol < want || got > want + tol)
            return 0;
    }
    return m ? m : 1;
}

static uint32_t measure(uint32_t f, uint32_t us) { tune(f); return read_rssi(us); }

static int32_t over(uint32_t raw, uint32_t fl)
{
    int32_t o = (int32_t)raw - (int32_t)fl;
    return o < 0 ? 0 : o > 63 ? 63 : o;
}

/* a reading of step i: spectrum, peak hold and the waterfall row being filled */
static void paint(uint32_t i, int32_t o, int fresh)
{
    uint32_t vn = S->vn, x = i - S->vs, c0 = x * COLS / vn, c1 = ((x + 1) * COLS - 1) / vn, lv = level_of(o);
    struct row *r = &S->wf[S->head];
    if (x >= vn || c1 >= COLS) return;            /* a key changed the view just now (p10 preempts the sweep) */
    for (uint32_t c = c0; c <= c1; c++) {
        if ((fresh && (c0 != c1 || c != S->lastc)) || S->cur[c] < o + 1)
            S->cur[c] = (uint8_t)(o + 1);         /* a column of several steps shows the strongest */
        uint32_t hs = S->pass_s * 2u;
        if (o >= B->hold[c] || ((S->sec - B->hold_t[c]) & 0xFF) > (hs < HOLD_S ? HOLD_S : hs)) {
            B->hold[c] = (uint8_t)o;
            B->hold_t[c] = (uint8_t)S->sec;
        }
        uint32_t sh = (c & 1) * 4;
        if ((r->px[c >> 1] >> sh & 15u) < lv)
            r->px[c >> 1] = (uint8_t)((r->px[c >> 1] & ~(15u << sh)) | lv << sh);
    }
    if (fresh) S->lastc = (uint8_t)c1;
    if (S->sp_lo > c0) S->sp_lo = (uint8_t)c0;
    if (S->sp_hi < c1 || S->sp_lo > S->sp_hi) S->sp_hi = (uint8_t)c1;
}

static void new_row(void)
{
    uint32_t h = (S->head + 1) % WF_ROWS;
    struct row *r = &S->wf[h];
    for (uint32_t i = 0; i < COLS / 2; i++) r->px[i] = 0;
    r->vs = S->vs;
    r->vn = (uint16_t)(S->vn | S->band << 14);
    S->head = (uint8_t)h;
    if (S->nrows < WF_ROWS) S->nrows++;
    S->t_row = OSTime;
    S->dirty |= D_ROW;
    app_event_post(POST_BIT);
}

static void hit_seen(struct hit *h, int32_t o)
{
    /* it must have been found silent: `last` alone also gets old when nothing looked for a while */
    if ((!h->cnt || (!h->on && ((S->sec - h->last) & 0xFFFF) >= NEW_S)) && h->cnt < 127) h->cnt++;
    h->on = 1;
    h->now = (uint8_t)o;
    if (o > h->peak) h->peak = (uint32_t)o;
    h->last = S->sec;
}

/* Where the carrier is: the wide filter's edges at +-7.5 kHz read the same only if it is centred. The
 * difference is ~6.6 dB per kHz of offset. FM swings it, hence the averaging; out of range it saturates,
 * hence two rounds. Returns 0 if the signal stopped meanwhile. */
static uint32_t centre(uint32_t f, uint32_t fl)
{
    for (uint32_t k = 0; k < 2; k++) {
        int32_t d = 0, sum = 0;
        for (uint32_t j = 0; j < 4; j++) {
            int32_t a = (int32_t)measure(f + 750, SLOW_US), b = (int32_t)measure(f - 750, SLOW_US);
            d += a - b;
            sum += a > b ? a : b;
        }
        if (sum < (int32_t)(fl + 3) * 4) return 0;
        d = d * 100 / 26;                         /* 4 pairs x 6.6 dB per 100 (1 kHz) */
        d = d > 450 ? 450 : d < -450 ? -450 : d;
        f = (uint32_t)((int32_t)f + d);
    }
    return f;
}

/* Room on the list for a signal o dB strong: a free place, else the longest silent, those outside the view first. What
 * was heard in the last two passes stays, or a crowded band would push its signals off and measure them anew all the
 * time; only a clearly stronger signal takes the place of the weakest. 0 = no room. */
static struct hit *slot(int32_t o)
{
    struct hit *old = 0, *weak = 0, *cur = hit_near(S->cursor, STEP / 2);
    uint32_t keep = S->pass_s ? S->pass_s * 2u + 2 : 255, age = 0;
    for (struct hit *k = S->hits; k < S->hits + NHITS; k++) {
        if (!k->f) return k;
        if (k->lock || k == cur) continue;
        uint32_t a = (S->sec - k->last) & 0xFFFF;
        if (col_of(hit_f(k)) >= COLS) a += 0x10000;
        else if (k->on || a <= keep) {
            if (!weak || k->peak < weak->peak) weak = k;
            continue;
        }
        if (!old || a > age) { old = k; age = a; }
    }
    if (old) return old;
    if (weak && o >= (int32_t)weak->peak + 4) return weak;
    S->full |= 1;
    return 0;
}

/* a local maximum of the sweep at step i, o dB over the floor */
static void candidate(uint32_t i, int32_t o)
{
    uint32_t f = S->blo + i * STEP, fl = (uint32_t)S->fl >> 3, m;
    struct hit *h = hit_near(f, 800);
    if (h) { hit_seen(h, o); return; }
    if (!slot(o)) return;                         /* before the slow part */
    m = measure(f, SLOW_US);
    if (m < fl + KEEP) return;
    if (over(m, fl) > o) o = over(m, fl);
    uint32_t g = centre(f, fl);
    if (g) f = g;
    h = hit_near(f, 500);                         /* the edge of a neighbour that is listed already */
    if (h) { hit_seen(h, o); return; }
    h = slot(o);
    if (!h) return;
    h->f = (f + 125) / 250;
    h->cnt = 0; h->peak = 0; h->lock = 0; h->on = 0;
    h->fl = (uint8_t)fl;
    hit_seen(h, o);
    S->dirty |= D_TEXT;
}

/* between sweep steps: is a recently heard signal still there? */
static void revisit(void)
{
    for (uint32_t n = 0; n < NHITS; n++) {
        S->rr = (uint8_t)((S->rr + 1) % NHITS);
        struct hit *h = &S->hits[S->rr];
        if (!h->f || h->lock || ((S->sec - h->last) & 0xFFFF) > 10 || col_of(hit_f(h)) >= COLS) continue;
        uint32_t g = S->gen, m = measure(hit_f(h), FAST_US);
        if (!m || S->gen != g) return;
        int32_t o = over(m, h->fl);
        if (o >= KEEP) {
            hit_seen(h, o);
            paint((hit_f(h) - S->blo) / STEP, o, 0);
        } else if (o < GONE) h->on = 0;
        return;
    }
}

/* Reading v of step i. Something wider than any radio signal, such as a 6 MHz TV channel, is another noise floor: go
 * there at once, and back down behind it; the picture still shows it over the floor around it. At the tracker's 1/8 dB
 * per step it takes 3 MHz, full of false signals on the way up and deaf on the way down. */
static void wide(uint32_t i, uint32_t v)
{
    int32_t d = (int32_t)v * 8 - S->fl, r = S->run;
    S->av = (uint8_t)(S->av ? (S->av * 3u + v + 2) / 4 : v);
    if (d >= HOT * 8) r = r < 0 ? 1 : r + 1;
    else if (d <= -HOT * 8) r = r > 0 ? -1 : r - 1;
    else r = r > 1 ? r - 2 : r < -1 ? r + 2 : 0;  /* a dip or two doesn't end it */
    if (r >= WIDE || r <= -WIDE) {
        uint32_t f = S->blo + i * STEP;
        for (struct hit *h = S->hits; r > 0 && h < S->hits + NHITS; h++)    /* what its edge just put on the list */
            if (h->cnt == 1 && !h->lock && hit_f(h) <= f + STEP && hit_f(h) + (WIDE + 4) * STEP > f) { h->f = 0; S->dirty |= D_TEXT; }
        if (r > 0 && !S->base) S->base = (uint8_t)(S->fl >> 3);
        S->fl = (int16_t)(S->av * 8);
        S->p1 = S->p2 = 0;
        r = 0;
    }
    if (S->fl >> 3 <= S->base + 3) S->base = 0;   /* out of it */
    S->run = (int8_t)r;
}

/* One step of the sweep (exported for the emulation test). */
void scope_scan_step(void)
{
    uint32_t g = S->gen, v, i;
    uint32_t s = secs();
    if (s != S->sec) { S->sec = (uint16_t)s; S->dirty |= D_TEXT; app_event_post(POST_BIT); }
    if (!S->acquired) acquire();
    if (S->rearm) chip_setup();
    if (g != S->row_gen) {                        /* new view */
        S->row_gen = g;
        S->pos = 0; S->prime = 0; S->fl = 0; S->fails = 0;
        S->p1 = S->p2 = 0; S->lastc = 0xFF; S->pass_s = 0; S->run = 0; S->av = S->base = S->full = 0;
        S->t_pass = OSTime;
        new_row();
    }
    if (S->prime < PRIME) {                       /* noise floor at the start of the view: mean of 16 steps */
        v = measure(view_lo() + S->prime * STEP, FAST_US);
        if (!v || S->gen != g) return;
        S->fl = (int16_t)(S->fl + v);             /* the sum, then x8 / 16 */
        if (++S->prime == PRIME) S->fl = S->fl0 = S->fl / 2;
        return;
    }
    i = S->vs + S->pos;
    if (S->tuned != S->blo + i * STEP) tune(S->blo + i * STEP);     /* else the previous step has done it */
    v = read_rssi(FAST_US);
    S->tuned = 0;
    if (S->gen != g) return;                      /* view changed meanwhile: drop */
    if (!v && ++S->fails < 3) return;             /* disturbed: again */
    /* the next step settles while this one is worked on; whatever measures in between (candidate, revisit)
     * leaves another frequency in tuned, and that step then starts over */
    int look = (S->pos + 1u) % REVISIT == 0 && S->vn > 400;
    if (S->pos + 1u < S->vn && !look) tune(S->blo + (i + 1) * STEP);
    S->fails = 0;
    int32_t o = 0;
    if (v) {
        wide(i, v);
        o = over(v, (uint32_t)S->fl >> 3);
        S->fl = (int16_t)(S->fl + (v * 8 > (uint32_t)S->fl ? FL_UP : -FL_UP));
        if (S->pos == FL_AT) S->fl0 = S->fl;      /* where the next pass starts */
        paint(i, S->base ? over(v, S->base) : o, 1);
    }
    if (S->pos && S->p1 >= HOT && S->p1 >= S->p2 && S->p1 > o)
        candidate(i - 1, S->p1);
    if (S->pos) {                                 /* a listed signal whose step has just gone by quietly */
        int32_t q = S->p1 > S->p2 ? S->p1 : S->p2;
        if (o < GONE && q < GONE) {
            struct hit *h = hit_near(S->blo + (i - 1) * STEP, STEP / 2);
            if (h) h->on = 0;
        }
    }
    S->p2 = S->p1; S->p1 = (int8_t)o;
    S->pos++;
    if (look) revisit();
    if (S->gen != g) return;
    if (S->pos >= S->vn) {                        /* end of the pass */
        if (S->p1 >= HOT && S->p1 >= S->p2) candidate(i, S->p1);
        uint32_t dt = OSTime - S->t_pass;
        S->pass_s = (uint8_t)(dt > 20000 ? 100 : (dt + 199) / 200);
        S->t_pass = OSTime;
        S->pos = 0; S->p1 = S->p2 = 0; S->lastc = 0xFF; S->passes++; S->run = 0; S->av = S->base = 0;
        S->full = (uint8_t)((S->full & 1) << 1);
        S->fl = S->fl0;
        if ((OSTime - S->t_row) * 5 >= ROW_MS) new_row();
    }
    if (S->pos % LIVE == 0) {
        S->dirty |= D_LIVE;
        app_event_post(POST_BIT);
    }
    if (S->pos % YIELD == 0) OSTimeDly(1);
}

/* Listening is narrow, where stock's noise squelch is 10 dB tighter than on a 25 kHz channel: digital signals (noise
 * reading 46-53) are seen but stay silent. So stock's 25 kHz threshold, 62 - 2 x level, but below what an empty channel
 * reads (59). Checked at every reading: stock writes its own whenever it applies the channel. Bus held. */
static void loosen_squelch(void)
{
    uint32_t l = ana_squelch_level_get(rf_side), up = 62u - 2u * l;
    if (!l || l > 9) return;
    if (up > 56) up = 56;
    up = up << 7 | (up - 3u);
    if ((at1846_read_reg(0x48) & 0xFFFF) != up) at1846_write_reg(0x48, up);
}

/* What the baseband makes of it, every 50 ms. Reports of the frequency before may still come in at first. DMR: whatever
 * the colour code is becomes the one stock expects, or it would drop the frames. */
static void follow(void)
{
    struct heard *d = HEARD;
    if (d->n < 6) { d->n++; sct_ev_slot_found = 0; sct_ev_dmr_cc = 0xFF; return; }
    uint32_t cc = sct_ev_dmr_cc;
    if (rx_audio_open && !chan_is_digital()) {
        d->mode = H_FM; d->dst = 0;
        sct_ev_slot_found = 0; sct_ev_dmr_cc = 0xFF;
        return;
    }
    if (cc < 16) {
        d->mode = H_DMR; d->cc = (uint8_t)cc;
        if (dmr_cc_rx != cc) dmr_cc_rx = (uint8_t)cc;
    } else if (sct_ev_slot_found && d->mode != H_DMR) { d->mode = H_DMR; d->cc = 0xFF; d->dst = 0; }
    if (d->mode == H_DMR && dmr_link_state == 1 && dmr_call_phase == 1 && (dmr_call_type == 2 || dmr_call_type == 0x13)) {
        d->dst = (uint32_t)dmr_rx_dst_be24[0] << 16 | (uint32_t)dmr_rx_dst_be24[1] << 8 | dmr_rx_dst_be24[2];
        d->src = dmr_peer_id_bcd[0] | (uint32_t)dmr_peer_id_bcd[1] << 8 | (uint32_t)dmr_peer_id_bcd[2] << 16 | (uint32_t)dmr_peer_id_bcd[3] << 24;
        d->grp = dmr_rx_dst_group;
        d->slot = (uint8_t)(1 + ((&dmr_link_state)[17] >> 6 & 1));
    }
}

/* Left alone: close through the STOP path. Audio someone may be listening to counts as use. */
static int idle(void)
{
    if (S->state == ST_LISTEN && (ana_sq_open || rx_audio_open)) S->t_key = (uint16_t)secs();
    if (((secs() - S->t_key) & 0xFFFF) < IDLE_S) return 0;
    S->to_standby = 1;
    S->state = ST_STOP;
    return 1;
}

/* One iteration of the scan task (exported for the emulation test). */
void scope_service(void)
{
    if (S->magic != MAGIC) { OSTimeDly(20); return; }
    if (S->state == ST_RUN) {
        if (rf_tx_active && aprs_tx_on) {         /* a beacon or TNC packet: wait it out, then set the chip up again */
            S->rearm = 1; S->tuned = 0;
            OSTimeDly(4);
            return;
        }
        if (rf_tx_active) { S->to_standby = 1; S->state = ST_STOP; return; }
        if (!idle()) scope_scan_step();
    } else if (S->state == ST_STOP) {
        restore();
        S->state = ST_IDLE;
    } else if (S->state == ST_HALT) {
        S->state = ST_HALTED;                     /* between measurements: p10 may take over */
    } else if (S->state == ST_LISTEN) {
        OSTimeDly(10);
        if (S->state != ST_LISTEN || idle()) return;
        bus_take();
        S->lvl = (uint8_t)(at1846_read_reg(0x1B) >> 8);
        loosen_squelch();
        bus_give();
        follow();
        S->sec = (uint16_t)secs();
        S->dirty |= D_TEXT;
        app_event_post(POST_BIT);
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
static void view(uint32_t level)                  /* zoom level around the cursor, inside the range */
{
    uint32_t rn = RANGES[S->range].n, n = rn >> (3 * level), rs = (RANGES[S->range].lo - S->blo) / STEP;
    if (n < MIN_STEPS) n = MIN_STEPS;
    uint32_t c = (S->cursor - S->blo) / STEP, s = c > rs + n / 2 ? c - n / 2 : rs;
    if (s + n > rs + rn) s = rs + rn - n;
    S->level = (uint8_t)level;
    OSSchedLock();                                /* the two halves of the view change together */
    S->vs = (uint16_t)s; S->vn = (uint16_t)n;
    S->gen++;
    OSSchedUnlock();
    S->dirty |= D_FULL;
}

static void clear_trace(void)
{
    for (uint32_t c = 0; c < COLS; c++) S->cur[c] = B->hold[c] = 0;
}

/* The same frequencies in the new view: spectrum and peaks carry over. Zooming in would stretch a column into a slab
 * that the peak trace holds for 30 s: there the peaks start again from the listed signals, at their frequencies. */
static void rezoom(uint32_t level)
{
    uint8_t t[COLS];
    uint8_t *a[3] = { S->cur, B->hold, B->hold_t };
    uint32_t os = S->vs, on = S->vn;
    view(level);
    for (uint32_t k = S->state == ST_LISTEN; k < 3; k++) {   /* cur[] is the channel record then */
        for (uint32_t c = 0; c < COLS; c++) {
            int32_t x = (int32_t)(S->vs * COLS + c * S->vn + S->vn / 2) - (int32_t)(os * COLS);
            t[c] = x >= 0 && x / (int32_t)on < (int32_t)COLS ? a[k][x / (int32_t)on] : 0;
        }
        for (uint32_t c = 0; c < COLS; c++) a[k][c] = S->vn < on ? 0 : t[c];
    }
    if (S->vn < on)
        for (struct hit *h = S->hits; h < S->hits + NHITS; h++) {
            uint32_t c = h->f && !h->lock && ((S->sec - h->last) & 0xFFFF) < HOLD_S ? col_of(hit_f(h)) : COLS;
            if (c < COLS && h->peak > B->hold[c]) { B->hold[c] = h->peak; B->hold_t[c] = (uint8_t)h->last; }
        }
}

static void set_range(uint32_t r)
{
    uint32_t lo = RANGES[r].lo, f = S->cursor;
    S->range = (uint8_t)r;
    S->band = lo < 20000000u ? 0 : lo < 30000000u ? 1 : 2;
    S->blo = S->band == 0 ? 13100000u : S->band == 1 ? 20000000u : 39300000u;
    S->div = S->band == 0 ? 6 : S->band == 1 ? 4 : 2;
    if (f < lo || f >= lo + RANGES[r].n * STEP) S->cursor = lo + RANGES[r].n / 2 * STEP;
    S->rearm = 1;                                 /* front end of the band */
    clear_trace();
    view(0);
}

/* is this mod built into the image? (a settings byte outlives the mod that wrote it) */
static int in_image(const char *name)
{
    const uint8_t *e = (const uint8_t *)0x080E7800u + 16;       /* mod table (patches/modbuild.py): 32 B each, name first */
    for (uint32_t n = *(const uint16_t *)0x080E780Au; n; n--, e += 32) {
        uint32_t i = 0;
        while (name[i] && e[i] == (uint8_t)name[i]) i++;
        if (!name[i] && !e[i]) return 1;
    }
    return 0;
}

void scope_open(void)
{
    static const char *const NO_AIS[2] = { "AIS is on:", "no scope" }, *const NO_TNC[2] = { "TNC is on:", "no scope" };
    uint32_t ais = tim6_audio_mode == 6, tnc = (radio_settings[0x54] & 1) && in_image("tnc");
    if (screen_id != 0 || rf_tx_active)
        return;
    if (ais || tnc) {                             /* ais receiving, or tnc mode on (its settings byte): both need the
                                                     receiver, dual watch and the channel their own way, so never both */
        popup_desc = ais ? NO_AIS : NO_TNC;
        ui_popup_show(0x12);
        return;
    }
    if (S->magic != MAGIC || OSTCBPrioTbl[SCAN_PRIO] == 0) {   /* cold start or after a reset */
        uint8_t *p = (uint8_t *)S;
        for (uint32_t i = 0; i < sizeof *S; i++) p[i] = 0;
        S->magic = MAGIC;
    }
    if (S->state != ST_IDLE)
        return;
    if (OSTCBPrioTbl[SCAN_PRIO] == 0) {
        for (int i = 0; i < STACK_W; i++) B->stk[i] = 0xA5A5A5A5u;    /* high-water mark: hwtest.py */
        OSTaskCreate(scope_task, 0, &B->stk[STACK_W - 1], SCAN_PRIO);
    }
    uint32_t f = rx_freq_a, r = 0;                /* the main side's, whichever that is */
    for (uint32_t i = 0, n = 0xFFFF; i < NRANGES; i++)         /* the narrowest range that holds it */
        if (f >= RANGES[i].lo && f < RANGES[i].lo + RANGES[i].n * STEP && RANGES[i].n < n) {
            r = i;
            n = RANGES[i].n;
        }
    S->sec = S->t_key = (uint16_t)secs();
    for (uint32_t i = 0; i < NHITS; i++) S->hits[i].on = 0;
    S->cursor = f;
    S->tune = 0; S->to_standby = 0; S->acquired = 0; S->list = 0;
    S->sp_lo = 0xFF; S->sp_hi = 0;
    set_range(r);
    S->dirty = D_FULL;
    screen_id = SCOPE_ID;
    S->state = ST_RUN;
    app_event_post(0x80000000u | POST_BIT);
}

static void halt(void)                            /* stop the scan task between measurements */
{
    if (S->state != ST_RUN) return;
    S->state = ST_HALT;
    for (int i = 0; i < 60 && S->state != ST_HALTED; i++)
        OSTimeDly(1);                             /* a new signal's centring takes up to ~60 ms */
}

/* Exit from p10: halt the scan task, then restore here, in the key task, where the stock V/M toggle and
 * screen changes belong. */
static void exit_now(uint32_t tune)
{
    halt();
    S->state = ST_HALTED;
    S->tune = tune;
    S->to_standby = 1;
    restore();
    S->state = ST_IDLE;
}

static void forget_heard(void)
{
    for (uint32_t i = 128; i < COLS; i++) S->cur[i] = 0;
}

/* Hear the cursor's frequency through the stock receive path, as a narrow channel for FM and DMR (the baseband finds
 * out which) with carrier squelch and both time slots, whatever the channel is: the stock code gets a private copy of the channel record (cur[], unused
 * while not scanning). The real record is never written; sides_reload_freqs points back at it. */
static void listen(void)
{
    uint8_t *t = S->cur;
    halt();
    S->state = ST_HALTED;
    unset_5a();
    sides_reload_freqs();
    for (uint32_t i = 0; i < 128; i++) t[i] = cur_chan_rec[i];
    rec_listen(t, S->cursor, 2);
    forget_heard();
    cur_chan_rec = t;
    rx_freq_a = rx_freq_b = S->cursor;            /* past the region clamp: PTT is dead in here */
    rf_chan_rec_select();
    rf_freq_select_active();
    chan_apply();
    rf_cmd_post(1);
    S->tuned = S->cursor;                         /* where retune() may start from */
    S->lvl = 0;
    S->state = ST_LISTEN;
    S->dirty |= D_FULL;
}

/* The signal shown in f's column: on the air first, then the strongest. Zoomed out a column is up to 1.1 MHz wide, so the bar under the cursor is rarely at its frequency. */
static struct hit *hit_in_col(uint32_t f)
{
    struct hit *best = 0;
    uint32_t c = col_of(f), top = 0;
    for (struct hit *h = S->hits; h < S->hits + NHITS; h++) {
        uint32_t g = hit_f(h), v = 1u + h->peak + h->on * 64u;
        if (!h->f || h->lock || col_of(g) != c) continue;
        if (v > top) { top = v; best = h; }
    }
    return c < COLS ? best : 0;
}

/* From the sweep: the cursor sits on the 12.5 kHz grid, beside the signal it shows. */
static void listen_here(void)
{
    struct hit *h = hit_near(S->cursor, STEP / 2);
    if (!h || h->lock) h = hit_in_col(S->cursor);
    if (h) S->cursor = hit_f(h);
    S->t0 = 0;                                    /* the knob is free (see listen_key) */
    listen();
}

/* Already listening, a little further: only the synthesizer moves, so the audio doesn't drop out as it does with
 * a channel change. The squelch calibration goes by frequency, hence the full way every 2 MHz. */
static void retune(void)
{
    uint32_t f = S->cursor, d = f > S->tuned ? f - S->tuned : S->tuned - f;
    if (d > 200000u) { listen(); return; }
    forget_heard();
    freq_10hz_to_bcd(f, S->cur);                  /* record and frequencies as listen() leaves them: stock may */
    rx_freq_a = rx_freq_b = f;                    /* apply the channel again at any time */
    rf_freq_select_active();
    frontend_tune_pwm_write(track_pwm(f));
    bus_take();
    if (!rf_tx_active) {
        uint32_t r = at1846_read_reg(0x30) & 0xFFFF;
        at1846_set_freq(f);
        at1846_write_reg(0x30, r & ~0x20u);       /* the synthesizer takes the word on RX start */
        at1846_write_reg(0x30, r | 0x20u);
    }
    bus_give();
}

static void resume(void)
{
    S->state = ST_HALTED;
    sides_reload_freqs();
    chan_apply();                                 /* without it the DMR baseband, left in analog, reports a call */
    rf_cmd_post(1);                               /* on a digital channel, and the call screen closes the scope */
    for (uint32_t c = 0; c < COLS; c++) S->cur[c] = 0;
    S->rearm = 1;
    if (col_of(S->cursor) >= COLS) view(S->level);
    S->gen++;
    S->state = ST_RUN;
    S->dirty |= D_FULL;
}

/* move the cursor to the next signal by frequency, round and round; only the list page stops at ignored ones */
static void next_hit(int up)
{
    uint32_t best = 0, wrap = 0;
    for (const struct hit *h = S->hits; h < S->hits + NHITS; h++) {
        uint32_t f = hit_f(h);
        if (!in_view(h) || (h->lock && !S->list)) continue;
        if (up ? f > S->cursor && (!best || f < best) : f < S->cursor && f > best) best = f;
        if (!wrap || (up ? f < wrap : f > wrap)) wrap = f;
    }
    if (!best) best = wrap;
    if (best) S->cursor = best;
}

static void zoom(int in)                          /* stops at both ends: a press too many mustn't listen or leave */
{
    if (in ? S->vn > MIN_STEPS : S->level != 0) rezoom(in ? S->level + 1u : S->level - 1u);
}

static void install(void)
{
    if (key_fn_table[FN_ID] != scope_open)
        key_fn_table[FN_ID] = scope_open;
}

/* Knob acceleration: detents in the same direction less than 120/60/30 ms apart count 2/4/8. Timed on the
 * DWT cycle counter (0 = not running: 1). */
static uint32_t knob_step(uint32_t dir)
{
    uint32_t now = DWT_CYCCNT, ms = (now - S->knob_t) / (CYC_PER_US * 1000u), step = 1;
    if (now != S->knob_t && dir == S->knob_dir)
        step = ms < 30 ? 8 : ms < 60 ? 4 : ms < 120 ? 2 : 1;
    S->knob_t = now;
    S->knob_dir = (uint8_t)dir;
    return step;
}

static void knob(uint32_t dir)                    /* whole columns, but never less than a step; lands on the grid */
{
    uint32_t lo = view_lo(), n = S->vn, per = n > COLS ? n / COLS : 1, d = knob_step(dir) * per,
             i = S->cursor > lo ? (S->cursor - lo + STEP / 2) / STEP : 0, f;
    i = dir == 1 ? i + d : i > d ? i - d : 0;
    if (i >= n) i = n - 1;
    f = S->cursor;
    S->cursor = lo + i * STEP;
    struct hit *h = hit_in_col(S->cursor);     /* onto the signal there, if that is further the same way */
    if (h && (dir == 1 ? hit_f(h) > f : hit_f(h) < f)) S->cursor = hit_f(h);
}

static void listen_key(uint32_t k)
{
    uint32_t f = S->cursor;
    if (k == 0x0C || k == 0x0E || k == 0x13) { resume(); return; }
    if (k == 0x14) { exit_now(f); return; }
    if (k == 0x0D || k == 0x0F) next_hit(1);
    else if (k == 0x10) next_hit(0);
    else if (k == 0x11 || k == 0x12) {            /* fine steps inside the range; stops at a listed signal on the way */
        uint32_t n = knob_step(k - 0x10u);        /* t0: when this spin was caught. Spinning on means past the others too */
        if (n == 1) S->t0 = 0;
        else if (S->t0 && DWT_CYCCNT - S->t0 < CATCH_MS * 1000u * CYC_PER_US) return;
        uint32_t up = k == 0x11, spun = S->t0, d = n * FINE, lo = RANGES[S->range].lo,
                 g = up ? f / FINE * FINE + d : (f + FINE - 1) / FINE * FINE - d;
        for (struct hit *h = S->hits; h < S->hits + NHITS; h++) {
            uint32_t x = hit_f(h);
            if (!spun && h->f && !h->lock && (up ? x > f && x <= g : x < f && x >= g)) { g = x; S->t0 = DWT_CYCCNT; }
        }
        if (g >= lo && g < lo + RANGES[S->range].n * STEP) S->cursor = g;
        if (col_of(S->cursor) >= COLS) rezoom(S->level);
    }
    if (S->cursor == f) return;
    if (k == 0x11 || k == 0x12) retune(); else listen();
}

void scope_key(void)
{
    install();
    if (live() && S->state == ST_STOP && screen_id == SCOPE_ID) {
        restore();                                /* exit pending and the scan task hasn't taken it: */
        S->state = ST_IDLE;                       /* the user pressed again, so do it here (p10) */
        return;
    }
    if (!is_open() || screen_id != SCOPE_ID) {
        scope_next_key();
        return;
    }
    ui_activity_wake();                           /* stock does this first: backlight, power save */
    S->t_key = (uint16_t)secs();
    uint32_t k = key_code, rep = key_long_press;
    struct hit *h = hit_near(S->cursor, STEP / 2);
    S->dirty |= D_CUR;
    if (rep && k != 0x0D) ;                       /* a held Up/Down repeats: one press, one change */
    else if (S->state == ST_LISTEN) listen_key(k);
    else switch (k) {
    case 0x11: case 0x12:
        if (S->list) next_hit(k == 0x11); else knob(k - 0x10);
        break;
    case 0x0F: case 0x10:                         /* Up/Down: range, or the list's selection */
        if (S->list) next_hit(k == 0x10);
        else set_range((S->range + (k == 0x0F ? 1u : NRANGES - 1u)) % NRANGES);
        break;
    case 0x0D:                                    /* Menu: next signal; held: forget them all */
        if (rep) { for (uint32_t i = 0; i < NHITS; i++) S->hits[i].f = 0; clear_trace(); S->dirty |= D_FULL; }
        else next_hit(1);
        break;
    case 0x01: if (h) h->lock ^= 1; break;        /* 0: ignore this signal / take it back */
    case 0x0B: S->list ^= 1; S->dirty |= D_FULL; break;          /* * */
    case 0x0C: S->list = 0; listen_here(); break;      /* # */
    case 0x14: if (S->list) { S->list = 0; listen_here(); } else zoom(1); break;   /* P2 */
    case 0x13: if (S->list) { S->list = 0; S->dirty |= D_FULL; } else zoom(0); break;   /* P1 */
    case 0x0E: if (S->list) { S->list = 0; S->dirty |= D_FULL; } else exit_now(0); break;   /* Exit */
    default: break;
    }
    if (is_open()) app_event_post(POST_BIT);
}

void scope_ptt(void)
{
    if (live() && S->state != ST_IDLE)
        return;                                   /* no transmitting from the scope (side keys end in scope_key) */
    scope_next_ptt();
}

/* ---------------- DMR while listening (stock's tasks) ---------------- */
static int hearing(void) { return live() && S->state == ST_LISTEN; }

/* digi_monitor_get, slot_follow_option_get: calls to anyone are heard, whatever Digi Monitor is set to, while
 * listening and on the frequency keep() put into VFO A */
uint32_t scope_digi_monitor(const volatile uint8_t *settings)
{
    if (hearing() || (rf_chan_rec == chan_rec_a && settings[0x15] == 1 && MARK(chan_rec_a) == MARK_OF(chan_rec_a))) return 2;
    return settings[0x49];
}

/* sct_link_request: nothing the baseband would send by itself (receipts, position replies) goes out from in here */
void scope_tx_switch(uint32_t want)
{
    if (want != 2 || !hearing()) sct_tx_switch_digital(want);
}

int scope_tx_allowed_(uint32_t type, uint32_t want)
{
    return want == 2 && hearing() ? -1 : dmr_call_type_allowed(type);
}

__attribute__((naked)) void scope_tx_allowed(void)          /* `want` is in the caller's r5 */
{
    __asm__ volatile("mov r1, r5\n b scope_tx_allowed_\n");
}

/* dmr_call_screen_show, r0 = &screen_id: our screen counts as 0x0B, which it leaves alone. Flags are the result */
__attribute__((naked)) void scope_call_screen(void)
{
    __asm__ volatile("ldrb r0, [r0]\n cmp r0, %0\n it eq\n moveq r0, #0x0B\n cmp r0, #0x0B\n bx lr\n" :: "i"(SCOPE_ID));
}

/* ---------------- nothing borrowed gets saved ---------------- */
/* settings_save_nand -> nand_write, the settings page: with the user's dual watch and power save, not our zeros */
void scope_settings_write(uint32_t addr, uint8_t *buf, uint32_t n)
{
    if (live() && S->acquired) { buf[0x2D] = S->saved_dw; buf[0x0B] = S->saved_ps; }
    nand_write(addr, buf, n);
}

uint32_t scope_rec_borrowed(void) { return live() && cur_chan_rec == S->cur; }

/* chan_rec_save_current, just after its push {r4, lr}: the private record must not go into the user's channel or VFO.
 * Then it returns to the caller right here; else on with the stock call. */
__attribute__((naked)) void scope_chan_save(void)
{
    __asm__ volatile("push {r4, lr}\n bl scope_rec_borrowed\n pop.w {r4, lr}\n cbz r0, 1f\n pop {r4, pc}\n"
                     "1: b tone_mbox_flush_pending\n");
}

/* ---------------- display (task_p12) ---------------- */
void scope_render(void)
{
    install();
    if (!is_open()) {
        if (live() && S->state != ST_IDLE && screen_id == SCOPE_ID) return;   /* p10 at work */
        scope_next_render();
        return;
    }
    if (screen_id != SCOPE_ID) {                  /* stock took the screen (call alert, popup) */
        S->to_standby = 0;
        S->state = ST_STOP;
        scope_next_render();
        return;
    }
    uint8_t e, d = S->dirty;
    S->dirty = 0;
    if (disp_dirty_bits & 0x80000000u) d |= D_FULL;
    uint32_t vol = popup_id == 1;                 /* stock's volume popup: not painted in here, so say it in our words */
    if (vol || S->vol) d |= D_TEXT;
    if (vol) S->t_key = (uint16_t)secs();
    S->vol = (uint8_t)vol;
    uint32_t lo = S->sp_lo, hi = S->sp_hi;        /* p12 preempts the scan task, never the reverse */
    S->sp_lo = 0xFF; S->sp_hi = 0;
    OSSemPend(lcd_bus_sem, 0, &e);
    if (d & D_FULL) {
        fill(0, 0, COLS - 1, 127, 0);
        for (uint32_t i = 0; i < 10; i++) S->shown[i] = 0;
        draw_header();
    }
    if (S->list) {
        if (d & (D_FULL | D_CUR | D_TEXT)) draw_list();
    } else {
        if (d & D_FULL) draw_scale();
        if (d & (D_FULL | D_CUR | D_ROW)) draw_cols(0, COLS - 1);
        else if (lo <= hi && hi < COLS) draw_cols(lo, hi);
        if (d & (D_FULL | D_ROW)) draw_waterfall(0, COLS - 1, WF_ROWS);
        else if (lo <= hi && hi < COLS) draw_waterfall(lo, hi, 1);
        if (d & (D_FULL | D_CUR | D_TEXT)) draw_lines();
    }
    OSSemPost(lcd_bus_sem);
    disp_dirty_bits = 0;
}
