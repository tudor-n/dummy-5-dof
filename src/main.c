// ESP32 "dummy executor": receives joint angles over USB serial or WiFi, drives PCA9685.
// Protocol (newline-terminated; USB 115200 8N1, or TCP port 3333 on dummy.local after a login - see net.c):
//   J a0 a1 a2 a3 a4 a5   -> set target servo angles in degrees (0..180)
//   GET                   -> replies "S a0 ... a5 E<engaged>" with current angles
//   WIFI                  -> replies "W <off|connecting|up> <ip|-> <paired|unpaired> <ssid>"   (USB only)
//   WIFI <ssid>\t<pass>   -> join that network from now on; "WIFI -" forgets it               (USB only)
//   PAIR                  -> replies "P <key, 64 hex>": the WiFi login key, the old one revoked (USB only)
//   T f1 ms1 [f2 ms2 ...] -> play tones on the arm's speaker (Hz, ms; 0 Hz = gap); cuts off the last (audio.c)
//   CAPS                  -> replies "K tone boot" (no "tone" if the speaker failed to start): what it can do beyond the above
//   BOOT                  -> replies "B <reason> <seconds up> <held|limp>": why it last started, and whether
//                            it kept holding the servos through that start (see pca_resume)
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
#include <math.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "driver/i2c.h"
#include "driver/uart.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "esp_system.h"
#include "net.h"
#include "audio.h"

static const char *TAG = "ARM";

#define I2C_SDA        21
#define I2C_SCL        22
#define I2C_NUM        0
#define PCA_ADDR       0x40
#define PCA_MODE1      0x00
#define PCA_PRESCALE   0xFE
#define LED0_ON_L      0x06
#define SERVOMIN       150   // 0 deg   (same as your code)
#define SERVOMAX       500   // 180 deg
#define N              6
#define MAX_DPS        180.0f   // firmware-side speed safety cap
#define LOOP_US        20000    // 50 Hz

// Power-on pose (matches your go_to_start_pose)
static float cur[N] = {90.0, 16.0, 10.0, 72.0, 90.0, 100.0};
static float tgt[N] = {90.0, 16.0, 10.0, 72.0, 90.0, 100.0};
static uint8_t relaxed = 0;   // bit i = channel i has PWM cut (limp, ~0 current)
static int force_push = 0;
static int engaged = 0;       // 0 after boot: all servos limp until the server sends an R command (Live ON)
static int held = 0;          // 1: this start found the PCA9685 still driving the servos and kept it (pca_resume)
static float lim_lo[N] = {0, 0, 0, 0, 0, 0}, lim_hi[N] = {180, 180, 180, 180, 180, 180};  // set by server: L i lo hi

static float clampf(float v, float lo, float hi) { return v < lo ? lo : (v > hi ? hi : v); }

static esp_err_t pca_write(const uint8_t *buf, size_t len) {
    return i2c_master_write_to_device(I2C_NUM, PCA_ADDR, buf, len, pdMS_TO_TICKS(100));
}
static void pca_reg(uint8_t reg, uint8_t val) { uint8_t b[2] = {reg, val}; pca_write(b, 2); }

static void i2c_init(void) {
    i2c_config_t c = {
        .mode = I2C_MODE_MASTER, .sda_io_num = I2C_SDA, .scl_io_num = I2C_SCL,
        .sda_pullup_en = GPIO_PULLUP_ENABLE, .scl_pullup_en = GPIO_PULLUP_ENABLE,
        .master.clk_speed = 100000,
    };
    ESP_ERROR_CHECK(i2c_param_config(I2C_NUM, &c));
    ESP_ERROR_CHECK(i2c_driver_install(I2C_NUM, c.mode, 0, 0, 0));
}

static uint8_t pca_prescale(float freq) {
    return (uint8_t)floorf(25000000.0f / 4096.0f / freq - 1.0f + 0.5f);
}

static void pca_init(float freq) {
    uint8_t prescale = pca_prescale(freq);
    pca_reg(PCA_MODE1, 0x10);          // sleep
    pca_reg(PCA_PRESCALE, prescale);
    pca_reg(PCA_MODE1, 0x00);          // wake
    vTaskDelay(pdMS_TO_TICKS(5));
    pca_reg(PCA_MODE1, 0x20);          // auto-increment on
}

