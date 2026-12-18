/* fastscan: speeds up the stock memory and VFO scans by pre-checking channels with a fast RSSI probe
 * (VFO scan: see fastscan_vfo at the end; the memory scan is described here).
 *
 * Stock steps one channel at a time through the full channel switch (record load from NAND,
 * sides_reload_freqs, chan_apply = SCT3258 reconfig + RF command 4, a 50 ms sleep, then a 40 ms dwell
 * for the squelch). This mod hooks the scan_rec_load call that follows the stock index advance in the
 * three step sequences of scan_mem_step. Before the load it probes the channel the index points at, using the
 * scope's measurement (fast retune by 0x29/0x2A + RX restart, fast AGC 0x33=0x44DD, 15 ms settle,
 * median of 3 RSSI reads). Quiet channels are skipped with the plain index advance and never
 * applied. The loop stops, and the stock step continues as usual with the channel the index points
 * at, when:
 *   - a channel reads above its band's noise floor + margin (hot: the stock squelch/tone/DMR check
 *     decides),
 *   - the probe can't judge it (unknown floor, synthesizer readback off, out of the lock range, a
 *     priority channel): stock checks it as before,
 *   - the time budget is used up (keeps task_p14's own jobs, keypad included, running); that last
 *     channel was measured quiet, so the stock dwell after it is cut to one tick.
 * Anything uncertain falls back to stock behaviour: the probe only ever skips channels it measured
 * as quiet. The probe sleeps inside the stock step, so the scan can be stopped meanwhile (p10 scan_stop
 * from a key, a call, ...): scan_stop puts the zone position back into the same byte (0x200003A4 is
 * scan_idx only while scanning) and loads the zone channel. The hook then skips scan_rec_load, which
 * would load scan_list[zone position] over it; the chan_apply that follows re-applies the right channel. Chip setup is not restored here: the stock chan_apply that follows reloads it
 * (RF command 4), except RSSI averaging 0x5A, which the profile never writes and is restored here.
 * Integer only. Measurements behind the numbers: patches/mods/scope/OVERVIEW.md. */
#include "fw.h"

#define MAGIC      0x38537346u   /* "FsS8": bump with every struct state change (mod RAM survives resets
                                    and reflashes: an old layout must not be taken as initialised) */
#define DWELL_MS   15            /* RSSI settle after an RX restart with AGC_33 (scope: floor and strong
                                    carriers true from ~6 ms, a +15 dB carrier from ~13-15 ms) */
#define AVG        2             /* 0x5A[11:10] RSSI averaging while probing (stock 3) */
#define AGC_33     0x44DD        /* fast-settling AGC (stock DMR-profile value) */
#define CYC_PER_MS 120000u
#define FLOOR_N    40            /* recent readings per band for the noise floor */
#define MARGIN     6             /* dB over the floor that counts as a signal (pokeable). Measured (sqsweep.py, HackRF CW,
                                    probe readings +-2 dB): the stock squelch opened at +9, stayed shut at
                                    +7. The squelch is the chip noise detector, not 0x49 RSSI (0x49 sits below
                                    the floor), so there is no register to derive it from. */
#define BUDGET_MS  200           /* probing per stock step at most (pokeable: cfg.budget_ms) */
#define F_VFO      1             /* flags: speed up the VFO scan as well */
#define SEL_SLOT   0x32          /* scan_idx of the selected (non-list) channel */
#define DISP_MS    100           /* while probing, show the probed channel this often (name mode: a NAND
                                    read each, ~9 ms): the display walks through the list, ~10 channels/s */

