#!/usr/bin/env python3
"""Host regression checks for UI/QR/power/settings changes.

Runs without ESP-IDF. It compiles real settings.c and power_read logic against
NVS and PMIC stubs. QR cancellation/rendering remains a device test.
"""
from __future__ import annotations

import argparse
import pathlib
import shutil
import subprocess
import tempfile


ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_actual_power(cc: list[str]) -> None:
    source = (ROOT / 'main/power.c').read_text()
    start = source.index('static const char *charge_detail_str(')
    end = source.index('/* ---------------- ESP32-S3 die temperature', start)
    constants = '\n'.join(line for line in source.splitlines()
                          if line.startswith('#define AXP2101_'))
    with tempfile.TemporaryDirectory(prefix='power-test-') as temp:
        temp_path = pathlib.Path(temp)
        (temp_path / 'esp_err.h').write_text('#pragma once\ntypedef int esp_err_t;\n#define ESP_OK 0\n#define ESP_FAIL -1\n#define ESP_ERR_INVALID_ARG 0x102\n')
        test = temp_path / 'test.c'
        test.write_text('''#include <assert.h>
#include <limits.h>
#include <stddef.h>
#include <string.h>
#include "power.h"
#include "battery_soc.h"
''' + constants + '''
static int failed_reg = -1, soc = 100, adc = 4118, reads, st1 = 0x28, st2 = 4, chg_ctrl = 0x0e;
static esp_err_t ensure_init(void) { return ESP_OK; }
static esp_err_t reg_read(uint8_t reg, uint8_t *out) {
    reads++;
    if (reg == failed_reg) return ESP_FAIL;
    *out = reg == AXP2101_REG_STATUS1 ? st1 : reg == AXP2101_REG_STATUS2 ? st2 :
           reg == AXP2101_REG_CHG_CTRL ? chg_ctrl : soc;
    return ESP_OK;
}
static int read_adc(uint8_t reg, int bits) { (void)reg; (void)bits; return adc; }
''' + source[start:end] + '''
#define power_read read_pmic
int main(void) {
    power_status_t out;
    assert(power_read(NULL) == ESP_ERR_INVALID_ARG && reads == 0);
    failed_reg = AXP2101_REG_STATUS2;
    assert(power_read(&out) == ESP_FAIL);
    assert(strcmp(out.charge_detail, "unknown") == 0 && out.percent == -1);
    failed_reg = AXP2101_REG_STATUS1; reads = 0;
    assert(power_read(&out) == ESP_FAIL && reads == 1);
    failed_reg = -1;
    assert(power_read(&out) == ESP_OK && out.full && out.present && out.vbus);
    assert(out.vbus_mv == adc);
    assert(out.percent == 100 && !out.percent_estimated);
    soc = 0;
    assert(power_read(&out) == ESP_OK && out.percent == -1 && !out.percent_estimated);
    st2 = 0x22; // charging voltage must never become an open-circuit SOC
    assert(power_read(&out) == ESP_OK && out.percent == -1 && out.charging);
    st1 = 8; st2 = 4; // stale charge-done phase after unplugging
    assert(power_read(&out) == ESP_OK && out.percent_estimated);
    assert(out.percent > 0 && out.percent <= 100);
    assert(!out.full && !out.charging && strcmp(out.charge_detail, "discharging") == 0);
    assert(out.vbus_mv == -1);
    adc = 3400;
    assert(power_read(&out) == ESP_OK && out.percent == 0 && !out.percent_estimated);
    soc = 255; adc = 0;
    assert(power_read(&out) == ESP_OK && out.percent == -1);
    adc = 5000;
    assert(power_read(&out) == ESP_OK && out.percent == -1);
    st1 = 0x20; soc = 100;
    assert(power_read(&out) == ESP_OK && out.percent == -1 && !out.full);
    st1 = 8; soc = 0;
    adc = -1;
    assert(power_read(&out) == ESP_OK && out.percent == -1);
    assert(out.pmic_temp_c == INT_MIN);
    // Cell charging switched off by the charge limit.
    st1 = 0x28; st2 = 0x05; soc = 80; adc = 3990; chg_ctrl = 0x0c;
    assert(power_read(&out) == ESP_OK && out.charge_held && !out.charging && !out.full);
    assert(strcmp(out.charge_detail, "on hold") == 0 && out.percent == 80);
    st1 = 8; // unplugged while held: the hold stays for the next replug
    assert(power_read(&out) == ESP_OK && out.charge_held);
    assert(strcmp(out.charge_detail, "discharging") == 0);
    st1 = 0x20; // no battery is never reported as held
    assert(power_read(&out) == ESP_OK && !out.charge_held);
    st1 = 0x28; failed_reg = AXP2101_REG_CHG_CTRL; // label only: still a good sample
    assert(power_read(&out) == ESP_OK && !out.charge_held && out.percent == 80);
    failed_reg = -1; chg_ctrl = 0x0e;
    assert(power_read(&out) == ESP_OK && !out.charge_held);
    assert(strcmp(out.charge_detail, "not charging") == 0);
    return 0;
}
''')
        exe = temp_path / 'test.exe'
        subprocess.run([*cc, '-std=c11', '-Wall', '-Wextra', '-Werror',
                        '-I', str(temp_path), '-I', str(ROOT / 'main'),
                        str(test), '-o', str(exe)], check=True)
        subprocess.run([str(exe)], check=True)
    print('PASS actual PMIC read errors, unknown telemetry and gauge fallback')


