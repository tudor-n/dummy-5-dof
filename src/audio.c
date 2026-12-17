// Dummy's speaker. The server sends a sound as a tone list ("T 660 70 0 25 990 90": Hz and ms,
// 0 Hz = a gap), and a task of its own renders it into a MAX98357A over I2S. The tones match
// hearing.py's _tone: a sine per tone, its phase from 0, a linear fade in and out of
// min(n/4, 8 ms) samples; louder (AMP), as tuned on the bench. Command handling only copies the
// list into a one-slot queue, so a sound never holds up the servo loop; a new sound cuts off the
// one playing. What to play is the server's business: hearing.tone_line lifts the low sounds the
// small speaker can't play, and applies the mood's pitch and tempo.
#include <math.h>
#include <stdlib.h>
#include <stdint.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/queue.h"
#include "driver/i2s_std.h"
#include "esp_log.h"
#include "audio.h"

#define PIN_BCLK   26            // MAX98357A BCLK
#define PIN_WS     25            // MAX98357A LRC
#define PIN_DOUT   27            // MAX98357A DIN
#define SR         16000         // samples per second, as hearing.py's SR
#define AMP        (0.90f * 32767.0f)   // tuned by ear on the bench (the laptop plays at 0.22)
#define MAX_TONES  16            // fits a 128-byte command line
#define MAX_HZ     (SR / 2 - 1)  // above Nyquist a tone would alias: clamped
#define MAX_MS     5000          // one tone at most this long: clamped
#define CHUNK      256           // samples per I2S write (16 ms). A new sound is noticed between chunks,
                                 // then the I2S DMA queue (6 x 240 samples, ~90 ms) still plays out
#define CUT        32            // samples (2 ms) to fade a cut-off tone to zero, so it doesn't click

typedef struct { int n; uint16_t f[MAX_TONES]; uint16_t ms[MAX_TONES]; } seq_t;

static const char *TAG = "AUDIO";
static i2s_chan_handle_t tx;
static QueueHandle_t q;

static void write_samples(const int16_t *b, int m) {
    size_t wrote;
    i2s_channel_write(tx, b, m * sizeof(int16_t), &wrote, portMAX_DELAY);
}

static void audio_task(void *arg) {
    static int16_t buf[CHUNK];
    seq_t s, next;
    int16_t last = 0;            // the last sample written: where a cut-off tone fades from
    while (1) {
        xQueueReceive(q, &s, portMAX_DELAY);
    restart:
        for (int t = 0; t < s.n; t++) {
            int n = (int)((int64_t)SR * s.ms[t] / 1000);
            int ramp = n / 4 < SR * 8 / 1000 ? n / 4 : SR * 8 / 1000;
            float w = 2.0f * (float)M_PI * s.f[t] / SR;
            for (int i0 = 0; i0 < n; i0 += CHUNK) {
                if (xQueueReceive(q, &next, 0) == pdTRUE) {
                    for (int k = 0; k < CUT; k++) buf[k] = (int16_t)((int32_t)last * (CUT - 1 - k) / (CUT - 1));
                    write_samples(buf, CUT); last = 0;
                    s = next; goto restart;
                }
                int m = n - i0 < CHUNK ? n - i0 : CHUNK;
                for (int k = 0; k < m; k++) {
                    int i = i0 + k;
                    float a = s.f[t] ? sinf(w * i) : 0.0f;
                    if (ramp) {
                        if (i < ramp) a *= (float)i / (ramp - 1 > 0 ? ramp - 1 : 1);
                        else if (i >= n - ramp) a *= (float)(n - 1 - i) / (ramp - 1 > 0 ? ramp - 1 : 1);
                    }
                    buf[k] = (int16_t)(a * AMP);
                }
                write_samples(buf, m); last = buf[m - 1];
            }
        }
    }
}

void audio_start(void) {
    i2s_chan_config_t cc = I2S_CHANNEL_DEFAULT_CONFIG(I2S_NUM_AUTO, I2S_ROLE_MASTER);
    cc.auto_clear = true;                     // nothing to send: zeros, so the speaker is silent
    if (i2s_new_channel(&cc, &tx, NULL) != ESP_OK) { ESP_LOGE(TAG, "no I2S channel"); return; }
    i2s_std_config_t sc = {
        .clk_cfg = I2S_STD_CLK_DEFAULT_CONFIG(SR),
        .slot_cfg = I2S_STD_PHILIPS_SLOT_DEFAULT_CONFIG(I2S_DATA_BIT_WIDTH_16BIT, I2S_SLOT_MODE_MONO),
        .gpio_cfg = { .mclk = I2S_GPIO_UNUSED, .bclk = PIN_BCLK, .ws = PIN_WS, .dout = PIN_DOUT,
                      .din = I2S_GPIO_UNUSED, .invert_flags = { 0 } },
    };
    if (i2s_channel_init_std_mode(tx, &sc) != ESP_OK || i2s_channel_enable(tx) != ESP_OK) {
        ESP_LOGE(TAG, "I2S setup failed"); return;
    }
    q = xQueueCreate(1, sizeof(seq_t));
    if (q && xTaskCreatePinnedToCore(audio_task, "audio", 4096, NULL, 5, NULL, 1) != pdPASS) {
        ESP_LOGE(TAG, "no audio task"); vQueueDelete(q); q = NULL;
    }
}

int audio_ready(void) { return q != NULL; }

int audio_play(const char *args) {
    if (!q) return 0;
    seq_t s = { 0 };
    const char *p = args;
    while (s.n < MAX_TONES) {
        char *e1, *e2;
        long f = strtol(p, &e1, 10); if (e1 == p) break;
        long ms = strtol(e1, &e2, 10); if (e2 == e1) break;
        s.f[s.n] = (uint16_t)(f < 0 ? 0 : f > MAX_HZ ? MAX_HZ : f);       // clamped, not refused: the
        s.ms[s.n] = (uint16_t)(ms < 0 ? 0 : ms > MAX_MS ? MAX_MS : ms);   // server has muted the mic for it
        s.n++; p = e2;
    }
    if (!s.n) return 0;
    xQueueOverwrite(q, &s);
    return 1;
}