// The ESP32 can restart while the PCA9685, on its own supply, stays up: a brownout of the ESP32 alone,
// a crash, a watchdog, the EN button, a USB port being opened. The PCA9685 then still drives every
// servo at its last pulse. Going limp there (as a cold start does) drops the arm onto the desk, with
// the WiFi link gone too, so nobody is there to catch it.
// So read back what the PCA9685 drives and carry on from there: the pose, and which channels were
// limp. Only if it is still set up as pca_init left it (awake, auto-increment, 50 Hz); after a power
// cut it comes up asleep, all outputs off, and the arm is limp already. The 360 gripper is braked
// (90): it has no position, and one that was driving must not drive on unwatched (dead-man rule).
static bool pca_resume(float freq) {
    uint8_t reg = PCA_MODE1, mode1 = 0, pre = 0, b[4 * N];
    if (i2c_master_write_read_device(I2C_NUM, PCA_ADDR, &reg, 1, &mode1, 1, pdMS_TO_TICKS(100)) != ESP_OK) return false;
    reg = PCA_PRESCALE;
    if (i2c_master_write_read_device(I2C_NUM, PCA_ADDR, &reg, 1, &pre, 1, pdMS_TO_TICKS(100)) != ESP_OK) return false;
    if (mode1 != 0x20 || pre != pca_prescale(freq)) return false;
    reg = LED0_ON_L;
    if (i2c_master_write_read_device(I2C_NUM, PCA_ADDR, &reg, 1, b, sizeof(b), pdMS_TO_TICKS(100)) != ESP_OK) return false;
    relaxed = 0;
    for (int i = 0; i < N; i++) {
        uint8_t off_h = b[3 + 4 * i];
        if (off_h & 0x10) { relaxed |= 1 << i; continue; }      // full OFF: limp, keep the boot pose
        int pulse = b[2 + 4 * i] | ((off_h & 0x0F) << 8);
        // the middle of the pulse's step, so pca_push writes back the very same pulse
        cur[i] = tgt[i] = clampf((pulse + 0.5f - SERVOMIN) * 180.0f / (SERVOMAX - SERVOMIN), 0, 180);
    }
    if (!(relaxed & (1 << 5))) cur[5] = tgt[5] = 90.0f;
    engaged = relaxed != 0x3F;
    return true;
}

static const char *reset_name(void) {
    switch (esp_reset_reason()) {
    case ESP_RST_POWERON: return "poweron";
    case ESP_RST_EXT: return "pin";
    case ESP_RST_SW: return "software";
    case ESP_RST_PANIC: return "crash";
    case ESP_RST_INT_WDT: case ESP_RST_TASK_WDT: case ESP_RST_WDT: return "watchdog";
    case ESP_RST_DEEPSLEEP: return "sleep";
    case ESP_RST_BROWNOUT: return "brownout";
    default: return "other";
    }
}

// All 6 channels in ONE I2C transaction
static void pca_push(void) {
    uint8_t buf[1 + 4 * N];
    buf[0] = LED0_ON_L;
    for (int i = 0; i < N; i++) {
        uint16_t pulse = (uint16_t)(SERVOMIN + (cur[i] / 180.0f) * (SERVOMAX - SERVOMIN));
        buf[1 + 4 * i] = 0;
        buf[2 + 4 * i] = 0;
        buf[3 + 4 * i] = pulse & 0xFF;
        buf[4 + 4 * i] = (pulse >> 8) & 0xFF;
        if (relaxed & (1 << i)) { buf[3 + 4 * i] = 0; buf[4 + 4 * i] = 0x10; }   // OFF_H bit4 = full OFF
    }
    if (pca_write(buf, sizeof(buf)) != ESP_OK) ESP_LOGW(TAG, "i2c write failed");
}

#define UART_FD (-1)   // a command that came over USB; otherwise the TCP client's socket

static void reply(int fd, const char *s) {
    if (fd == UART_FD) uart_write_bytes(UART_NUM_0, s, strlen(s));
    else net_reply(fd, s);
}

