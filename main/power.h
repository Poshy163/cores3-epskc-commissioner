/*
 * Battery and power state from the CoreS3's AXP2101 PMIC, plus the S3's own
 * die temperature.
 *
 * What the AXP2101 cannot do: measure current. Its ADC has VBAT, VBUS, VSYS,
 * a thermistor input and die temperature -- no battery-current channel (the
 * older AXP192 had one). So there is no live mW figure; the closest honest
 * substitute is the discharge rate derived from the charge estimate over
 * time, below.
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "esp_err.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    int  percent;    /* 0-100: share of on-battery runtime left, from the
                      * power task's estimate (battery_soc.h); -1 if no
                      * battery or no estimate yet */
    int  batt_mv;    /* VBAT rail in mV, -1 if unreadable; valid even when
                      * the present bit is clear, which is what tells a truly
                      * absent battery from a mis-detected one */
    int  vbus_mv;    /* USB input voltage, -1 if absent or unreadable */
    int  vsys_mv;    /* system rail, -1 if unreadable */
    int  pmic_temp_c;/* PMIC die temperature, INT32_MIN if unreadable */
    bool present;    /* battery detected by the PMIC */
    bool percent_estimated; /* percent is a one-off reading of the voltage
                             * curve because the gauge restarted (battery
                             * switched out and back in) and still reports
                             * 0 %; only a synchronous read before the power
                             * task's first sample returns one */
    bool charging;
    bool full;       /* charger reports charge-done */
    bool vbus;       /* 5V input (USB) present */
    bool charge_held;/* cell charging switched off: the charge limit is
                      * holding the battery (charge_limit.h) */
    const char *charge_detail;  /* "pre-charge", "constant current", ... */
    uint8_t raw_st1; /* reg 0x00, for diagnosing detection issues */
    uint8_t raw_st2; /* reg 0x01 */
} power_status_t;

/* Start once from app_main after Wi-Fi starts. Takes the first sample before
 * returning; subsequent samples are independent of display and Matter startup. */
esp_err_t power_sampling_start(void);
void power_set_screen_percent(unsigned percent);
/* Latest PMIC sample. Returns an error for a failed/missing/stale reading.
 * Optional die temperature is NAN when unavailable. No peripheral I/O. */
esp_err_t power_cached(power_status_t *out, float *esp_temp_c);
/* Lowest free stack of the sampling task so far, in bytes; 0 before it runs. */
size_t power_task_stack_free(void);

/* Synchronous USB diagnostics, available after power_sampling_start(). */
esp_err_t power_read(power_status_t *out);
/* One raw AXP2101 register, for the console's charger dump. */
esp_err_t power_read_register(uint8_t reg, uint8_t *value);

/*
 * Battery care (charge_limit.h). 0 charges to full, as the PMIC does on its
 * own; otherwise charging stops at `percent` and resumes CHARGE_LIMIT_BAND
 * points lower. Set before power_sampling_start(); a change applies at the
 * next sample, within ten seconds.
 */
void power_set_charge_limit(int percent);
int power_charge_limit(void);

/* ESP32-S3 internal temperature sensor. False if it could not be installed. */
bool power_esp_temp(float *celsius);

/*
 * Discharge-rate tracking. Feed every telemetry poll (at least once/minute);
 * storage is rate-limited to once per minute. Pass
 * on_battery=false (USB present) to reset the history, since charging makes
 * the numbers meaningless. power_discharge_rate() reports false until there
 * is at least ten minutes of continuous battery history and a two-point
 * drop. Gaps, invalid samples and upward corrections reset it.
 */
void power_note_sample(int percent, bool on_battery);
bool power_discharge_rate(float *pct_per_hour, int *minutes_left);

#ifdef __cplusplus
}
#endif