struct state {
    uint32_t magic;
    uint8_t  enabled;            /* 0: stock scan untouched */
    uint8_t  margin;             /* dB */
    uint16_t budget_ms;
    uint8_t  cold_apply;         /* the step that follows applies a channel measured quiet */
    uint8_t  band;               /* front end currently set: 0 none, 1 VHF, 2 220, 3 UHF */
    uint16_t v5a;                /* stock 0x5A for this step */
    uint32_t v30;                /* 0x30 with the 12.5 kHz mode, RX bit set */
    /* statistics for the host (tools: patches/mods/fastscan/mod.py layout) */
    uint32_t steps;              /* stock steps that ran the probe */
    uint32_t probes;             /* channels measured */
    uint32_t skipped;            /* channels skipped as quiet */
    uint32_t hot;                /* stops on a reading above floor + margin */
    uint32_t unsure;             /* stops because the probe couldn't judge */
    uint32_t budget_out;         /* stops on the time budget */
    uint32_t probe_cyc;          /* DWT cycles spent probing, total */
    uint8_t  last_db, last_floor;
    uint8_t  watch_idx, watch_db;/* host diagnostics: the last reading of list index watch_idx (0xFF none) */
    uint8_t  fl_ring[3][FLOOR_N];/* per band: VHF, 220, UHF */
    uint8_t  fl_n[3], fl_i[3];
    uint8_t  ev_i, flags;        /* flags: F_VFO (VFO scan too) */
    uint32_t ev[16];             /* last stops by the probe: idx | dB << 8 | floor << 16 | result << 24 */
    uint32_t last_step;          /* OSTime of the last probing step: a 2 s gap flushes the cache */
    uint32_t disp_t;             /* DWT count at the last name update */
    uint32_t stop_races;         /* steps that found the scan stopped after probing (record load skipped) */
    uint16_t disp_ms;            /* display update interval while probing (0: no updates) */
    uint8_t  disp_on;            /* painter hooks show disp_*: 1 frequency, 3 frequency + name */
    uint32_t disp_f;             /* probed channel's frequency (10 Hz) */
    uint8_t  disp_name[16];      /* and its name (name display mode) */
};
/* Frequency cache, in the boot-RAM slice (mod.py RAM_BOOT): zeroed at every boot, used only while scanning. */
struct cache {
    uint16_t ch1[51];            /* per scan_list index (50 = the selected-channel slot): channel + 1, 0 none */
    uint32_t f[51];              /* and its RX frequency, 10 Hz units */
};
#define C ((struct cache *)MOD_BOOT_RAM)
_Static_assert(sizeof(struct cache) <= MOD_BOOT_RAM_SIZE, "cache doesn't fit the boot-RAM slice");
#define S ((struct state *)MOD_RAM)
_Static_assert(__builtin_offsetof(struct state, ev_i) == 174 && __builtin_offsetof(struct state, ev) == 176,
               "diagnostics layout changed: update scantest.py");
_Static_assert(__builtin_offsetof(struct state, stop_races) == 248, "update mod.py O_RACES");
_Static_assert(__builtin_offsetof(struct state, disp_on) == 254 && __builtin_offsetof(struct state, disp_f) == 256,
               "update mod.py O_DISP");
_Static_assert(sizeof(struct state) <= 280, "struct state grew: update mod.py RAM");
_Static_assert(__builtin_offsetof(struct state, steps) == 16 && __builtin_offsetof(struct state, last_db) == 44 &&
               __builtin_offsetof(struct state, fl_ring) == 48, "struct state layout changed: update mod.py");

#define DEMCR      (*(volatile uint32_t *)0xE000EDFC)
#define DWT_CTRL   (*(volatile uint32_t *)0xE0001000)
#define DWT_CYCCNT (*(volatile uint32_t *)0xE0001004)

static void init(void)
{
    if (S->magic == MAGIC)
        return;
    uint8_t *p = (uint8_t *)S;
    for (uint32_t i = 0; i < sizeof(struct state); i++) p[i] = 0;
    S->enabled = 1;
    S->margin = MARGIN;
    S->budget_ms = BUDGET_MS;
    S->watch_idx = 0xFF;
    S->flags = F_VFO;
    S->disp_ms = DISP_MS;
    S->magic = MAGIC;
}

static int may_probe(void)                       /* memory scan */
{
    return S->enabled && scan_mode == 2 && !rf_tx_active;
}

/* VFO scan. 0x20000CE4/5 (side A/B): vfo_step reloads that side's zone channel after writing the
 * frequency, so the probed frequency would never be used: left to stock. */
static int may_probe_vfo(void)
{
    const volatile uint8_t *zone_reload = (const volatile uint8_t *)0x20000CE4u;
    return S->enabled && (S->flags & F_VFO) && scan_mode == 1 && !rf_tx_active
        && !zone_reload[radio_settings[0x2C] ? 1 : 0];
}