def test_headless_sampling(cc: list[str]) -> None:
    source = (ROOT / 'main/power.c').read_text()
    start = source.index('static StaticSemaphore_t s_pmic_mutex_storage')
    end = source.index('/* ---------------- discharge rate', start)
    with tempfile.TemporaryDirectory(prefix='power-sampling-') as temp:
        path = pathlib.Path(temp)
        (path / 'esp_err.h').write_text(
            '#pragma once\ntypedef int esp_err_t;\n'
            'enum { ESP_OK, ESP_ERR_INVALID_ARG, ESP_ERR_INVALID_STATE, ESP_ERR_TIMEOUT, ESP_ERR_NO_MEM };\n')
        test = path / 'test.c'
        test.write_text('''
#include <assert.h>
#include <math.h>
#include <setjmp.h>
#include <stddef.h>
#include <stdatomic.h>
#include "power.h"
#include "battery_soc.h"
#include "charge_limit.h"
typedef int StaticSemaphore_t, *SemaphoreHandle_t, portMUX_TYPE, StaticTask_t;
typedef uint32_t TickType_t, StackType_t;
#define portMUX_INITIALIZER_UNLOCKED 0
#define portENTER_CRITICAL(p) ((void)(p))
#define portEXIT_CRITICAL(p) ((void)(p))
#define portMAX_DELAY 1000
#define pdMS_TO_TICKS(n) (n)
static int mutex_held, logs, reports, profiles, discharge, delays, temp_ok;
static unsigned screen;
static bool external, on_battery;
static esp_err_t result;
static int64_t now=1000;
static power_status_t input;
static jmp_buf stop_worker;
static void (*worker)(void *);
static SemaphoreHandle_t xSemaphoreCreateMutexStatic(StaticSemaphore_t *m) { return m; }
static void xSemaphoreTake(SemaphoreHandle_t m,int wait) { assert(m && wait && !mutex_held++); }
static void xSemaphoreGive(SemaphoreHandle_t m) { assert(m && mutex_held--==1); }
static esp_err_t read_pmic(power_status_t *out) { assert(mutex_held); *out=input; return result; }
bool power_esp_temp(float *out) { if(temp_ok) *out=35; return temp_ok; }
static int64_t esp_timer_get_time(void) { return now; }
static void power_log_note(const power_status_t *p,esp_err_t r,unsigned s) {
    assert(p && r==result); ++logs; screen=s;
}
static void matter_note_power(const power_status_t *p,esp_err_t r) { assert(p && r==result); ++reports; }
void power_note_sample(int pct,bool battery) { discharge=pct; on_battery=battery; }
static void app_wifi_set_power_profile(bool usb) { ++profiles; external=usb; }
static int applied;
static int limit = 80;
int power_charge_limit(void) { return limit; }
static void apply_charge_limit(power_status_t *p) {
    assert(p && mutex_held); ++applied;
    charge_limit_action_t a = charge_limit_decide(limit, p->present, p->percent,
                                                  p->percent_estimated, p->batt_mv, p->full);
    if (a == CHARGE_LIMIT_HOLD) { p->charge_held = true; p->charging = false; }
    if (a == CHARGE_LIMIT_CHARGE) p->charge_held = false;
}
static esp_err_t ensure_init(void) { assert(mutex_held); return ESP_OK; }
static uint8_t buffer[4];
static int restores;
#define ESP_LOGI(tag, ...) (++restores)
static int writes, fail_write, fail_read;
static esp_err_t reg_read(uint8_t reg, uint8_t *v) {
    assert(mutex_held);
    if (reg == fail_read) return ESP_ERR_TIMEOUT;
    *v = reg >= 4 && reg <= 7 ? buffer[reg-4] : reg;
    return ESP_OK;
}
static esp_err_t reg_write(uint8_t reg, uint8_t v) {
    assert(mutex_held && reg >= 4 && reg <= 7);
    if (reg == fail_write) return ESP_ERR_TIMEOUT;
    ++writes; buffer[reg-4]=v; return ESP_OK;
}
static TickType_t xTaskGetTickCount(void) { return 0; }
static void xTaskDelayUntil(TickType_t *next,TickType_t interval) {
    assert(next && interval==10000);
    if(delays++) longjmp(stop_worker,1);
    now+=interval*1000;
}
typedef void *TaskHandle_t;
#define DRAM_ATTR
static void *xTaskCreateStatic(void (*fn)(void *), const char *name, size_t bytes,
                               void *arg,int priority,StackType_t *stack,StaticTask_t *tcb) {
    assert(name && bytes>=2048 && !arg && priority && stack && tcb); worker=fn; return tcb;
}
static unsigned uxTaskGetStackHighWaterMark(TaskHandle_t task) { assert(task); return 1234; }
''' + source[start:end] + '''
static void tick(void) {
    delays=0;
    if(!setjmp(stop_worker)) worker(NULL);
}
static void restart(void) {
    s_soc=(battery_soc_t)BATTERY_SOC_INIT;
    s_saved_hold=-1;
    atomic_store(&s_soc_percent,-1);
    sample_power(true);
}
static void reach_limit(void) {
    input=(power_status_t){.present=true,.vbus=true,.charging=true,.percent=89,
                           .batt_mv=4134,.raw_st2=0x32};
    s_soc.pct=79.4f; tick();
    assert(s_sample.percent==80 && s_sample.charge_held);
    input.charge_held=true; input.charging=false; input.batt_mv=4041; input.raw_st2=0x15;
}
int main(void) {
    power_status_t out; float temperature; uint8_t reg;
    assert(power_cached(&out,NULL)==ESP_ERR_INVALID_STATE);
    assert(power_task_stack_free()==0);
    assert(power_read_register(0x18,&reg)==ESP_ERR_INVALID_STATE);
    result=ESP_ERR_TIMEOUT;
    assert(power_sampling_start()==ESP_OK && worker && power_task_stack_free()==1234);
    assert(logs==1 && reports==1 && screen==0 && external && profiles==1);
    assert(applied==0); // a failed read never drives the charger
    assert(power_read_register(0x18,NULL)==ESP_ERR_INVALID_ARG);
    assert(power_read_register(0x18,&reg)==ESP_OK && reg==0x18 && !mutex_held);
    assert(power_cached(&out,NULL)==ESP_ERR_TIMEOUT && discharge==-1);
    result=ESP_OK; input.present=true; input.percent=81; temp_ok=1; tick();
    assert(logs==2 && reports==2 && screen==0 && !external && profiles==2 && applied==1);
    assert(power_cached(&out,&temperature)==ESP_OK && out.percent==81 && temperature==35);
    assert(on_battery && discharge==81);
    power_set_screen_percent(20); input.vbus=true; temp_ok=0; tick();
    assert(screen==20 && external && !on_battery);
    assert(power_cached(&out,&temperature)==ESP_OK && isnan(temperature));
    now+=30000001; assert(power_cached(&out,NULL)==ESP_ERR_TIMEOUT);
    result=ESP_ERR_INVALID_STATE; tick();
    assert(profiles==3 && external && discharge==-1 && !on_battery);
    assert(logs==4 && reports==4 && power_cached(&out,NULL)==result && !mutex_held);
    // On battery the run holds what USB left (81) while it settles, whatever
    // the gauge says, then every reader gets the runtime estimate.
    result=ESP_OK; input.vbus=false; input.batt_mv=3845; input.percent=90; tick();
    assert(power_cached(&out,NULL)==ESP_OK && out.percent==81 && discharge==81 && on_battery);
    for(int i=0;i<18;i++) tick();
    // Three minutes of settling allow a three-point drop at most.
    assert(power_cached(&out,NULL)==ESP_OK && out.percent==78 && discharge==78);
    assert(power_read(&out)==ESP_OK && out.percent==78 && !out.percent_estimated);
    // Plugged back in and charging: the estimate carries over, no jump to the gauge.
    input.vbus=true; input.charging=true; input.raw_st2=0x22; tick();
    assert(power_cached(&out,NULL)==ESP_OK && out.percent==78 && !on_battery);

    // Replay the real 80% hold with an 89% gauge. A restart preserves the
    // runtime estimate for all readers without rewriting an unchanged record.
    reach_limit();
    int saved_writes=writes;
    tick(); restart(); tick();
    assert(restores==1);
    assert(s_sample.percent==80 && s_sample.charge_held && writes==saved_writes);
    assert(power_read(&out)==ESP_OK && out.percent==80);
    input.percent=88; restart(); assert(s_sample.percent==80 && restores==2);
    // A hold above the configured limit must not be clamped to that limit.
    input.percent=95; restart(); assert(s_sample.percent==95 && restores==2);
    // Changed battery, missing data, torn update and register errors.
    reach_limit(); buffer[3]^=1; restart(); assert(s_sample.percent==89);
    reach_limit(); fail_read=5; restart(); assert(s_sample.percent==89); fail_read=0;
    fail_write=6; reach_limit(); assert(buffer[0]==0);
    fail_write=0; tick(); restart(); assert(s_sample.percent==80);
    input.vbus=false; tick(); assert(buffer[0]==0);
    input.vbus=true; restart(); assert(s_sample.percent==89);
    reach_limit(); input.present=false; tick(); assert(buffer[0]==0);
    input.present=true; restart(); assert(s_sample.percent==89);
    reach_limit(); input.batt_mv=3700; restart(); assert(s_sample.percent==89);
    reach_limit(); input.charge_held=false; input.charging=true; restart();
    assert(s_sample.percent==89);
    reach_limit(); limit=0; restart(); assert(!s_sample.charge_held && buffer[0]==0);
    limit=80; reach_limit(); input.percent=69; restart();
    assert(s_sample.percent==69 && !s_sample.charge_held);
    return 0;
}
''')
        exe = path / 'test.exe'
        subprocess.run([*cc, '-std=c11', '-Wall', '-Wextra', '-Werror',
                        '-I', str(path), '-I', str(ROOT / 'main'), str(test), '-o', str(exe)], check=True)
        subprocess.run([str(exe)], check=True)
    print('PASS headless polling, cached UI data, USB hold across restarts and failed I/O')


