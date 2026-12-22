// How a joint moves between two servo updates, and when the updates happen. Plain C with nothing
// from the ESP32 in it, so test_motion.py can compile it on a PC and replay a whole move through it.
#pragma once
#include <math.h>
#include <stdint.h>

#define SERVOMIN       150   // 0 deg   (same as your code)
#define SERVOMAX       500   // 180 deg
#define MAX_DPS        180.0f   // firmware-side speed safety cap
#define LOOP_US        20000    // 50 Hz
#define SMOOTH_S       0.09f    // how far behind the server's stream a joint runs: rounds its corners off.
                                // Shorter is quicker, but the base's swing in a gesture gets harsher
#define SETTLE_DEG     0.05f    // closer than this is there (the stream itself comes in 0.1 deg steps)

// The next position, dt seconds on. The server's stream already speeds up and slows down gently; this
// only rounds it off. It scales with dt, so an update that comes late doesn't change the speed, and it
// goes all the way to the target. It used to creep the last degree and stop up to 0.3 deg short.
static inline float motion_step(float cur, float tgt, float dt) {
    float d = tgt - cur, cap = MAX_DPS * dt;
    if (fabsf(d) <= SETTLE_DEG) return tgt;
    float s = d * (1.0f - expf(-dt / SMOOTH_S));
    return cur + (s > cap ? cap : (s < -cap ? -cap : s));
}

// Is a servo update due? The main loop wakes on the 10 ms FreeRTOS tick. Asking "have 20 ms gone by?"
// there is a coin toss: a few microseconds short and the update came at 30 ms instead. So it counts
// as due from half a tick early, which lands on every second tick.
static inline int motion_due(int64_t now, int64_t last) { return now - last >= LOOP_US - 5000; }

// Rounds down, on purpose: the servo zeros in config.json were measured with it, and rounding to the
// nearest would shift every joint by up to half a step (1.2 mm at the tool, for the base).
static inline uint16_t motion_pulse(float deg) {
    return (uint16_t)(SERVOMIN + (deg / 180.0f) * (SERVOMAX - SERVOMIN));
}
