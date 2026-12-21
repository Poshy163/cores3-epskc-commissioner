/*
 * Battery charge as the share of on-battery runtime left.
 *
 * The AXP2101's own gauge (register 0xA4) does not track this cell under the
 * device's load. On 2026-12-16 a run-down from 88 % lasted 3 h 48 min, but the
 * gauge took 87 minutes to fall from 88 to 70 % and only 44 minutes from 50 %
 * to off, so its 15 % low-battery warning came 7 minutes before shutdown. The
 * PMIC cannot measure current, so this estimates from what it can see:
 *
 *  - On battery the device's load is steady, so runtime left falls linearly
 *    with time, and the filtered cell voltage maps onto it through the curve
 *    measured that day. A run first averages the voltage for three minutes,
 *    holding whatever value it started with, then calibrates from the curve.
 *    Unless the cell is already low, the initial drop is rate limited too.
 *    From then on the estimate never rises and falls no faster than
 *    BATTERY_SOC_MAX_DROP_PER_MIN, so a burst of load or a noisy reading
 *    cannot throw it, and an unplug shorter than three minutes changes
 *    nothing.
 *  - On USB the cell carries no load and its voltage says little. The estimate
 *    keeps its value and climbs while the charger runs, at the rate the
 *    charger's fixed current fills this cell; a charge the charger calls done
 *    is 100 %.
 *  - On restart power.c restores a validated USB hold from the PMIC data
 *    buffer. With no usable history on USB the estimate starts from the gauge.
 *
 * Pure logic, shared with the host tests (tools/test_battery_soc.c).
 */
#pragma once

#include <stdbool.h>
#include <stdint.h>

/*
 * Cell voltage under the device's own load (screen asleep, CPU at 80 MHz,
 * Wi-Fi power save) against runtime left, from the 2026-12-16 run-down:
 * unplugged at 88 % (4041 mV at rest), off near 3000 mV 228 minutes later.
 * Above 88 % the curve is extrapolated. A full battery lasts about 4 h 20 min
 * this way, so one percent is about 2.6 minutes.
 */
static const struct {
    int16_t mv;
    int8_t pct;
} BATTERY_SOC_CURVE[] = {
    { 4060, 100 }, { 3990, 88 }, { 3964, 80 }, { 3947, 75 }, { 3925, 70 },
    { 3902, 65 },  { 3878, 60 }, { 3856, 55 }, { 3845, 50 }, { 3834, 45 },
    { 3822, 40 },  { 3796, 35 }, { 3775, 30 }, { 3751, 25 }, { 3723, 20 },
    { 3689, 15 },  { 3625, 10 }, { 3575, 8 },  { 3510, 6 },  { 3411, 4 },
    { 3280, 2 },   { 3170, 1 },  { 3000, 0 },
};

/* Averaging window at the start of a battery run, before the curve is read. */
#define BATTERY_SOC_SETTLE_US    180000000
/* Time constant of the cell-voltage filter after that, in seconds. */
#define BATTERY_SOC_FILTER_S     160.0f
/* Fastest fall accepted on battery; the measured rate is about 0.4 %/min. */
#define BATTERY_SOC_MAX_DROP_PER_MIN 1.0f
/* Below every supported charge-resume point. A stale high USB reading
 * must not delay a low battery warning or prevent recharging. */
#define BATTERY_SOC_LOW_MV 3800
/*
 * Charging rates in percent per minute. The AXP2101 charges at a fixed 200 mA
 * (125 mA pre-charge, tapering to the 125 mA termination at constant voltage).
 * 0.9 %/min fits the 2026-12-16 recharge against the run-down's voltage
 * curve; the gauge itself counted about 1 %/min.
 */
#define BATTERY_SOC_RATE_TRICKLE 0.1f
#define BATTERY_SOC_RATE_PRE     0.56f
#define BATTERY_SOC_RATE_CC      0.9f
#define BATTERY_SOC_RATE_CV      0.72f
/* The charger must report done this long before the estimate becomes 100 %. */
#define BATTERY_SOC_DONE_US      60000000
/* Longest gap between samples that is counted (the power task samples every
 * 10 seconds), so a stalled task cannot add a burst of charge. */
#define BATTERY_SOC_MAX_STEP_US  30000000

/* Runtime left for a cell voltage measured under load, 0-100. */
static inline float battery_soc_from_mv(float mv)
{
    const int n = (int) (sizeof(BATTERY_SOC_CURVE) / sizeof(BATTERY_SOC_CURVE[0]));
    if (mv >= BATTERY_SOC_CURVE[0].mv) {
        return 100.0f;
    }
    for (int i = 1; i < n; i++) {
        if (mv >= BATTERY_SOC_CURVE[i].mv) {
            const float span_mv = (float) (BATTERY_SOC_CURVE[i - 1].mv - BATTERY_SOC_CURVE[i].mv);
            const float span_pct = (float) (BATTERY_SOC_CURVE[i - 1].pct - BATTERY_SOC_CURVE[i].pct);
            return (float) BATTERY_SOC_CURVE[i].pct +
                   (mv - (float) BATTERY_SOC_CURVE[i].mv) * span_pct / span_mv;
        }
    }
    return 0.0f;
}

enum { BATTERY_SOC_RUN_NONE, BATTERY_SOC_RUN_SETTLING, BATTERY_SOC_RUN_STEADY };

