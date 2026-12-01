// WiFi link. A station on the saved network, a TCP server on NET_PORT, and mDNS so the server finds
// it as dummy.local whatever address DHCP hands out.
//
// The network name and password are kept by the WiFi driver in NVS (WIFI_STORAGE_FLASH), set over
// USB with "WIFI <ssid>\t<password>" (wifi_setup.py does it), so they are never in the source.
// With nothing saved the radio stays off and the arm is USB-only, as before.
//
// Login. Only the computer that paired over USB may drive the arm over WiFi. "PAIR" over USB makes
// a random 256-bit key, stores it in NVS and hands it to that computer; the previous key stops
// working. Each TCP connection is then challenged:
//     arm -> "C <16 random bytes, hex>"
//     client -> "A <HMAC-SHA256(key, those bytes), hex>"
//     arm -> "A ok", or "A no" and it hangs up
// so the key never crosses the network and a recorded login can't be replayed. Until it logs in a
// connection can do nothing, and it can't push out the logged-in one: only a successful login
// replaces the current session (the newest login wins, so a server reconnecting after a dead link
// gets straight back in). The commands after login are not encrypted.
#include "net.h"
#include <string.h>
#include <stdio.h>
#include <ctype.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/queue.h"
#include "esp_wifi.h"
#include "esp_event.h"
#include "esp_netif.h"
#include "esp_log.h"
#include "esp_random.h"
#include "esp_timer.h"
#include "nvs_flash.h"
#include "nvs.h"
#include "lwip/sockets.h"
#include "mbedtls/md.h"
#include "mdns.h"

static const char *TAG = "NET";

enum { OFF, CONNECTING, UP };
static volatile int state = OFF;      // OFF also tells the disconnect handler not to rejoin
static esp_netif_t *sta;
static QueueHandle_t lines;

// ---- the login key -------------------------------------------------------------------------------

#define KEY_LEN   32
#define NONCE_LEN 16
static uint8_t key[KEY_LEN];
static bool have_key;
static portMUX_TYPE key_lock = portMUX_INITIALIZER_UNLOCKED;   // net_pair (main task) vs a login (tcp task)
static volatile bool kick;            // set by net_pair: end the session that logged in with the old key

static void to_hex(const uint8_t *b, size_t n, char *out) {
    static const char d[] = "0123456789abcdef";
    for (size_t i = 0; i < n; i++) { out[2 * i] = d[b[i] >> 4]; out[2 * i + 1] = d[b[i] & 15]; }
    out[2 * n] = 0;
}

static void load_key(void) {
    nvs_handle_t h;
    size_t n = KEY_LEN;
    if (nvs_open("dummy", NVS_READONLY, &h) != ESP_OK) return;
    have_key = nvs_get_blob(h, "key", key, &n) == ESP_OK && n == KEY_LEN;
    nvs_close(h);
}

bool net_pair(char hex_out[65]) {
    // esp_fill_random is only truly random while the radio runs; it does once a network is saved.
    if (state == OFF) return false;
    uint8_t k[KEY_LEN];
    esp_fill_random(k, sizeof(k));
    nvs_handle_t h;
    if (nvs_open("dummy", NVS_READWRITE, &h) != ESP_OK) return false;
    esp_err_t e = nvs_set_blob(h, "key", k, sizeof(k));
    if (e == ESP_OK) e = nvs_commit(h);
    nvs_close(h);
    if (e != ESP_OK) return false;
    taskENTER_CRITICAL(&key_lock);
    memcpy(key, k, KEY_LEN); have_key = true;
    taskEXIT_CRITICAL(&key_lock);
    kick = true;
    to_hex(k, KEY_LEN, hex_out);
    return true;
}

static bool verify(const uint8_t nonce[NONCE_LEN], const char *hex) {
    if (strlen(hex) != 2 * 32) return false;
    uint8_t k[KEY_LEN];
    bool ok;
    taskENTER_CRITICAL(&key_lock);
    memcpy(k, key, KEY_LEN); ok = have_key;
    taskEXIT_CRITICAL(&key_lock);
    if (!ok) return false;
    uint8_t mac[32];
    if (mbedtls_md_hmac(mbedtls_md_info_from_type(MBEDTLS_MD_SHA256), k, KEY_LEN, nonce, NONCE_LEN, mac) != 0) return false;
    char want[65];
    to_hex(mac, sizeof(mac), want);
    uint8_t diff = 0;                                     // compare every byte: no early exit to time
    for (int i = 0; i < 64; i++) diff |= (uint8_t)(want[i] ^ tolower((unsigned char)hex[i]));
    return diff == 0;
}