static void bus_take(void) { uint8_t e; OSSemPend(at1846_bus_sem, 0, &e); }
static void bus_give(void) { OSSemPost(at1846_bus_sem); }

/* Sleep most of the wait (other tasks run), spin the rest on the cycle counter. */
static void dwell(uint32_t t0, uint32_t ms)
{
    uint32_t el = (DWT_CYCCNT - t0) / CYC_PER_MS;
    if (ms >= el + 5)
        OSTimeDly((ms - el) / 5);
    if (DWT_CYCCNT == t0)
        return;                                   /* counter not running (emulator) */
    while (DWT_CYCCNT - t0 < ms * CYC_PER_MS)
        ;
}

/* band of f (10 Hz units): 1 VHF (VCO /6), 2 220 (/4), 3 UHF (/2), 0 outside the lock range */
static uint32_t band_of(uint32_t f)
{
    if (f >= 13100000u && f <= 17800000u) return 1;
    if (f >= 20000000u && f <= 28600000u) return 2;
    if (f >= 39300000u && f <= 57200000u) return 3;
    return 0;
}

static void chip_setup(void)
{
    bus_take();
    at1846_profile_analog();                      /* 12.5 kHz analog profile whatever the channel left */
    S->v30 = ((at1846_read_reg(0x30) & 0xFFFF) & ~0x3000u) | 0x20u;
    at1846_write_reg(0x5A, (S->v5a & ~0x0C00u) | (AVG << 10));
    at1846_write_reg(0x33, AGC_33);
    at1846_write_reg(0x05, 0x8763);               /* normal reference mode (readback scale) */
    at1846_write_reg(0x49, 0x3FFF);               /* squelch thresholds max: no noise bursts while probing */
    bus_give();
    S->band = 0;
}

/* RX tracking-filter PWM for f, as stock rf_frontend_tune_from_tables (scope.c has the same) */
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

static uint32_t rssi3(void)
{
    uint32_t a = at1846_read_reg(0x1B) >> 8 & 0xFF, b = at1846_read_reg(0x1B) >> 8 & 0xFF,
             c = at1846_read_reg(0x1B) >> 8 & 0xFF;
    return a > b ? (b > c ? b : (a > c ? c : a)) : (a > c ? a : (b > c ? c : b));
}

/* RSSI at f (10 Hz units, band b), 0 if the step was disturbed (readback off, stock reload) */
static uint32_t measure(uint32_t f, uint32_t b)
{
    static const uint8_t DIV[4] = { 0, 6, 4, 2 };
    uint32_t w = (f << 4) / 100, d = DIV[b];
    frontend_tune_pwm_write(track_pwm(f));
    bus_take();
    if (S->band != b) {
        if (b == 3) { at1846_vhf_frontend_set(0); at1846_uhf_frontend_set(1); }
        else { at1846_uhf_frontend_set(0); at1846_vhf_frontend_set(1); }
        S->band = (uint8_t)b;
    }
    at1846_write_reg(0x29, w >> 16);
    at1846_write_reg(0x2A, w & 0xFFFF);
    at1846_write_reg(0x30, S->v30 & ~0x20u);      /* the synthesizer takes the word on RX start */
    at1846_write_reg(0x30, S->v30);
    uint32_t t0 = DWT_CYCCNT;
    bus_give();
    dwell(t0, DWELL_MS);
    bus_take();
    uint32_t rb = ((at1846_read_reg(0x29) & 0xFFFF) << 16) | (at1846_read_reg(0x2A) & 0xFFFF);
    uint32_t agc = at1846_read_reg(0x33) & 0xFFFF;
    uint32_t m = rssi3();
    bus_give();
    if (agc != AGC_33) {                          /* stock RF path reloaded a profile meanwhile */
        if (may_probe() || may_probe_vfo()) chip_setup();   /* (not if the scan was stopped: that was its restore) */
        return 0;
    }
    uint64_t got = (uint64_t)rb * 6000u, want = (uint64_t)f * d * 44246u, tol = (uint64_t)5000u * d * 44246u;
    if (got + tol < want || got > want + tol)
        return 0;
    return m ? m : 1;
}

/* Noise floor of band b: 30th percentile of the recent readings; the minimum while fewer than 10
 * are known (low side = more stops, never a missed signal); 0 = unknown. */
