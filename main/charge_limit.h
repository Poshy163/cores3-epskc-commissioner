/*
 * Battery care: a charge limit for a device that lives on USB power.
 *
 * Left alone, the AXP2101 charges to 100 % and starts a fresh charge every
 * time USB power returns, so each short unplug ends in a top-up and the cell
 * otherwise sits full in a warm case -- the worst case for calendar ageing.
 * With a limit set, the power task switches cell charging off at the limit
 * and back on only once the gauge reads CHARGE_LIMIT_BAND points below it, so
 * short unplugs and gauge wobble never start a top-up. USB keeps powering
 * the system while charging is off; the battery only supplies it when USB
 * goes away. Nothing discharges a cell that is above the limit: it comes down
 * when the device runs on battery.
 *
 * Pure policy, shared with the host tests (tools/test_charge_limit.c).
 */
#pragma once

#include <stdbool.h>

/* Charging resumes at limit - CHARGE_LIMIT_BAND percent or below. */
#define CHARGE_LIMIT_BAND 10

/* Without a usable gauge reading, charge anyway once the cell is plainly low:
 * about 45 % at rest, below every resume point the settings offer. */
#define CHARGE_LIMIT_LOW_MV 3800

typedef enum {
    CHARGE_LIMIT_KEEP,    /* leave the charger as it is */
    CHARGE_LIMIT_CHARGE,  /* switch cell charging on */
    CHARGE_LIMIT_HOLD,    /* switch cell charging off */
} charge_limit_action_t;

/*
 * limit_pct: 0 (or 100) charges to full as the PMIC does on its own.
 * percent:   gauge state of charge, -1 when unknown.
 * estimated: percent came from the voltage curve, not the gauge.
 * full:      the charger reports charge done.
 */
static inline charge_limit_action_t charge_limit_decide(int limit_pct, bool present,
                                                        int percent, bool estimated,
                                                        int batt_mv, bool full)
{
    if (limit_pct <= CHARGE_LIMIT_BAND || limit_pct >= 100) {
        return CHARGE_LIMIT_CHARGE;
    }
    if (!present) {
        return CHARGE_LIMIT_KEEP;
    }
    /* A cell the charger calls full is above any limit, gauge or not; this
     * also stops a gauge that reads low at termination from restarting a
     * charge on every replug. */
    if (full) {
        return CHARGE_LIMIT_HOLD;
    }
    if (percent < 0 || percent > 100 || estimated) {
        /* Never hold on a guess, but never leave a plainly low cell flat. */
        return batt_mv >= 2500 && batt_mv < CHARGE_LIMIT_LOW_MV ? CHARGE_LIMIT_CHARGE
                                                                : CHARGE_LIMIT_KEEP;
    }
    if (percent >= limit_pct) {
        return CHARGE_LIMIT_HOLD;
    }
    if (percent <= limit_pct - CHARGE_LIMIT_BAND) {
        return CHARGE_LIMIT_CHARGE;
    }
    return CHARGE_LIMIT_KEEP;
}