def test_charge_limit_apply(cc: list[str]) -> None:
    source = (ROOT / 'main/power.c').read_text()
    start = source.index('/* ---------------- charge limit')
    end = source.index('/* ---------------- display-independent telemetry', start)
    constants = '\n'.join(line for line in source.splitlines()
                          if line.startswith('#define AXP2101_'))
    with tempfile.TemporaryDirectory(prefix='charge-limit-test-') as temp:
        path = pathlib.Path(temp)
        (path / 'esp_err.h').write_text('#pragma once\ntypedef int esp_err_t;\n#define ESP_OK 0\n#define ESP_FAIL -1\n')
        test = path / 'test.c'
        test.write_text('''#include <assert.h>
#include <stdatomic.h>
#include <string.h>
#include "power.h"
#include "charge_limit.h"
''' + constants + '''
static const char *TAG = "power";
static int logs, writes, fail_read, fail_write;
static uint8_t ctrl = 0x0e; // watchdog off, cell and button-cell charging on, bit 3 set
#define ESP_LOGI(tag, ...) ((void)(tag), ++logs)
#define ESP_LOGW(tag, ...) ((void)(tag), ++logs)
static esp_err_t reg_read(uint8_t reg, uint8_t *v) {
    assert(reg == AXP2101_REG_CHG_CTRL);
    if (fail_read) return ESP_FAIL;
    *v = ctrl; return ESP_OK;
}
static esp_err_t reg_write(uint8_t reg, uint8_t v) {
    assert(reg == AXP2101_REG_CHG_CTRL); ++writes;
    if (fail_write) return ESP_FAIL;
    ctrl = v; return ESP_OK;
}
static const char *charge_detail_str(uint8_t st2) { return st2 == 5 ? "not charging" : "other"; }
''' + source[start:end] + '''
static power_status_t reading(int percent, bool held, bool usb) {
    power_status_t ps = {0};
    ps.present = true; ps.vbus = usb; ps.percent = percent; ps.batt_mv = 4000;
    ps.charge_held = held; ps.charging = usb && !held; ps.raw_st2 = held ? 5 : 0x22;
    ps.charge_detail = !usb ? "discharging" : held ? "on hold" : "constant current";
    return ps;
}
int main(void) {
    power_status_t ps;
    // Off until main applies the saved setting; an enabled charger is left alone.
    assert(power_charge_limit() == 0);
    ps = reading(100, false, true); apply_charge_limit(&ps);
    assert(writes == 0 && ctrl == 0x0e && !ps.charge_held && ps.charging);
    // Reaching the limit clears only the cell charge-enable bit.
    power_set_charge_limit(80); assert(power_charge_limit() == 80);
    ps = reading(80, false, true); apply_charge_limit(&ps);
    assert(writes == 1 && ctrl == 0x0c && ps.charge_held && !ps.charging && logs == 1);
    assert(strcmp(ps.charge_detail, "on hold") == 0);
    // Held already, inside the band, or charging inside the band: no I2C writes.
    ps = reading(95, true, true); apply_charge_limit(&ps);
    ps = reading(71, true, true); apply_charge_limit(&ps);
    ps = reading(75, false, true); apply_charge_limit(&ps);
    assert(writes == 1 && logs == 1 && ps.charging);
    // At the resume point charging comes back with the other bits untouched.
    ps = reading(70, true, true); apply_charge_limit(&ps);
    assert(writes == 2 && ctrl == 0x0e && !ps.charge_held);
    assert(strcmp(ps.charge_detail, "not charging") == 0);
    // On battery the decision is made too, ready for the next replug.
    ps = reading(85, false, false); apply_charge_limit(&ps);
    assert(writes == 3 && ctrl == 0x0c && ps.charge_held);
    assert(strcmp(ps.charge_detail, "discharging") == 0);
    // A failed write leaves the register and the sample as they were.
    power_set_charge_limit(0); fail_write = 1;
    ps = reading(90, true, true); apply_charge_limit(&ps);
    assert(writes == 4 && ctrl == 0x0c && ps.charge_held);
    // A failed read writes nothing.
    fail_write = 0; fail_read = 1;
    ps = reading(90, true, true); apply_charge_limit(&ps);
    assert(writes == 4 && ps.charge_held);
    // Turning the limit off resumes charging.
    fail_read = 0;
    ps = reading(90, true, true); apply_charge_limit(&ps);
    assert(writes == 5 && ctrl == 0x0e && !ps.charge_held);
    // A register that already matches is not rewritten.
    power_set_charge_limit(80); ctrl = 0x0c;
    ps = reading(90, false, true); apply_charge_limit(&ps);
    assert(writes == 5 && ps.charge_held);
    // No battery: nothing to hold, even far above the limit.
    ctrl = 0x0e; ps = reading(100, false, true); ps.present = false;
    apply_charge_limit(&ps);
    assert(writes == 5 && ctrl == 0x0e && !ps.charge_held);
    return 0;
}
''')
        exe = path / 'test.exe'
        subprocess.run([*cc, '-std=c11', '-Wall', '-Wextra', '-Werror',
                        '-I', str(path), '-I', str(ROOT / 'main'), str(test), '-o', str(exe)], check=True)
        subprocess.run([str(exe)], check=True)
    print('PASS actual charge-limit register writes, hysteresis and failed I2C')