static uint32_t floor_of(uint32_t b)
{
    uint8_t *r = S->fl_ring[b - 1];
    uint32_t n = S->fl_n[b - 1];
    if (n == 0)
        return 0;
    if (n < 10) {
        uint32_t mn = 255;
        for (uint32_t i = 0; i < n; i++) if (r[i] < mn) mn = r[i];
        return mn;
    }
    uint32_t k = n * 3 / 10, below = 0;
    for (uint32_t v = 1; v < 256; v++) {
        for (uint32_t i = 0; i < n; i++) below += r[i] == v;
        if (below > k) return v;
    }
    return 255;
}

static void floor_add(uint32_t b, uint32_t m)
{
    uint32_t j = b - 1;
    S->fl_ring[j][S->fl_i[j]] = (uint8_t)m;
    S->fl_i[j] = (uint8_t)((S->fl_i[j] + 1) % FLOOR_N);
    if (S->fl_n[j] < FLOOR_N) S->fl_n[j]++;
}

static uint32_t bcd_10hz(const uint8_t *p)       /* 4 BCD bytes, big-endian digits */
{
    uint32_t v = 0;
    for (int i = 0; i < 4; i++) v = v * 100 + (p[i] >> 4) * 10 + (p[i] & 15);
    return v;
}

static uint32_t rec_addr(uint32_t ch)              /* NAND address of channel ch's record, active bank */
{
    uint32_t blk = 0x800000u + (ch >> 7) * 0x40000u;
    if (!nand_blk_is_active(blk))
        blk += 0x20000u;
    return blk + (ch & 127) * 0x40u;
}

/* Walking display. The standby painter draws the main channel's name from cur_chan_rec+0x23 and its
 * frequency from rx_freq_a; hooks at those two spots (fastscan_draw_name, fastscan_fmt_freq) show the
 * probed channel instead while disp_on. Nothing of the radio's own state is touched: stock keys and menus
 * save cur_chan_rec to NAND (chan_rec_save_current) and the RF code reads rx_freq_a, any of which can run
 * while a probe sleeps. disp_on ends with the probe run; stock's next apply redraws the real channel. */
static void show(uint32_t ch, uint32_t f)
{
    uint8_t on = 1;
    if (ch < 4000 && radio_settings[1] == 0) {    /* name mode: one NAND read (skipped for VFO: no name) */
        spiflash_read_span(rec_addr(ch) + 0x23, S->disp_name, 16);
        on = 3;
    }
    S->disp_f = f;
    S->disp_on = on;
    chan_change_ui_post();
}

static int disp_active(void)
{
    return S->magic == MAGIC && S->disp_on && scan_mode != 0;
}

/* Hook: standby painter -> ui_draw_text_centered(..., cur_chan_rec + 0x23) (both name branches). */
void fastscan_draw_name(uint32_t a0, uint32_t a1, uint32_t a2, uint32_t a3, uint32_t a4, uint32_t a5,
                        const uint8_t *txt)
{
    ui_draw_text_centered(a0, a1, a2, a3, a4, a5, disp_active() && (S->disp_on & 2) ? S->disp_name : txt);
}

/* Hook: standby painters -> freq_10hz_to_bcd(rx_freq_a, buf) (frequency mode, VFO). */
void fastscan_fmt_freq(uint32_t f, uint8_t *out)
{
    freq_10hz_to_bcd(disp_active() ? S->disp_f : f, out);
}

enum { R_COLD, R_HOT, R_UNSURE };

/* Measure f and judge it against its band's floor; tag = list index (0x32 VFO) for the event log. */
static uint32_t judge(uint32_t f, uint32_t tag)
{
    uint32_t b = band_of(f);
    if (!b)
        return R_UNSURE;
    uint32_t m = measure(f, b);
    S->probes++;
    if (!m)
        return R_UNSURE;
    uint32_t fl = floor_of(b);
    floor_add(b, m);
    S->last_db = (uint8_t)m;
    S->last_floor = (uint8_t)fl;
    if (tag == S->watch_idx) S->watch_db = (uint8_t)m;
    uint32_t r = !fl ? R_UNSURE : m >= fl + S->margin ? R_HOT : R_COLD;
    if (r != R_COLD) {
        S->ev[S->ev_i] = tag | m << 8 | fl << 16 | r << 24;
        S->ev_i = (uint8_t)((S->ev_i + 1) & 15);
    }
    return r;
}

