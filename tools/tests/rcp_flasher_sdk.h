#pragma once

#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>

typedef int esp_err_t;
typedef int nvs_handle_t;
typedef int gpio_num_t;
typedef void *QueueHandle_t;
typedef struct { uint64_t pin_bit_mask; int mode, pull_up_en, pull_down_en, intr_type; } gpio_config_t;
enum { ESP_OK = 0, ESP_FAIL = -1, ESP_ERR_NOT_FOUND = 0x105, ESP_ERR_INVALID_STATE, ESP_ERR_INVALID_ARG };
enum { NVS_READWRITE, GPIO_MODE_OUTPUT, GPIO_PULLUP_DISABLE, GPIO_PULLDOWN_DISABLE, GPIO_INTR_DISABLE };
#define pdMS_TO_TICKS(ms) (ms)
void vTaskDelay(unsigned ticks);
int gpio_config(const gpio_config_t *config);
int gpio_set_level(int pin, int level);
int gpio_reset_pin(int pin);
int nvs_open(const char *name, int mode, nvs_handle_t *handle);
int nvs_get_i8(nvs_handle_t handle, const char *key, int8_t *value);
int nvs_set_i8(nvs_handle_t handle, const char *key, int8_t value);
int nvs_commit(nvs_handle_t handle);
void nvs_close(nvs_handle_t handle);
void rcp_test_log(const char *tag, const char *format, ...);
#define ESP_LOGI rcp_test_log
#define ESP_LOGW rcp_test_log
#define ESP_LOGE rcp_test_log
#define ESP_RETURN_ON_FALSE(cond, result, ...) do { if (!(cond)) return (result); } while (0)
#define ESP_RETURN_ON_ERROR(call, ...) do { esp_err_t rc_ = (call); if (rc_ != ESP_OK) return rc_; } while (0)
#define ESP_GOTO_ON_FALSE(cond, result, label, ...) do { if (!(cond)) { ret = (result); goto label; } } while (0)
#define ESP_GOTO_ON_ERROR(call, label, ...) do { esp_err_t rc_ = (call); if (rc_ != ESP_OK) { ret = rc_; goto label; } } while (0)