def test_discharge_history(cc: list[str]) -> None:
    source = (ROOT / 'main/power.c').read_text()
    source = source[source.index('#define HIST_N'):]
    with tempfile.TemporaryDirectory(prefix='discharge-test-') as temp:
        test = pathlib.Path(temp) / 'test.c'
        test.write_text('''#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#define portMUX_TYPE int
#define portMUX_INITIALIZER_UNLOCKED 0
#define portENTER_CRITICAL(p) ((void)(p))
#define portEXIT_CRITICAL(p) ((void)(p))
static int64_t now;
static int64_t esp_timer_get_time(void) { return now; }
''' + source + '''
static void run(int start, int drop) {
    power_note_sample(-1, false);
    for (int i = 0; i <= 10; ++i) {
        now += 60000000;
        power_note_sample(start - (i * drop / 10), true);
    }
}
int main(void) {
    float rate; int mins;
    run(80, 1);
    assert(!power_discharge_rate(&rate, &mins));
    run(80, 2);
    assert(power_discharge_rate(&rate, &mins));
    assert(rate > 11.99f && rate < 12.01f && mins == 390);
    power_note_sample(78, false); // USB seen between minute samples
    assert(!power_discharge_rate(&rate, &mins));
    run(80, 2); power_note_sample(-1, true);
    assert(!power_discharge_rate(&rate, &mins));
    run(80, 2); now += 90000001;
    assert(!power_discharge_rate(&rate, &mins));
    power_note_sample(77, true);
    assert(!power_discharge_rate(&rate, &mins));
    run(80, 2); power_note_sample(79, true); // gauge correction
    assert(!power_discharge_rate(&rate, &mins));
    power_note_sample(-1, false);
    for (int i = 0; i < 80; ++i) {
        now += 1000000; power_note_sample(70, true);
    }
    assert(s_hist_n == 2); // frequent polls do not shorten the window
    run(80, 2);
    for (int i = 0; i < 20; ++i) {
        now += 60000000; power_note_sample(77 - i, true);
    }
    assert(power_discharge_rate(&rate, &mins));
    assert(rate > 59.99f && rate < 60.01f && mins == 58);
    return 0;
}
''')
        exe = pathlib.Path(temp) / 'test.exe'
        subprocess.run([*cc, '-std=c11', '-Wall', '-Wextra', '-Werror', str(test), '-o', str(exe)], check=True)
        subprocess.run([str(exe)], check=True)
    print('PASS actual discharge history continuity, quantisation, stale data and wraparound')


