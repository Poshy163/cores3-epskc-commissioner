/* Host test for main/battery_soc.h: the runtime-left battery estimate. */
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>

#include "../main/battery_soc.h"
#include "../main/charge_limit.h"

#define SEC 1000000LL
#define MIN (60 * SEC)

static int near(float a, float b, float tol)
{
    return a - b <= tol && b - a <= tol;
}

static battery_soc_input_t battery(int mv)
{
    battery_soc_input_t in = { true, false, false, false, 5, mv, -1 };
    return in;
}

static battery_soc_input_t usb(int gauge, bool charging, int phase)
{
    battery_soc_input_t in = { true, true, charging, false, phase, 4000, gauge };
    return in;
}

/*
 * The 2026-12-16 run-down: unplugged 16:37:00 at 88 %, off at 20:25:00.
 * Tenths of a minute after the unplug and the cell voltage then: 1-minute
 * readings for the first 18 and last 13 minutes, 5-minute means between.
 */
static const struct {
    int t10;
    int mv;
} RUN_DOWN[] = {
    { 5, 3994 },    { 15, 4002 },   { 25, 3978 },   { 35, 3997 },   { 45, 3995 },
    { 55, 3977 },   { 65, 3976 },   { 75, 3991 },   { 85, 3989 },   { 97, 3969 },
    { 107, 3987 },  { 117, 3988 },  { 127, 3986 },  { 137, 3983 },  { 147, 3984 },
    { 157, 3964 },  { 167, 3961 },  { 177, 3960 },  { 205, 3972 },  { 255, 3964 },
    { 305, 3950 },  { 355, 3945 },  { 405, 3936 },  { 455, 3927 },  { 505, 3918 },
    { 555, 3905 },  { 605, 3901 },  { 655, 3884 },  { 705, 3882 },  { 755, 3867 },
    { 805, 3868 },  { 855, 3854 },  { 905, 3853 },  { 955, 3849 },  { 1005, 3847 },
    { 1055, 3838 }, { 1105, 3828 }, { 1155, 3825 }, { 1205, 3832 }, { 1255, 3827 },
    { 1305, 3815 }, { 1355, 3796 }, { 1405, 3792 }, { 1455, 3782 }, { 1505, 3766 },
    { 1555, 3778 }, { 1605, 3758 }, { 1655, 3745 }, { 1705, 3728 }, { 1755, 3726 },
    { 1805, 3705 }, { 1855, 3696 }, { 1905, 3686 }, { 1955, 3653 }, { 2005, 3639 },
    { 2055, 3595 }, { 2105, 3538 }, { 2153, 3469 }, { 2160, 3443 }, { 2170, 3411 },
    { 2182, 3410 }, { 2192, 3391 }, { 2202, 3368 }, { 2212, 3342 }, { 2222, 3289 },
    { 2232, 3275 }, { 2242, 3209 }, { 2252, 3189 }, { 2262, 3112 }, { 2272, 3053 },
};

static float run_down_mv(float t10)
{
    const int n = (int) (sizeof(RUN_DOWN) / sizeof(RUN_DOWN[0]));
    for (int i = 1; i < n; i++) {
        if (t10 <= (float) RUN_DOWN[i].t10) {
            const float f = (t10 - (float) RUN_DOWN[i - 1].t10) /
                            (float) (RUN_DOWN[i].t10 - RUN_DOWN[i - 1].t10);
            return (float) RUN_DOWN[i - 1].mv + f * (float) (RUN_DOWN[i].mv - RUN_DOWN[i - 1].mv);
        }
    }
    return (float) RUN_DOWN[n - 1].mv;
}

/* Feed one voltage on battery every 10 s for the given time. */
static int hold_on_battery(battery_soc_t *s, int64_t *now, int mv, int64_t for_us)
{
    battery_soc_input_t in = battery(mv);
    int pct = -1;
    for (int64_t end = *now + for_us; *now < end;) {
        *now += 10 * SEC;
        pct = battery_soc_update(s, &in, *now);
    }
    return pct;
}