// ---- WiFi ----------------------------------------------------------------------------------------

static void on_event(void *arg, esp_event_base_t base, int32_t id, void *data) {
    if (base == WIFI_EVENT && id == WIFI_EVENT_STA_START) {
        esp_wifi_connect();
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_STA_DISCONNECTED) {
        if (state != OFF) { state = CONNECTING; esp_wifi_connect(); }   // router reboot, out of range: keep trying
    } else if (base == IP_EVENT && id == IP_EVENT_STA_GOT_IP) {
        state = UP;
    }
}

static void radio_on(void) {
    state = CONNECTING;
    ESP_ERROR_CHECK(esp_wifi_start());
    // Modem sleep is on by default and holds received packets for up to a beacon interval
    // (~100 ms): the 50 Hz joint stream would arrive in bursts.
    esp_wifi_set_ps(WIFI_PS_NONE);
}

static void radio_off(void) {
    state = OFF;
    esp_wifi_stop();
}

void net_set_credentials(const char *ssid, const char *pass) {
    radio_off();
    wifi_config_t c = {0};
    strncpy((char *)c.sta.ssid, ssid, sizeof(c.sta.ssid) - 1);
    strncpy((char *)c.sta.password, pass, sizeof(c.sta.password) - 1);
    esp_wifi_set_config(WIFI_IF_STA, &c);   // stored in NVS by the driver
    if (ssid[0]) radio_on();
}

void net_status(char *out, size_t n) {
    wifi_config_t c = {0};
    esp_wifi_get_config(WIFI_IF_STA, &c);
    char ip[16] = "-";
    if (state == UP) {
        esp_netif_ip_info_t i;
        if (esp_netif_get_ip_info(sta, &i) == ESP_OK) snprintf(ip, sizeof(ip), IPSTR, IP2STR(&i.ip));
    }
    const char *s = state == UP ? "up" : state == CONNECTING ? "connecting" : "off";
    snprintf(out, n, "W %s %s %s %s\n", s, ip, have_key ? "paired" : "unpaired",
             c.sta.ssid[0] ? (char *)c.sta.ssid : "-");
}

// ---- TCP -----------------------------------------------------------------------------------------

#define MAX_CONN 4          // one session plus logins in progress
#define LOGIN_US 5000000    // a connection that hasn't logged in by then is dropped

typedef struct {
    int fd; bool authed; int64_t t0;
    uint8_t nonce[NONCE_LEN];
    char buf[NET_LINE_MAX]; int len;
} conn_t;

static conn_t conns[MAX_CONN];
static volatile int session_fd = -1;    // the logged-in connection; replies go only there

bool net_next_line(net_line_t *out) {
    return lines && xQueueReceive(lines, out, 0) == pdTRUE;
}

void net_reply(int fd, const char *s) {
    if (fd == session_fd) send(fd, s, strlen(s), MSG_DONTWAIT);
}

static void say(int fd, const char *s) { send(fd, s, strlen(s), MSG_DONTWAIT); }

static void drop(conn_t *c) {
    if (c->fd < 0) return;
    if (c->authed) session_fd = -1;
    close(c->fd);
    c->fd = -1; c->authed = false; c->len = 0;
}

static void tune(int fd) {
    int one = 1, idle = 2, intvl = 1, cnt = 3;
    setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof(one));   // a "J ..." line goes out at once, not batched
    // A client that vanished without closing (laptop asleep, out of range) is dropped after ~5 s.
    setsockopt(fd, SOL_SOCKET, SO_KEEPALIVE, &one, sizeof(one));
    setsockopt(fd, IPPROTO_TCP, TCP_KEEPIDLE, &idle, sizeof(idle));
    setsockopt(fd, IPPROTO_TCP, TCP_KEEPINTVL, &intvl, sizeof(intvl));
    setsockopt(fd, IPPROTO_TCP, TCP_KEEPCNT, &cnt, sizeof(cnt));
}

static void welcome(int fd) {
    conn_t *c = NULL;
    for (int i = 0; i < MAX_CONN && !c; i++) if (conns[i].fd < 0) c = &conns[i];
    if (!c) {   // full: the oldest login in progress makes room (the session is never pushed out by this)
        for (int i = 0; i < MAX_CONN; i++)
            if (!conns[i].authed && (!c || conns[i].t0 < c->t0)) c = &conns[i];
        drop(c);
    }
    tune(fd);
    c->fd = fd; c->authed = false; c->len = 0; c->t0 = esp_timer_get_time();
    esp_fill_random(c->nonce, NONCE_LEN);
    char m[2 + 2 * NONCE_LEN + 2] = "C ";
    to_hex(c->nonce, NONCE_LEN, m + 2);
    strcat(m, "\n");
    say(fd, m);
}