def test_power_io(cc: list[str]) -> None:
    source = (ROOT / 'main/power.c').read_text()
    source = source[source.index('static const char *TAG'):source.index('static const char *charge_detail_str')]
    with tempfile.TemporaryDirectory(prefix='power-io-test-') as temp:
        test = pathlib.Path(temp) / 'test.c'
        test.write_text('''#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>
#define ESP_OK 0
#define ESP_FAIL -1
#define I2C_ADDR_BIT_LEN_7 7
#define ESP_LOGW(tag, ...) ((void)(tag))
typedef int esp_err_t;
typedef void *i2c_master_dev_handle_t;
typedef struct { int dev_addr_length, device_address, scl_speed_hz; } i2c_device_config_t;
static uint8_t registers[256];
static int adds, fail_read, fail_write, read_length;
static esp_err_t bsp_i2c_init(void) { return ESP_OK; }
static void *bsp_i2c_get_handle(void) { return (void *)1; }
static esp_err_t i2c_master_bus_add_device(void *bus, const i2c_device_config_t *cfg, void **out) {
    (void)bus; (void)cfg; ++adds; *out = (void *)2; return ESP_OK;
}
static esp_err_t i2c_master_transmit_receive(void *dev, const uint8_t *reg, size_t tx,
                                           uint8_t *out, size_t rx, int timeout) {
    (void)dev; (void)timeout; assert(tx == 1); read_length = (int)rx;
    if (fail_read) return ESP_FAIL;
    for (size_t i = 0; i < rx; ++i) out[i] = registers[*reg + i];
    return ESP_OK;
}
static esp_err_t i2c_master_transmit(void *dev, const uint8_t *data, size_t len, int timeout) {
    (void)dev; (void)timeout; assert(len == 2);
    if (fail_write) return ESP_FAIL;
    registers[data[0]] = data[1]; return ESP_OK;
}
''' + source + '''
int main(void) {
    registers[0x30] = 0x82; // preserve unrelated ADC bits
    fail_read = 1;
    assert(ensure_init() == ESP_FAIL && adds == 1 && !s_adc_ready);
    fail_read = 0; fail_write = 1;
    assert(ensure_init() == ESP_FAIL && adds == 1 && !s_adc_ready);
    fail_write = 0;
    assert(ensure_init() == ESP_OK && adds == 1 && s_adc_ready);
    assert(registers[0x30] == 0x9f);
    registers[0x34] = 0xf0; registers[0x35] = 0x15;
    assert(read_adc(0x34, 5) == 4117 && read_length == 2);
    fail_read = 1;
    assert(read_adc(0x34, 5) == -1);
    return 0;
}
''')
        exe = pathlib.Path(temp) / 'test.exe'
        subprocess.run([*cc, '-std=c11', '-Wall', '-Wextra', '-Werror', str(test), '-o', str(exe)], check=True)
        subprocess.run([str(exe)], check=True)
    print('PASS actual ADC burst reads and failed setup retry without duplicate device')