static void test_curve(void)
{
    assert(battery_soc_from_mv(4200.0f) == 100.0f);
    assert(battery_soc_from_mv(4060.0f) == 100.0f);
    assert(battery_soc_from_mv(3990.0f) == 88.0f);
    assert(battery_soc_from_mv(3964.0f) == 80.0f);
    assert(battery_soc_from_mv(3689.0f) == 15.0f);
    assert(battery_soc_from_mv(3000.0f) == 0.0f);
    assert(battery_soc_from_mv(2500.0f) == 0.0f);
    assert(near(battery_soc_from_mv(3977.0f), 84.0f, 0.01f));
    float last = -1.0f;
    for (int mv = 2900; mv <= 4200; mv++) {
        const float pct = battery_soc_from_mv((float) mv);
        assert(pct >= last && pct >= 0.0f && pct <= 100.0f);
        last = pct;
    }
}

/* The day's run-down, sampled every 10 s with +-10 mV of jitter, as the
 * firmware would have seen it: the estimate must track runtime left. */
static void test_run_down_replay(void)
{
    battery_soc_t s = BATTERY_SOC_INIT;
    int64_t now = 1000 * SEC;
    /* Held on USB at the gauge's 88 % until the unplug. */
    battery_soc_input_t in = usb(88, false, 5);
    assert(battery_soc_update(&s, &in, now) == 88);
    now += 10 * SEC;

    int previous = 101, below15_at = -1, below6_at = -1, step = 0;
    float worst = 0.0f, t_min = 0.0f;
    for (float t10 = 5.0f; t10 <= 2278.0f; t10 += 10.0f / 6.0f, step++, now += 10 * SEC) {
        const int jitter = (step * 7919) % 21 - 10;
        in = battery((int) (run_down_mv(t10) + 0.5f) + jitter);
        const int pct = battery_soc_update(&s, &in, now);
        t_min = t10 / 10.0f;
        const float truth = 88.0f * (228.0f - t_min) / 228.0f;
        assert(pct >= 0 && pct <= 100);
        if (t_min < 3.4f) {
            assert(pct == 88); /* settling holds the value USB left */
        } else {
            assert(pct <= previous); /* then never rises during the run */
        }
        previous = pct;
        if (t_min >= 15.0f) {
            const float err = s.pct - truth;
            if (err > worst || -err > worst) {
                worst = err > 0.0f ? err : -err;
            }
        }
        if (below15_at < 0 && pct < 15) {
            below15_at = (int) t_min;
        }
        if (below6_at < 0 && pct <= 5) {
            below6_at = (int) t_min;
        }
    }
    /* The gauge was out by up to 33 points and warned 7 minutes ahead. */
    assert(worst <= 5.0f);
    assert(below15_at >= 228 - 45 && below15_at <= 228 - 30);
    assert(below6_at >= 228 - 16 && below6_at <= 228 - 8);
    assert(previous <= 2);
    printf("  run-down replay: worst error %.1f points; warning (under 15 %%) %d min "
           "and critical (5 %%) %d min before shutdown\n",
           (double) worst, 228 - below15_at, 228 - below6_at);
}

static void test_charging(void)
{
    battery_soc_t s = BATTERY_SOC_INIT;
    int64_t now = 5 * SEC;
    battery_soc_input_t in = usb(0, true, 2);
    assert(battery_soc_update(&s, &in, now) == 0); /* starts from the gauge */
    for (int i = 0; i < 360; i++) {               /* an hour at constant current */
        now += 10 * SEC;
        in.gauge_pct = 60;                         /* the gauge runs ahead: ignored */
        battery_soc_update(&s, &in, now);
    }
    assert(near(s.pct, 54.0f, 0.1f));
    in.phase = 3; /* constant voltage */
    for (int i = 0; i < 60; i++) {
        now += 10 * SEC;
        battery_soc_update(&s, &in, now);
    }
    assert(near(s.pct, 61.2f, 0.1f));
    in.phase = 1; /* pre-charge */
    for (int i = 0; i < 2; i++) {
        now += 30 * SEC;
        battery_soc_update(&s, &in, now);
    }
    assert(near(s.pct, 61.76f, 0.01f));
    in.phase = 0; /* trickle */
    now += 30 * SEC;
    battery_soc_update(&s, &in, now);
    assert(near(s.pct, 61.81f, 0.01f));
    /* Held by the charge limit: no charge goes in, nothing changes. */
    in = usb(70, false, 5);
    now += 30 * SEC;
    assert(battery_soc_update(&s, &in, now) == 62);
    /* Charging never reaches 100 % on its own count... */
    in = usb(70, true, 2);
    for (int i = 0; i < 400; i++) {
        now += 10 * SEC;
        battery_soc_update(&s, &in, now);
    }
    assert(battery_soc_update(&s, &in, now) == 99);
    /* ...the charger calls it, after a minute of reporting done. */
    in.charging = false;
    in.done = true;
    in.phase = 4;
    now += 10 * SEC;
    assert(battery_soc_update(&s, &in, now) == 99);
    now += 50 * SEC;
    assert(battery_soc_update(&s, &in, now) == 99);
    now += 10 * SEC;
    assert(battery_soc_update(&s, &in, now) == 100);
    /* Leaving the done state keeps 100 % until charge is used. */
    in.done = false;
    now += 10 * SEC;
    assert(battery_soc_update(&s, &in, now) == 100);
}

