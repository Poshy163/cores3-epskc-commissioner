#include <assert.h>
#include <stdbool.h>

#include "../main/charge_limit.h"

#define KEEP CHARGE_LIMIT_KEEP
#define CHARGE CHARGE_LIMIT_CHARGE
#define HOLD CHARGE_LIMIT_HOLD

/* Gauge reading, battery present, not estimated, charger not done. */
static charge_limit_action_t at(int limit, int percent)
{
    return charge_limit_decide(limit, true, percent, false, 3900, false);
}

int main(void)
{
    /* No limit: always allow charging, which also undoes an earlier hold. */
    assert(at(0, 100) == CHARGE && at(0, 50) == CHARGE);
    assert(charge_limit_decide(0, false, -1, false, -1, false) == CHARGE);
    assert(at(100, 100) == CHARGE);
    /* A limit inside the band would never resume: treated as no limit. */
    assert(at(CHARGE_LIMIT_BAND, 50) == CHARGE);

    /* Stop at the limit, resume ten points under it, keep state in between:
     * the register itself is the hysteresis memory. */
    assert(at(80, 80) == HOLD && at(80, 100) == HOLD && at(80, 81) == HOLD);
    assert(at(80, 79) == KEEP && at(80, 75) == KEEP && at(80, 71) == KEEP);
    assert(at(80, 70) == CHARGE && at(80, 20) == CHARGE && at(80, 0) == CHARGE);
    assert(at(60, 60) == HOLD && at(60, 51) == KEEP && at(60, 50) == CHARGE);
    assert(at(90, 90) == HOLD && at(90, 85) == KEEP && at(90, 80) == CHARGE);

    /* Charge done holds even when the gauge reads under the limit, so a
     * low-reading gauge cannot restart a charge on every replug. */
    assert(charge_limit_decide(80, true, 75, false, 4150, true) == HOLD);
    assert(charge_limit_decide(80, true, -1, false, 4150, true) == HOLD);

    /* No battery: nothing to hold or charge. */
    assert(charge_limit_decide(80, false, 90, false, 4100, false) == KEEP);
    assert(charge_limit_decide(80, false, 10, false, 3500, false) == KEEP);

    /* No trustworthy gauge: never hold on a guess, charge a plainly low cell. */
    assert(charge_limit_decide(80, true, -1, false, 4100, false) == KEEP);
    assert(charge_limit_decide(80, true, 95, true, 4150, false) == KEEP);
    assert(charge_limit_decide(80, true, 30, true, 3790, false) == CHARGE);
    assert(charge_limit_decide(80, true, -1, false, 3799, false) == CHARGE);
    assert(charge_limit_decide(80, true, -1, false, CHARGE_LIMIT_LOW_MV, false) == KEEP);
    assert(charge_limit_decide(80, true, -1, false, -1, false) == KEEP);
    assert(charge_limit_decide(80, true, -1, false, 2000, false) == KEEP);
    assert(charge_limit_decide(80, true, 101, false, 4100, false) == KEEP);
    return 0;
}