static void handle_line(char *s, int fd) {
    if (s[0] == 'J' && s[1] == ' ') {
        float v[N];
        if (sscanf(s + 2, "%f %f %f %f %f %f", &v[0], &v[1], &v[2], &v[3], &v[4], &v[5]) == 6)
            for (int i = 0; i < N; i++) {
                float nv = clampf(v[i], lim_lo[i], lim_hi[i]);
                if (fabsf(nv - tgt[i]) > 0.05f) { if (engaged) relaxed &= ~(1 << i); }   // moving a channel wakes it
                tgt[i] = nv;
            }
    } else if (s[0] == 'L' && s[1] == ' ') {          // L <ch> <lo> <hi>: hard per-channel limits
        int i; float lo, hi;
        if (sscanf(s + 2, "%d %f %f", &i, &lo, &hi) == 3 && i >= 0 && i < N && lo <= hi) {
            lim_lo[i] = clampf(lo, 0, 180); lim_hi[i] = clampf(hi, 0, 180);
            tgt[i] = clampf(tgt[i], lim_lo[i], lim_hi[i]);
        }
    } else if (s[0] == 'R' && s[1] == ' ') {          // R <bitmask>: cut PWM on those channels
        relaxed = (uint8_t)(atoi(s + 2) & 0x3F); force_push = 1; engaged = 1;
    } else if (s[0] == 'T' && s[1] == ' ') {          // T f ms [f ms ...]: a sound on the arm's speaker
        audio_play(s + 2);
    } else if (strcmp(s, "CAPS") == 0) {               // older firmware ignores this, so no reply = no speaker
        reply(fd, audio_ready() ? "K tone boot\n" : "K boot\n");   // I2S failed at boot: the laptop plays them
    } else if (strcmp(s, "BOOT") == 0) {
        char out[64];
        snprintf(out, sizeof(out), "B %s %lld %s\n", reset_name(), (long long)(esp_timer_get_time() / 1000000),
                 held ? "held" : "limp");
        reply(fd, out);
    } else if (strncmp(s, "GET", 3) == 0) {
        char out[96];
        snprintf(out, sizeof(out), "S %.1f %.1f %.1f %.1f %.1f %.1f E%d\n",
                 cur[0], cur[1], cur[2], cur[3], cur[4], cur[5], engaged);
        reply(fd, out);
    } else if (fd == UART_FD && strncmp(s, "WIFI", 4) == 0 && (s[4] == 0 || s[4] == ' ')) {
        // Over USB only: from WiFi, a typo could cut off the very link it came over.
        if (s[4] == ' ') {
            char *ssid = s + 5, *tab = strchr(ssid, '\t');
            if (tab) *tab = 0;
            net_set_credentials(strcmp(ssid, "-") == 0 ? "" : ssid, tab ? tab + 1 : "");
        }
        char out[96];
        net_status(out, sizeof(out));
        reply(fd, out);
    } else if (fd == UART_FD && strcmp(s, "PAIR") == 0) {
        // Over USB only: the cable is the proof of being at the arm. "P -" while the radio is off.
        char out[2 + 64 + 2] = "P ";
        if (!net_pair(out + 2)) strcpy(out + 2, "-");
        strcat(out, "\n");
        reply(fd, out);
    }
}

void app_main(void) {
    esp_log_level_set("*", ESP_LOG_WARN);
    uart_driver_install(UART_NUM_0, 512, 0, 0, NULL, 0);
    i2c_init();
    held = pca_resume(50.0f);           // restarted under a live arm: keep holding it where it is
    if (held) pca_push();               // the gripper braked at once; the rest is rewritten unchanged
    else {
        pca_init(50.0f);
        relaxed = 0x3F;
        pca_push();                     // all channels OFF: servos stay limp until the UI engages them
    }
    audio_start();
    net_start();                        // after the servos are settled: joining WiFi takes a few seconds

    char line[128]; int len = 0;
    int64_t last = esp_timer_get_time();
    uint8_t rx[64];
    
    while (1) {
        // Read incoming serial commands
        // Wait at least one tick: at CONFIG_FREERTOS_HZ=100, pdMS_TO_TICKS(5) is 0, so the loop never
        // blocked, IDLE0 never ran, and the task watchdog printed a report and a backtrace onto this
        // same UART every 5 s, burying the replies to GET. One tick is 10 ms, well inside the 20 ms servo loop.
        int n = uart_read_bytes(UART_NUM_0, rx, sizeof(rx), 1);
        for (int i = 0; i < n; i++) {
            char c = (char)rx[i];
            if (c == '\n' || c == '\r') { if (len) { line[len] = 0; handle_line(line, UART_FD); len = 0; } }
            else if (len < (int)sizeof(line) - 1) line[len++] = c;
            else len = 0;
        }
        net_line_t l;
        while (net_next_line(&l)) handle_line(l.line, l.fd);
        
        // Timer loop to push updates to the servos at 50Hz
        int64_t now = esp_timer_get_time();
        if (now - last >= LOOP_US) {
            float dt = (now - last) / 1e6f, maxstep = MAX_DPS * dt;
            last = now;
            int dirty = 0;
            
            for (int i = 0; i < N; i++) {
                // --- NEW LOGIC FOR GRIPPER (Channel 5) ---
                if (i == 5) {
                    if (cur[i] != tgt[i]) {
                        cur[i] = tgt[i]; // Instant snap to target (no ramp-down lag)
                        dirty = 1;
                    }
                } 
                // --- STANDARD LOGIC FOR ALL OTHER JOINTS ---
                else {
                    float d = tgt[i] - cur[i];
                    if (fabsf(d) > 0.3f) { 
                        float step = clampf(d * 0.15f, -maxstep, maxstep); 
                        
                        if (step > 0 && step < 0.15f) step = 0.15f;
                        if (step < 0 && step > -0.15f) step = -0.15f;
                        
                        cur[i] += step; 
                        dirty = 1; 
                    }
                }
            }
            if (dirty || force_push) { pca_push(); force_push = 0; }
        }
    }
}