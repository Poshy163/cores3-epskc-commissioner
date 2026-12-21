#include <assert.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "wifi_ctl.h"

typedef int portMUX_TYPE;
typedef int esp_event_base_t;
typedef int esp_netif_t;
typedef void *esp_timer_handle_t;
typedef struct { char ssid[33]; int rssi; uint8_t primary; } wifi_ap_record_t;
typedef struct { uint8_t channel; } wifi_event_sta_connected_t;
typedef struct { uint8_t reason; int8_t rssi; } wifi_event_sta_disconnected_t;
typedef struct { struct { struct { unsigned part[4]; } ip; } ip_info; } ip_event_got_ip_t;
typedef struct {
    esp_netif_t *esp_netif;
    struct { struct { unsigned part[8]; } ip; } ip6_info;
} ip_event_got_ip6_t;
enum { WIFI_EVENT = 1, IP_EVENT, WIFI_EVENT_STA_START, WIFI_EVENT_STA_CONNECTED,
       WIFI_EVENT_STA_DISCONNECTED, IP_EVENT_STA_GOT_IP, IP_EVENT_GOT_IP6 };
#define WIFI_CONNECTED_BIT 1u
#define WIFI_FAIL_BIT 2u
#define WIFI_DISCONNECTED_BIT 4u
#define WIFI_BACKBONE_READY_BIT 8u
#define portMUX_INITIALIZER_UNLOCKED 0
#define ESP_LOGE(...) ((void)0)
#define ESP_LOGW(...) ((void)0)
static char last_info[160];
static unsigned info_count;
static const char *wifi_reason_name(uint8_t reason) { (void)reason; return "example"; }
#define ESP_LOGI(tag, ...) do { assert(!critical_depth); ++info_count; \
    snprintf(last_info, sizeof(last_info), __VA_ARGS__); } while (0)
#define IPSTR "%u.%u.%u.%u"
#define IP2STR(ip) (ip)->part[0], (ip)->part[1], (ip)->part[2], (ip)->part[3]
#define IPV6STR "%x:%x:%x:%x:%x:%x:%x:%x"
#define IPV62STR(ip) (ip).part[0], (ip).part[1], (ip).part[2], (ip).part[3], \
                    (ip).part[4], (ip).part[5], (ip).part[6], (ip).part[7]

static int critical_depth, critical_entries;
static void enter_critical(portMUX_TYPE *lock) {
    (void)lock; assert(critical_depth == 0); ++critical_depth; ++critical_entries;
}
static void exit_critical(portMUX_TYPE *lock) {
    (void)lock; assert(critical_depth == 1); --critical_depth;
}
#define portENTER_CRITICAL(lock) enter_critical(lock)
#define portEXIT_CRITICAL(lock) exit_critical(lock)
static int64_t now_us;
static int s_retries;
static void *s_wifi_events = (void *)1;
static volatile bool s_shutting_down;
typedef struct { struct { unsigned char ssid[32]; } sta; } wifi_config_t;
#define WIFI_IF_STA 0
static bool stored_credentials = true;
static esp_err_t esp_wifi_get_config(int interface, wifi_config_t *cfg) {
    assert(!critical_depth && interface == WIFI_IF_STA);
    memset(cfg, 0, sizeof(*cfg));
    if (stored_credentials) cfg->sta.ssid[0] = 'n';
    return ESP_OK;
}
static const char *esp_err_to_name(esp_err_t err) { (void)err; return "injected"; }
static unsigned event_bits;
static bool s_wifi_hold, s_join_active, s_have_credentials;
static atomic_bool s_supervisor_on = true;
static atomic_int s_backoff_step;
static esp_netif_t netif;
static esp_netif_t *s_sta_netif = &netif;
static esp_timer_handle_t s_reconnect_timer;
static char s_ip[16] = "-", s_ip6[46] = "-";
static bool timer_pending, radio_failure;
static int radio_queries, driver_connects, config_reads;
static wifi_ap_record_t radio = { .ssid = "private-network", .rssi = -63, .primary = 6 };
static void (*during_radio_query)(void);
static struct { bool rest_api; } settings = { true };
static int64_t esp_timer_get_time(void) { assert(!critical_depth); return now_us; }
static bool esp_timer_is_active(esp_timer_handle_t timer) {
    assert(!critical_depth && timer); return timer_pending;
}
static esp_err_t esp_wifi_sta_get_ap_info(wifi_ap_record_t *out) {
    assert(!critical_depth); ++radio_queries; *out = radio;
    if (during_radio_query) {
        void (*callback)(void) = during_radio_query;
        during_radio_query = NULL; callback();
    }
    return radio_failure ? ESP_FAIL : ESP_OK;
}
static esp_err_t esp_wifi_connect(void) { assert(!critical_depth); ++driver_connects; return ESP_OK; }
static esp_err_t esp_netif_create_ip6_linklocal(esp_netif_t *target) {
    assert(!critical_depth && target == s_sta_netif); return ESP_OK;
}
static void xEventGroupClearBits(void *group, unsigned bits) {
    assert(!critical_depth && group == s_wifi_events); event_bits &= ~bits;
}
static void xEventGroupSetBits(void *group, unsigned bits) {
    assert(!critical_depth && group == s_wifi_events); event_bits |= bits;
}
static unsigned xEventGroupGetBits(void *group) {
    assert(!critical_depth && group == s_wifi_events); return event_bits;
}
static void ui_set_wifi(const char *ssid, const char *ip) {
    assert(!critical_depth && !ssid && !ip);
}
static void refresh_wifi_ui(void) { assert(!critical_depth); }
static bool ui_defer_br_start(esp_netif_t *target) {
    assert(!critical_depth && target == s_sta_netif); return true;
}
static void thread_start_border_router(esp_netif_t *target) {
    assert(!critical_depth && target == s_sta_netif);
}
static void cancel_reconnect(void) { assert(!critical_depth); s_backoff_step = 0; timer_pending = false; }
static void schedule_reconnect(void) { assert(!critical_depth); ++s_backoff_step; timer_pending = true; }
#define settings_get() (&settings)
static bool otbr_rest_request_running(bool on) { assert(!critical_depth && on); return true; }