/* Display tick due? (rate limit for the walking display; none while the backlight is off: nobody sees it,
 * and in name mode each update costs a NAND read. The first key lights it, the next tick shows the list.) */
static int disp_due(void)
{
    if (!S->disp_ms || !backlight_lit || DWT_CYCCNT - S->disp_t < S->disp_ms * CYC_PER_MS)
        return 0;
    S->disp_t = DWT_CYCCNT;
    return 1;
}

/* Probe session around one stock step: chip set up for probing, stock 0x5A kept to restore. */
static uint32_t session_begin(void)
{
    DEMCR |= 1u << 24;
    DWT_CTRL |= 1u;
    bus_take();
    S->v5a = (uint16_t)at1846_read_reg(0x5A);
    bus_give();
    chip_setup();
    S->steps++;
    return DWT_CYCCNT;
}

/* The keypad is polled by task_p14's own loop, which waits while we probe inside scan_tick: poll it
 * between probes, or a short key press (Scan to stop it) falls inside a probe run and is never seen.
 * keypad_scan hands released keys to p10 and waits until they are handled, so a stop runs right here;
 * callers check may_probe*() afterwards. No bus semaphore or scheduler lock may be held. */
static void poll_keys(void)
{
    keypad_scan();
}

static int budget_out(uint32_t t0)
{
    uint32_t el = DWT_CYCCNT - t0;
    if (el == 0 || el < (uint32_t)S->budget_ms * CYC_PER_MS)
        return 0;
    S->budget_out++;
    S->cold_apply = 1;                            /* quiet: stock applies it (display, keys), short dwell */
    return 1;
}

static void session_end(uint32_t t0)
{
    bus_take();
    at1846_write_reg(0x5A, S->v5a);               /* the profile never writes it: restore here */
    bus_give();
    S->probe_cyc += DWT_CYCCNT - t0;
    S->last_step = OSTime;
    S->disp_on = 0;                               /* stock's apply that follows redraws the real channel */
}

/* Probe the channel scan_idx points at. */
static uint32_t probe(void)
{
    uint32_t idx = scan_idx, ch, slot;
    if (idx > SEL_SLOT || scan_idx_is_priority())
        return R_UNSURE;
    if (idx == SEL_SLOT) {                        /* the selected channel (not a list member): stock loads it
                                                     from the zone list (scan_rec_load), so it is known too */
        if (scan_sel_in_list || scan_sel_pos >= 250)
            return R_UNSURE;
        ch = (radio_settings[0x2C] ? zone_chans_b : zone_chans_a)[scan_sel_pos];
        slot = 50;
    } else {
        ch = scan_list[idx];
        slot = idx;
    }
    if (ch >= 4000)
        return R_UNSURE;
    /* RX frequency (record +0) from the cache, else NAND: ~9 ms even for 4 bytes, as other tasks keep
     * moving the SPI driver's page cache (the full chan_rec_read_nand: two page loads, ~14 ms) */
    uint32_t f;
    if (C->ch1[slot] == ch + 1) {
        f = C->f[slot];
    } else {
        uint8_t rec[4];
        spiflash_read_span(rec_addr(ch), rec, 4);
        f = bcd_10hz(rec);
        C->ch1[slot] = (uint16_t)(ch + 1);
        C->f[slot] = f;
    }
    uint32_t r = judge(f, idx);
    if (r == R_COLD && disp_due())
        show(ch, f);
    return r;
}


/* Probe from the advanced index and skip quiet channels (scan_idx moves). */
static void probe_loop(void)
{
    init();
    S->cold_apply = 0;
    if (!may_probe())
        return;
    uint32_t t0 = session_begin();
    if (OSTime - S->last_step > 400 || S->last_step > OSTime) {   /* 2 s without probing (scan stopped, long stop on a
                                                     signal): the list or a channel may have changed */
        for (uint32_t i = 0; i < 51; i++) C->ch1[i] = 0;
    }
    for (uint32_t n = 0; n <= 50; n++) {
        uint32_t r = probe();
        poll_keys();
        if (r == R_HOT) { S->hot++; break; }
        if (r == R_UNSURE) { S->unsure++; break; }
        if (budget_out(t0))
            break;
        int stopped;
        OSSchedLock();                            /* a stop can't slip in between the check and the move */
        stopped = !may_probe();
        if (!stopped) {
            scan_idx_step();                      /* the plain advance (scan_advance minus priority logic) */
            scan_idx = (uint8_t)scan_idx_next_valid(scan_idx, scan_dir);
        }
        OSSchedUnlock();
        if (stopped)
            break;
        S->skipped++;
    }
    session_end(t0);
}