def test_actual_settings(cc: list[str]) -> None:
    with tempfile.TemporaryDirectory(prefix="ui-power-settings-") as temp:
        temp_path = pathlib.Path(temp)
        (temp_path / "esp_err.h").write_text("""#pragma once
typedef int esp_err_t;
#define ESP_OK 0
#define ESP_FAIL -1
#define ESP_ERR_INVALID_ARG 0x102
#define ESP_ERR_INVALID_SIZE 0x103
#define ESP_ERR_NVS_NOT_FOUND 0x1102
static inline const char *esp_err_to_name(esp_err_t e) { return e ? "ERR" : "OK"; }
""")
        (temp_path / "esp_log.h").write_text("#pragma once\n#define ESP_LOGW(tag, fmt, ...) do { (void)(tag); } while (0)\n")
        (temp_path / "nvs.h").write_text("""#pragma once
#include <stddef.h>
#include <stdint.h>
#include "esp_err.h"
typedef int nvs_handle_t;
#define NVS_READONLY 0
#define NVS_READWRITE 1
esp_err_t nvs_open(const char *, int, nvs_handle_t *);
esp_err_t nvs_get_u8(nvs_handle_t, const char *, uint8_t *);
esp_err_t nvs_set_u8(nvs_handle_t, const char *, uint8_t);
esp_err_t nvs_get_str(nvs_handle_t, const char *, char *, size_t *);
esp_err_t nvs_set_str(nvs_handle_t, const char *, const char *);
esp_err_t nvs_commit(nvs_handle_t);
void nvs_close(nvs_handle_t);
esp_err_t nvs_erase_all(nvs_handle_t);
""")
        test = temp_path / "test.c"
        test.write_text(f'''#include <string.h>
#include "{(ROOT / "main/settings.c").as_posix()}"
static const char *key; static uint8_t value; static int fail_set, commits;
esp_err_t nvs_open(const char *n,int m,nvs_handle_t *h){{(void)n;(void)m;*h=1;return ESP_OK;}}
esp_err_t nvs_get_u8(nvs_handle_t h,const char *k,uint8_t *v){{(void)h;if(key&&strcmp(key,k)==0){{*v=value;return ESP_OK;}}return ESP_ERR_NVS_NOT_FOUND;}}
esp_err_t nvs_set_u8(nvs_handle_t h,const char *k,uint8_t v){{(void)h;(void)k;(void)v;return fail_set?ESP_FAIL:ESP_OK;}}
esp_err_t nvs_get_str(nvs_handle_t h,const char*k,char*v,size_t*n){{(void)h;(void)k;(void)v;(void)n;return ESP_ERR_NVS_NOT_FOUND;}}
esp_err_t nvs_set_str(nvs_handle_t h,const char*k,const char*v){{(void)h;(void)k;(void)v;return ESP_OK;}}
esp_err_t nvs_commit(nvs_handle_t h){{(void)h;commits++;return ESP_OK;}} void nvs_close(nvs_handle_t h){{(void)h;}}
esp_err_t nvs_erase_all(nvs_handle_t h){{(void)h;return ESP_OK;}}
int main(void) {{
    key = "restapi"; value = 2; s_cfg.rest_api = 1; settings_load();
    if (!s_cfg.rest_api) {{ return 1; }}
    value = 0; settings_load();
    if (s_cfg.rest_api) {{ return 2; }}
    /* chglimit: only the offered choices load; 70 keeps the default. */
    if (s_cfg.charge_limit != 80) {{ return 4; }}
    key = "chglimit"; value = 70; settings_load();
    if (s_cfg.charge_limit != 80) {{ return 5; }}
    value = 60; settings_load();
    if (s_cfg.charge_limit != 60) {{ return 6; }}
    value = 0; settings_load();
    if (s_cfg.charge_limit != 0) {{ return 7; }}
    if (settings_charge_limit_index(90) != 1 || settings_charge_limit_index(100) != -1 ||
        settings_charge_limit_index(0) != 0) {{ return 8; }}
    fail_set = 1; settings_save();
    return commits ? 3 : 0;
}}
''')
        exe = temp_path / "test.exe"
        subprocess.run([*cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-I", str(temp_path), "-I", str(ROOT / "main"), str(test), "-o", str(exe)], check=True)
        subprocess.run([str(exe)], check=True)
    print("PASS actual settings invalid boolean, charge-limit choices and failed-save behavior")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cc", help="host C compiler (defaults to zig cc)")
    args = parser.parse_args()
    cc = args.cc or shutil.which("zig")
    if not cc:
        raise SystemExit("need a host compiler; pass --cc PATH")
    command = [cc, "cc"] if pathlib.Path(cc).name.lower().startswith("zig") else [cc]
    test_actual_settings(command)
    test_actual_power(command)
    test_headless_sampling(command)
    test_charge_limit_apply(command)
    test_discharge_history(command)
    test_power_io(command)


if __name__ == "__main__":
    main()