#include "wifi_status_production.inc"

static void disconnected(void) {
    wifi_event_sta_disconnected_t event = {201, -67};
    on_wifi(NULL, WIFI_EVENT, WIFI_EVENT_STA_DISCONNECTED, &event);
}
static void connected(void) {
    wifi_event_sta_connected_t event = {6};
    on_wifi(NULL, WIFI_EVENT, WIFI_EVENT_STA_CONNECTED, &event);
}
static void got_ip(void) {
    ip_event_got_ip_t event = { .ip_info = { .ip = { .part = {10, 0, 0, 7} } } };
    on_wifi(NULL, IP_EVENT, IP_EVENT_STA_GOT_IP, &event);
}
static void reconnect_during_query(void) {
    disconnected(); connected(); got_ip();
    radio.rssi = -81; radio.primary = 11;
}

int main(void) {
    app_wifi_status_t status;
    memset(&status, 0xa5, sizeof(status));
    app_wifi_get_status(NULL);
    app_wifi_get_status(&status);
    assert(!status.connected && !status.signal_valid && !status.association_valid);
    assert(!status.last_disconnect_valid && status.disconnect_count == 0);
    assert(status.supervisor_on && status.retry_step == 0 && !status.reconnect_pending);
    assert(!strcmp(status.ipv4, "-") && !strcmp(status.ipv6, "-"));
    assert(radio_queries == 0);

    /* An association at uptime zero is valid; waiting for DHCP does not reset
     * its duration or invent a previous disconnect. */
    connected(); app_wifi_get_status(&status);
    assert(!strcmp(last_info, "Wi-Fi associated on channel 6"));
    assert(status.connected && status.signal_valid && status.association_valid);
    assert(status.associated_ms == 0 && status.rssi == -63 && status.channel == 6);
    assert(!status.last_disconnect_valid && !strcmp(status.ipv4, "-"));
    now_us = 5000000; got_ip(); app_wifi_get_status(&status);
    assert(status.associated_ms == 5000 && !strcmp(status.ipv4, "10.0.0.7"));
    ip_event_got_ip6_t ip6 = {
        .esp_netif = s_sta_netif, .ip6_info = { .ip = { .part = {0xfd00, 0, 0, 0, 0, 0, 0, 7} } }
    };
    on_wifi(NULL, IP_EVENT, IP_EVENT_GOT_IP6, &ip6);
    app_wifi_get_status(&status);
    assert(!strcmp(status.ipv6, "fd00:0:0:0:0:0:0:7"));
    ip6.esp_netif = NULL; ip6.ip6_info.ip.part[7] = 99;
    on_wifi(NULL, IP_EVENT, IP_EVENT_GOT_IP6, &ip6);
    app_wifi_get_status(&status);
    assert(!strcmp(status.ipv6, "fd00:0:0:0:0:0:0:7")); // Thread interface excluded

    now_us = 10000000; disconnected(); app_wifi_get_status(&status);
    assert(!strcmp(last_info, "Wi-Fi disconnected: 201 (example), RSSI -67 dBm"));
    assert(!status.connected && !status.signal_valid && !status.association_valid);
    assert(status.disconnect_count == 1 && status.last_disconnect_valid);
    assert(status.last_disconnect_age_ms == 0 && status.last_disconnect_reason == 201);
    assert(!strcmp(status.ipv4, "-") && !strcmp(status.ipv6, "-"));
    now_us = 15000000; s_supervisor_on = false; s_backoff_step = 5;
    s_reconnect_timer = (void *)1; timer_pending = true;
    app_wifi_get_status(&status);
    assert(!status.supervisor_on && status.retry_step == 5 && status.reconnect_pending);
    assert(status.last_disconnect_age_ms == 5000 && !status.association_valid);

    now_us = 20000000; connected(); radio_failure = true;
    app_wifi_get_status(&status);
    assert(status.connected && status.association_valid && !status.signal_valid);
    radio_failure = false;
    /* A disconnect while the SDK returns an old AP record must win. */
    now_us = 25000000; during_radio_query = disconnected;
    app_wifi_get_status(&status);
    assert(!status.connected && !status.signal_valid && !status.association_valid);
    assert(status.disconnect_count == 2 && status.last_disconnect_age_ms == 0);
    assert(!strcmp(status.ipv4, "-") && !strcmp(status.ipv6, "-"));

    /* A disconnect/reconnect inside one query cannot borrow the old RSSI.
     * The following stable query can then report the new connection. */
    connected(); during_radio_query = reconnect_during_query;
    app_wifi_get_status(&status);
    assert(status.connected && status.association_valid && !status.signal_valid);
    assert(status.disconnect_count == 3 && !strcmp(status.ipv4, "10.0.0.7"));
    now_us += 1000000; const int connect_before = driver_connects;
    app_wifi_get_status(&status);
    assert(status.signal_valid && status.rssi == -81 && status.channel == 11);
    assert(status.associated_ms == 1000 && status.last_disconnect_age_ms == 1000);
    assert(config_reads == 0 && driver_connects == connect_before && critical_depth == 0);
    assert(critical_entries > 0);

    /* The supervisor. A connect stays silent for its whole all-channel scan
     * and any driver retries, so the watchdog leaves an attempt alone until
     * WIFI_ATTEMPT_GRACE_US says it was lost, and nothing connects on top of
     * an association that is still waiting for DHCP. */
    (void) s_watchdog_timer;
    s_supervisor_on = true; s_reconnect_timer = (void *)1; timer_pending = false;
    now_us = 100000000; disconnected();
    unsigned before_retry = info_count;
    disconnected();
    assert(info_count == before_retry);
    assert(timer_pending && !wifi_attempt_running() && !wifi_associated_now());
    timer_pending = false;
    const int ladder_connects = driver_connects;
    reconnect_timer_cb(NULL);
    assert(driver_connects == ladder_connects + 1 && wifi_attempt_running());
    const int step = s_backoff_step;
    now_us += 2400000; wifi_watchdog_cb(NULL);                /* still scanning */
    assert(!timer_pending && s_backoff_step == step);
    now_us += WIFI_ATTEMPT_GRACE_US - 2400000 - 1; wifi_watchdog_cb(NULL);
    assert(!timer_pending && s_backoff_step == step);         /* last moment of grace */
    now_us += 1; wifi_watchdog_cb(NULL);                      /* no event since: lost */
    assert(timer_pending && s_backoff_step == step + 1);
    timer_pending = false;
    reconnect_timer_cb(NULL);
    assert(driver_connects == ladder_connects + 2 && wifi_attempt_running());
    /* Associated without an address yet: the ladder and the watchdog wait. */
    connected();
    assert(!(event_bits & WIFI_CONNECTED_BIT) && wifi_associated_now() && !wifi_attempt_running());
    now_us += 2 * (int64_t) WIFI_ATTEMPT_GRACE_US;
    reconnect_timer_cb(NULL); wifi_watchdog_cb(NULL);
    assert(driver_connects == ladder_connects + 2 && !timer_pending);
    /* The link drops, and the next attempt fails outright: a refused or
     * missing AP ends with DISCONNECTED alone. That event ends the attempt,
     * so were the ladder step it arms lost, the next watchdog pass re-arms at
     * once instead of waiting out the grace period. */
    disconnected();
    assert(timer_pending && !wifi_attempt_running() && !wifi_associated_now());
    timer_pending = false; reconnect_timer_cb(NULL);
    assert(driver_connects == ladder_connects + 3 && wifi_attempt_running());
    now_us += 2400000; disconnected();
    assert(timer_pending && !wifi_attempt_running());
    timer_pending = false; wifi_watchdog_cb(NULL);
    assert(timer_pending);
    /* A pending step, missing credentials, a join, a hold or a restart: quiet. */
    const int quiet_step = s_backoff_step;
    wifi_watchdog_cb(NULL);                                   /* step already pending */
    timer_pending = false; stored_credentials = false; wifi_watchdog_cb(NULL);
    assert(!timer_pending && !s_have_credentials);
    stored_credentials = true;
    s_join_active = true; wifi_watchdog_cb(NULL); reconnect_timer_cb(NULL); s_join_active = false;
    s_wifi_hold = true; wifi_watchdog_cb(NULL); reconnect_timer_cb(NULL); s_wifi_hold = false;
    s_shutting_down = true; wifi_watchdog_cb(NULL); reconnect_timer_cb(NULL); s_shutting_down = false;
    assert(!timer_pending && s_backoff_step == quiet_step);
    assert(driver_connects == ladder_connects + 3 && critical_depth == 0);
    /* Connected with an address: the ladder timer is a no-op. */
    connected(); got_ip(); reconnect_timer_cb(NULL); wifi_watchdog_cb(NULL);
    assert(driver_connects == ladder_connects + 3 && !timer_pending);
    assert(wifi_associated_now() && !wifi_attempt_running());
    puts("PASS production Wi-Fi telemetry: event ages, IP ownership, signal validity, racing reconnects and lock boundaries");
    puts("PASS production Wi-Fi supervisor: slow attempts left alone, lost ones re-armed after the grace period, no connect on top of an association");
    return 0;
}
