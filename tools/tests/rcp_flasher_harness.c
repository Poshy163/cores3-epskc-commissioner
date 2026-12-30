#include <assert.h>
#include <stdio.h>
#include <string.h>

#include "esp32_port.h"
#include "esp_rcp_update.h"

enum failure { NONE, INIT, CONNECT, CHIP, RATE, ERASE_ONCE, WRITE_ALWAYS, MD5_ONCE, MD5_ALWAYS, BAD_BUNDLE };
static enum failure failure;
static unsigned image, written, starts[3], baud_changes, resets, releases;
static esp_loader_t *active;
static const uint32_t addresses[] = {0, 0x8000, 0x10000};
static const uint32_t sizes[] = {1028, 3072, 4092};
static const uint32_t wire_sizes[] = {2048, 3072, 4096};
static const esp32_port_t *uart;
const esp_loader_port_ops_t esp32_uart_ops = {0};

esp_loader_error_t esp_loader_init_serial(esp_loader_t *loader, esp_loader_port_t *port)
{
    assert(!active && port->ops == &esp32_uart_ops);
    uart = (const esp32_port_t *)port;
    assert(uart->baud_rate == 115200 && uart->uart_port == 1);
    assert(uart->uart_rx_pin == 6 && uart->uart_tx_pin == 7);
    assert(uart->boot_pin == 8 && uart->reset_pin == 9);
    /* The library records the port before it starts it, so the updater may
     * also deinitialize a loader whose start failed. */
    active = loader;
    return failure == INIT ? ESP_LOADER_ERROR_FAIL : ESP_LOADER_SUCCESS;
}

esp_loader_error_t esp_loader_connect(esp_loader_t *loader, esp_loader_connect_args_t *args)
{
    assert(loader == active && args->trials > 0 && args->sync_timeout > 0);
    return failure == CONNECT ? ESP_LOADER_ERROR_TIMEOUT : ESP_LOADER_SUCCESS;
}

target_chip_t esp_loader_get_target(esp_loader_t *loader)
{
    assert(loader == active);
    return failure == CHIP ? ESP32S3_CHIP : ESP32H2_CHIP;
}

esp_loader_error_t esp_loader_change_transmission_rate(esp_loader_t *loader, uint32_t rate)
{
    assert(loader == active && rate == 460800);
    ++baud_changes;
    return failure == RATE ? ESP_LOADER_ERROR_FAIL : ESP_LOADER_SUCCESS;
}

esp_loader_error_t esp_loader_flash_start(esp_loader_t *loader, esp_loader_flash_cfg_t *cfg)
{
    assert(loader == active && image < 3 && !cfg->skip_verify);
    assert(cfg->offset == addresses[image] && cfg->image_size == wire_sizes[image] && cfg->block_size == 1024);
    ++starts[image];
    written = 0;
    if (failure == ERASE_ONCE && image == 1 && starts[image] == 1) return ESP_LOADER_ERROR_FAIL;
    return ESP_LOADER_SUCCESS;
}

esp_loader_error_t esp_loader_flash_write(esp_loader_t *loader, esp_loader_flash_cfg_t *cfg,
                                          const void *data, uint32_t size)
{
    assert(loader == active && cfg->offset == addresses[image]);
    assert(size == 1024 && written + size <= wire_sizes[image]);
    const uint8_t *bytes = data;
    for (unsigned i = 0; i < size; ++i) {
        uint8_t expected = written + i < sizes[image] ? (uint8_t)(written + i + (image + 2) * 31) : 0xff;
        assert(bytes[i] == expected);
    }
    if (failure == WRITE_ALWAYS && image == 2 && written == 1024) return ESP_LOADER_ERROR_TIMEOUT;
    written += size;
    return ESP_LOADER_SUCCESS;
}

esp_loader_error_t esp_loader_flash_finish(esp_loader_t *loader, esp_loader_flash_cfg_t *cfg)
{
    assert(loader == active && written == wire_sizes[image] && cfg->image_size == written && !cfg->skip_verify);
    if (image == 1 && (failure == MD5_ALWAYS || (failure == MD5_ONCE && starts[image] == 1))) {
        return ESP_LOADER_ERROR_FAIL;
    }
    ++image;
    return ESP_LOADER_SUCCESS;
}

void esp_loader_reset_target(esp_loader_t *loader)
{
    assert(loader == active && image == 3 && releases == 0);
    ++resets;
}

void esp_loader_deinit(esp_loader_t *loader)
{
    assert(loader == active);
    active = NULL;
    ++releases;
}

void rcp_test_log(const char *tag, const char *fmt, ...) { (void)tag; (void)fmt; }
void vTaskDelay(unsigned ticks) { (void)ticks; }
int gpio_config(const gpio_config_t *cfg) { (void)cfg; return ESP_OK; }
int gpio_set_level(int pin, int level) { (void)pin; (void)level; return ESP_OK; }
int gpio_reset_pin(int pin) { (void)pin; return ESP_OK; }
int nvs_open(const char *name, int mode, nvs_handle_t *handle)
{ (void)name; (void)mode; *handle = 1; return ESP_OK; }
int nvs_get_i8(nvs_handle_t h, const char *key, int8_t *v)
{ (void)h; (void)key; (void)v; return ESP_ERR_NOT_FOUND; }
int nvs_set_i8(nvs_handle_t h, const char *key, int8_t v)
{ (void)h; (void)key; (void)v; return ESP_OK; }
int nvs_commit(nvs_handle_t h) { (void)h; return ESP_OK; }
void nvs_close(nvs_handle_t h) { (void)h; }

static void run(enum failure mode, uint32_t rate)
{
    const esp_rcp_update_config_t config = {
        .rcp_type = RCP_TYPE_UART, .uart_port = 1, .uart_rx_pin = 6, .uart_tx_pin = 7,
        .boot_pin = 8, .reset_pin = 9, .uart_baudrate = 115200, .update_baudrate = rate,
        .target_chip = ESP32H2_CHIP, .firmware_dir = "radio",
    };
    failure = mode;
    image = written = baud_changes = resets = releases = 0;
    memset(starts, 0, sizeof(starts));
    bool success = mode == NONE || mode == ERASE_ONCE || mode == MD5_ONCE;
    assert(esp_rcp_update_init(&config) == ESP_OK);
    assert((esp_rcp_update() == ESP_OK) == success);
    esp_rcp_update_deinit();
    assert(!active && resets == (unsigned)success && releases == 1);
    assert(baud_changes == (unsigned)(rate && mode != INIT && mode != CONNECT && mode != CHIP));
    if (success) {
        assert(image == 3 && starts[0] == 1 && starts[1] == (mode == NONE ? 1u : 2u) && starts[2] == 1);
    } else if (mode == WRITE_ALWAYS) {
        assert(image == 2 && starts[2] == 4);
    } else if (mode == MD5_ALWAYS) {
        assert(image == 1 && starts[1] == 4 && starts[2] == 0);
    } else {
        assert(starts[0] == 0);
    }
}

int main(int argc, char **argv)
{
    if (argc == 2) {
        assert(strcmp(argv[1], "bad-bundle") == 0);
        run(BAD_BUNDLE, 460800);
        return 0;
    }
    for (enum failure mode = NONE; mode <= MD5_ALWAYS; ++mode) {
        run(mode, 460800);
    }
    run(NONE, 0);
    puts("PASS RCP loader v2: verified ROM block padding, baud rates, target check, retries and UART cleanup");
}