static void test_carry_across_usb(void)
{
    battery_soc_t s = BATTERY_SOC_INIT;
    int64_t now = 5 * SEC;
    battery_soc_input_t in = battery(3845);
    assert(battery_soc_update(&s, &in, now) == 50);
    /* Plugged in: the gauge says 75, the estimate keeps its 50. */
    in = usb(75, false, 5);
    now += 10 * SEC;
    assert(battery_soc_update(&s, &in, now) == 50);
    /* Ten minutes at constant current add 9 points. */
    in = usb(75, true, 2);
    for (int i = 0; i < 60; i++) {
        now += 10 * SEC;
        battery_soc_update(&s, &in, now);
    }
    assert(battery_soc_update(&s, &in, now) == 59);
    /* Unplugged again: the run holds 59 while it averages, then reads the
     * loaded cell afresh. */
    in = battery(3990);
    now += 10 * SEC;
    assert(battery_soc_update(&s, &in, now) == 59);
    assert(hold_on_battery(&s, &now, 3990, 170 * SEC) == 59);
    assert(hold_on_battery(&s, &now, 3990, 10 * SEC) == 88);
    /* Settled, a recovering voltage never raises it. */
    assert(hold_on_battery(&s, &now, 3950, 20 * MIN) == 76);
    assert(hold_on_battery(&s, &now, 4050, 10 * MIN) == 76);
}

/* Unplugs shorter than the settling window change nothing, so the charge
 * limit cannot start a new charge after a power blip. */
static void test_short_unplug(void)
{
    battery_soc_t s = BATTERY_SOC_INIT;
    int64_t now = 5 * SEC;
    battery_soc_input_t in = usb(80, false, 5);
    assert(battery_soc_update(&s, &in, now) == 80);
    for (int blip = 0; blip < 3; blip++) {
        assert(hold_on_battery(&s, &now, 3700, 150 * SEC) == 80);
        now += 10 * SEC;
        assert(battery_soc_update(&s, &in, now) == 80);
    }
}

/* With nothing to hold (a start on battery), the run shows the average so far. */
static void test_free_start(void)
{
    battery_soc_t s = BATTERY_SOC_INIT;
    int64_t now = 5 * SEC;
    battery_soc_input_t in = battery(3964);
    assert(battery_soc_update(&s, &in, now) == 80);
    in = battery(3990);
    now += 10 * SEC;
    assert(battery_soc_update(&s, &in, now) == 84); /* mean 3977 */
    assert(hold_on_battery(&s, &now, 3990, 3 * MIN) >= 86);
}