// A complete line from c. Returns false when c was dropped.
static bool on_line(conn_t *c) {
    if (c->authed) {
        net_line_t l;
        memcpy(l.line, c->buf, c->len + 1); l.fd = c->fd;
        xQueueSend(lines, &l, pdMS_TO_TICKS(50));
        return true;
    }
    if (strncmp(c->buf, "A ", 2) == 0 && verify(c->nonce, c->buf + 2)) {
        for (int i = 0; i < MAX_CONN; i++) if (&conns[i] != c && conns[i].authed) drop(&conns[i]);
        c->authed = true; session_fd = c->fd;
        say(c->fd, "A ok\n");
        return true;
    }
    say(c->fd, "A no\n");   // a wrong key, or anything else before logging in
    drop(c);
    return false;
}

static void server_task(void *arg) {
    for (int i = 0; i < MAX_CONN; i++) conns[i].fd = -1;
    int ls = socket(AF_INET, SOCK_STREAM, IPPROTO_IP);
    int one = 1;
    setsockopt(ls, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
    struct sockaddr_in a = {.sin_family = AF_INET, .sin_port = htons(NET_PORT), .sin_addr.s_addr = htonl(INADDR_ANY)};
    if (bind(ls, (struct sockaddr *)&a, sizeof(a)) != 0 || listen(ls, 2) != 0) {
        ESP_LOGE(TAG, "TCP server on port %d failed", NET_PORT);
        vTaskDelete(NULL);
    }
    while (1) {
        fd_set r;
        FD_ZERO(&r); FD_SET(ls, &r);
        int top = ls;
        for (int i = 0; i < MAX_CONN; i++)
            if (conns[i].fd >= 0) { FD_SET(conns[i].fd, &r); if (conns[i].fd > top) top = conns[i].fd; }
        struct timeval tv = {.tv_sec = 1};      // wake now and then to expire logins and act on a re-pair
        int ready = select(top + 1, &r, NULL, NULL, &tv);

        int64_t now = esp_timer_get_time();
        bool kicked = kick;
        kick = false;
        for (int i = 0; i < MAX_CONN; i++) {
            conn_t *c = &conns[i];
            if (c->fd < 0) continue;
            if ((kicked && c->authed) || (!c->authed && now - c->t0 > LOGIN_US)) { drop(c); continue; }
            if (ready <= 0 || !FD_ISSET(c->fd, &r)) continue;
            char rx[64];
            int n = recv(c->fd, rx, sizeof(rx), 0);
            if (n <= 0) { drop(c); continue; }
            for (int j = 0; j < n; j++) {
                char ch = rx[j];
                if (ch == '\n' || ch == '\r') {
                    if (c->len) { c->buf[c->len] = 0; bool alive = on_line(c); c->len = 0; if (!alive) break; }
                } else if (c->len < NET_LINE_MAX - 1) c->buf[c->len++] = ch;
                else c->len = 0;
            }
        }
        if (ready > 0 && FD_ISSET(ls, &r)) {
            int fd = accept(ls, NULL, NULL);
            if (fd >= 0) welcome(fd);
        }
    }
}

void net_start(void) {
    esp_err_t e = nvs_flash_init();
    if (e == ESP_ERR_NVS_NO_FREE_PAGES || e == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        e = nvs_flash_init();
    }
    ESP_ERROR_CHECK(e);
    load_key();
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    sta = esp_netif_create_default_wifi_sta();
    esp_netif_set_hostname(sta, NET_HOSTNAME);
    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&cfg));
    ESP_ERROR_CHECK(esp_event_handler_register(WIFI_EVENT, ESP_EVENT_ANY_ID, on_event, NULL));
    ESP_ERROR_CHECK(esp_event_handler_register(IP_EVENT, IP_EVENT_STA_GOT_IP, on_event, NULL));
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));

    if (mdns_init() == ESP_OK) {
        mdns_hostname_set(NET_HOSTNAME);
        mdns_instance_name_set("DUMMY robot arm");
        mdns_service_add(NULL, "_dummy", "_tcp", NET_PORT, NULL, 0);
    } else ESP_LOGW(TAG, "mDNS failed: use the IP address");

    lines = xQueueCreate(16, sizeof(net_line_t));
    xTaskCreate(server_task, "tcp", 6144, NULL, 5, NULL);   // mbedTLS HMAC wants a bit of stack

    wifi_config_t c = {0};
    esp_wifi_get_config(WIFI_IF_STA, &c);
    if (c.sta.ssid[0]) radio_on();
}