/* Hook: scan_mem_step -> scan_rec_load, right after the stock index advance. */
void fastscan_load(void)
{
    probe_loop();
    if (scan_mode == 2)                           /* stopped while probing: scan_stop loaded the channel */
        scan_rec_load();
    else
        S->stop_races++;
}

/* Hook: scan_mem_step -> scan_dwell_reset at the end of the same step sequence. */
void fastscan_dwell(void)
{
    scan_dwell_reset();
    if (S->magic == MAGIC && S->cold_apply) {
        S->cold_apply = 0;
        scan_dwell_10ms = 1;                      /* measured quiet: go on at the next 10 ms tick */
    }
}

/* ---------------- VFO scan ---------------- */
/* Region limits of band b (1 VHF, 2 220, 3 UHF) from the firmware's RX band tables (the ones vfo_step's
 * band-edge jumps use; band-unlock patched region 1). */
static uint32_t region_edge(uint32_t b, uint32_t hi)
{
    static const uint32_t LO[4] = { 0, 0x080A0D24u, 0x080A0E44u, 0x080A0C04u };
    uint32_t r = region_info[3];
    if (r >= 18) return hi ? 0 : 0xFFFFFFFFu;
    return *(const volatile uint32_t *)(LO[b] + (hi ? 0x48u : 0u) + 4 * r);
}

/* Hook: vfo_step -> freq_10hz_to_bcd(next, cur_chan_rec). Stock has computed its next frequency g1
 * (step table, scan range with wrap, or region-edge jumps). While scanning, probe g1 and the ones after
 * it and write the first hot one (or the last quiet one when the budget runs out) instead: stock then
 * applies it as usual. Following frequencies: the stock freq_step_wrap in scan-range mode (exact, wraps
 * included); band-wide, the same step while it stays inside the band's region limits (an edge is left to
 * stock's next step, which knows the jumps). Stopped meanwhile: stock's own g1. */
void fastscan_vfo(uint32_t g1, uint8_t *rec)
{
    init();
    uint32_t g = g1;
    S->cold_apply = 0;
    int probing = rec == cur_chan_rec && may_probe_vfo();
    if (probing) {
        uint32_t step = *(const volatile uint32_t *)(0x080A0BDCu + 4u * (radio_settings[8] < 10 ? radio_settings[8] : 5));
        uint32_t up = scan_dir, range = vfo_scan_range_on, lo = vfo_scan_lo, hi = vfo_scan_hi;
        uint32_t t0 = session_begin();
        for (uint32_t n = 0; n < 2000; n++) {
            uint32_t r = judge(g, SEL_SLOT);
            poll_keys();
            if (r == R_HOT) { S->hot++; break; }
            if (r == R_UNSURE) { S->unsure++; break; }
            if (budget_out(t0))
                break;
            uint32_t nx;
            if (range) {
                nx = freq_step_wrap(g, hi, lo, step, up);
            } else {
                uint32_t b = band_of(g);
                nx = up ? g + step : g - step;
                if (nx < region_edge(b, 0) || nx > region_edge(b, 1)) {
                    S->cold_apply = 1;            /* band edge: stock's next step knows the jump */
                    break;
                }
            }
            if (!may_probe_vfo())
                break;
            if (disp_due())
                show(0xFFFF, nx);
            g = nx;
            S->skipped++;
        }
        session_end(t0);
    }
    if (scan_mode != 1) {
        S->cold_apply = 0;
        if (probing)                              /* stopped while probing (a key, via poll_keys): scan_stop
                                                     saved the VFO at the current frequency; stay there */
            return;
        g = g1;                                   /* not scanning (knob step etc.): stock's value */
    }
    freq_10hz_to_bcd(g, rec);
}