static void test_unknown_and_removal(void)
{
    battery_soc_t s = BATTERY_SOC_INIT;
    int64_t now = 5 * SEC;
    battery_soc_input_t in = usb(-1, true, 2);
    assert(battery_soc_update(&s, &in, now) == -1); /* no history, no gauge */
    now += 10 * SEC;
    assert(battery_soc_update(&s, &in, now) == -1); /* nothing to count from */
    in.gauge_pct = 40;
    now += 10 * SEC;
    assert(battery_soc_update(&s, &in, now) == 40);
    in.present = false;
    now += 10 * SEC;
    assert(battery_soc_update(&s, &in, now) == -1);
    in = usb(20, false, 5);
    now += 10 * SEC;
    assert(battery_soc_update(&s, &in, now) == 20); /* a new battery starts over */
    /* Unreadable cell voltages on battery keep the estimate, and the run's
     * calibration may raise it. */
    in = battery(3845);
    now += 10 * SEC;
    assert(battery_soc_update(&s, &in, now) == 20);
    in = battery(-1);
    now += 10 * SEC;
    assert(battery_soc_update(&s, &in, now) == 20);
    in = battery(5000);
    now += 10 * SEC;
    assert(battery_soc_update(&s, &in, now) == 20);
    assert(hold_on_battery(&s, &now, 3845, 3 * MIN) == 50);
    in = battery(-1);
    now += 10 * SEC;
    assert(battery_soc_update(&s, &in, now) == 50);
    /* No voltage at the start of a run: unknown until one arrives. */
    battery_soc_t fresh = BATTERY_SOC_INIT;
    in = battery(-1);
    assert(battery_soc_update(&fresh, &in, now) == -1);
}

static void test_gaps_and_glitches(void)
{
    battery_soc_t s = BATTERY_SOC_INIT;
    int64_t now = 5 * SEC;
    battery_soc_input_t in = usb(30, true, 2);
    assert(battery_soc_update(&s, &in, now) == 30);
    now += 10 * MIN; /* a stalled task counts at most 30 s */
    battery_soc_update(&s, &in, now);
    assert(near(s.pct, 30.45f, 0.01f));
    now -= 5 * SEC; /* a clock that steps back counts nothing */
    battery_soc_update(&s, &in, now);
    assert(near(s.pct, 30.45f, 0.01f));

    /* On battery, once settled, a one-sample 150 mV sag barely moves the
     * estimate... */
    assert(hold_on_battery(&s, &now, 3850, 4 * MIN) == 52);
    const float steady = s.pct;
    in = battery(3700);
    now += 10 * SEC;
    battery_soc_update(&s, &in, now);
    assert(steady - s.pct <= BATTERY_SOC_MAX_DROP_PER_MIN / 6.0f + 0.001f);
    /* ...and a sustained one lowers it no faster than 1 %/min. */
    const float before = s.pct;
    for (int i = 0; i < 30; i++) {
        now += 10 * SEC;
        battery_soc_update(&s, &in, now);
    }
    assert(before - s.pct <= 5.0f + 0.001f && before - s.pct > 4.9f);
}

/* 2026-12-21: 27 ten-second samples, with the display bright then dimmed.
 * The old three-minute calibration crossed the 70% restart threshold. */
static void test_replug_under_load(void)
{
    const int mv[] = {
        3839, 3855, 3832, 3877, 3860, 3863, 3877, 3874, 3858,
        3875, 3855, 3874, 3852, 3866, 3872, 3871, 3854, 3872,
        3852, 3852, 3852, 3869, 3849, 3864, 3856, 3848, 3867,
    };
    battery_soc_t s = BATTERY_SOC_INIT;
    int64_t now = 0;
    battery_soc_input_t in = usb(77, false, 5);
    assert(battery_soc_update(&s, &in, now) == 77);
    for (size_t i = 0; i < sizeof(mv) / sizeof(mv[0]); ++i) {
        int pct = hold_on_battery(&s, &now, mv[i], 10 * SEC);
        assert(charge_limit_decide(80, true, pct, false, mv[i], false) == CHARGE_LIMIT_KEEP);
    }
    now += 10 * SEC;
    assert(battery_soc_update(&s, &in, now) == 73);
    /* A longer run still reaches the restart threshold. */
    assert(hold_on_battery(&s, &now, 3860, 8 * MIN) <= 70);
    /* A genuinely low cell overrides a stale USB estimate immediately
     * after settling, even if the prior estimate was high. */
    now += 10 * SEC;
    battery_soc_update(&s, &in, now);
    assert(hold_on_battery(&s, &now, 3625, 190 * SEC) == 10);
}

int main(void)
{
    test_curve();
    test_run_down_replay();
    test_charging();
    test_carry_across_usb();
    test_short_unplug();
    test_replug_under_load();
    test_free_start();
    test_unknown_and_removal();
    test_gaps_and_glitches();
    return EXIT_SUCCESS;
}