typedef struct {
    bool started;          /* an update has set at_us */
    bool done_seen;        /* the charger reported done at the previous update */
    bool run_free;         /* the battery run began with no estimate to hold */
    int run;               /* BATTERY_SOC_RUN_* */
    int run_n;             /* voltage samples averaged while settling */
    float pct;             /* estimate; negative while unknown */
    float mv_filt;         /* filtered cell voltage during a battery run */
    int64_t at_us;         /* time of the previous update */
    int64_t run_since_us;  /* first voltage sample of the current battery run */
    int64_t done_since_us; /* first update of the current charge-done spell */
} battery_soc_t;

#define BATTERY_SOC_INIT { false, false, false, BATTERY_SOC_RUN_NONE, 0, -1.0f, 0.0f, 0, 0, 0 }

typedef struct {
    bool present;    /* the PMIC detects a battery */
    bool usb;        /* USB power present */
    bool charging;   /* the charger is putting charge in */
    bool done;       /* the charger reports charge done */
    int phase;       /* AXP2101 status 2 bits [2:0] */
    int batt_mv;     /* cell voltage, -1 if unreadable */
    int gauge_pct;   /* the PMIC's own percent, -1 if unknown */
} battery_soc_input_t;

static inline float battery_soc_charge_rate(int phase)
{
    switch (phase) {
    case 0:  return BATTERY_SOC_RATE_TRICKLE;
    case 1:  return BATTERY_SOC_RATE_PRE;
    case 2:  return BATTERY_SOC_RATE_CC;
    case 3:  return BATTERY_SOC_RATE_CV;
    default: return 0.0f;
    }
}

/* Feed one PMIC sample. Returns the estimate in whole percent, -1 if unknown. */
static inline int battery_soc_update(battery_soc_t *s, const battery_soc_input_t *in,
                                     int64_t now_us)
{
    int64_t step_us = s->started ? now_us - s->at_us : 0;
    if (step_us < 0) {
        step_us = 0;
    } else if (step_us > BATTERY_SOC_MAX_STEP_US) {
        step_us = BATTERY_SOC_MAX_STEP_US;
    }
    s->started = true;
    s->at_us = now_us;
    const float step_s = (float) step_us / 1e6f;

    if (!in->present) {
        s->pct = -1.0f;
        s->run = BATTERY_SOC_RUN_NONE;
        s->done_seen = false;
        return -1;
    }

    if (!in->usb) {
        s->done_seen = false;
        if (in->batt_mv >= 2500 && in->batt_mv <= 4500) {
            const float mv = (float) in->batt_mv;
            if (s->run == BATTERY_SOC_RUN_NONE) {
                s->run = BATTERY_SOC_RUN_SETTLING;
                s->run_since_us = now_us;
                s->run_n = 1;
                s->run_free = s->pct < 0.0f;
                s->mv_filt = mv;
            } else if (s->run == BATTERY_SOC_RUN_SETTLING) {
                s->run_n++;
                s->mv_filt += (mv - s->mv_filt) / (float) s->run_n;
            } else {
                const float a = step_s / (BATTERY_SOC_FILTER_S + step_s);
                s->mv_filt += a * (mv - s->mv_filt);
            }
            const float target = battery_soc_from_mv(s->mv_filt);
            if (s->run == BATTERY_SOC_RUN_SETTLING) {
                if (now_us - s->run_since_us >= BATTERY_SOC_SETTLE_US) {
                    s->run = BATTERY_SOC_RUN_STEADY;
                    /* A lit screen during a short unplug pulled the first
                     * calibration from 77 to 56, re-enabling charging. Give
                     * the settling window the same drop budget as steady
                     * running. A cold start has no prior estimate to trust. */
                    const float floor = s->pct - BATTERY_SOC_MAX_DROP_PER_MIN *
                                         (BATTERY_SOC_SETTLE_US / 60e6f);
                    s->pct = !s->run_free && s->mv_filt >= BATTERY_SOC_LOW_MV &&
                             target < floor ? floor : target;
                } else if (s->run_free) {
                    s->pct = target; /* nothing better to show meanwhile */
                }
            } else if (target < s->pct) {
                const float floor = s->pct - BATTERY_SOC_MAX_DROP_PER_MIN * step_s / 60.0f;
                s->pct = target > floor ? target : floor;
            }
        }
    } else {
        s->run = BATTERY_SOC_RUN_NONE;
        if (s->pct < 0.0f && in->gauge_pct >= 0 && in->gauge_pct <= 100) {
            s->pct = (float) in->gauge_pct;
        }
        if (s->pct >= 0.0f && in->charging) {
            s->pct += battery_soc_charge_rate(in->phase) * step_s / 60.0f;
            if (s->pct > 99.0f) {
                s->pct = 99.0f; /* 100 % is the charger's call */
            }
        }
        if (!in->done) {
            s->done_seen = false;
        } else if (!s->done_seen) {
            s->done_seen = true;
            s->done_since_us = now_us;
        } else if (now_us - s->done_since_us >= BATTERY_SOC_DONE_US) {
            s->pct = 100.0f;
        }
    }

    if (s->pct < 0.0f) {
        return -1;
    }
    const int pct = (int) (s->pct + 0.5f);
    return pct > 100 ? 100 : pct;
}
