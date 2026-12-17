# Dummy's sounds from a speaker on the arm

## Intent

Dummy's earcons (wake, ok, no, happy, hello, bow, sad, huh, ask, nope) play on the laptop today.
The owner wants them to come from where Dummy actually is, wherever the laptop is. Nothing else:
same sounds, same mood pitch/tempo, no new settings.

## Goals, non-goals, anti-goals

- **Goal:** every earcon plays on a speaker on the arm, over USB and over WiFi.
- **Goal:** with no arm (or old firmware), sounds still play on the laptop as now.
- **Non-goals:** speech/TTS, recordings, a volume setting, a speaker picker in the UI, sensing
  whether the servo PSU is on (with it off, the arm is silent; accepted).
- **Anti-goals:** audio must never delay the 50 Hz servo stream or the firmware's command loop;
  the mic self-mute window must stay right (Dummy must not hear his own beep as speech).

## Hardware (owner's parts: MAX98357A breakout, 8 Ω speaker, 470 µF cap)

```
MAX98357A           ESP32-WROOM
  LRC   ──[1 kΩ]──  GPIO25
  BCLK  ──[1 kΩ]──  GPIO26
  DIN   ──[1 kΩ]──  GPIO27
  VIN, GND ───────  servo PSU 5 V (measured 5.1 V), as a twisted pair; 470 µF across VIN/GND at the amp
  GAIN, SD          unconnected (9 dB, amp on, (L+R)/2)
  + / −  ─────────  speaker
```

- No separate amp-GND wire to the ESP32: the signal reference comes through the existing common
  ground at the PCA9685 (avoids a ground loop; keeps the amp's supply current off the logic ground).
- The 1 kΩ series resistors limit current into the amp's ESD diodes when the PSU is off while
  the ESP32 still drives the lines, and if the PCA9685 ground wire ever comes loose.
- GPIO25/26/27 are not strapping pins.

## Approaches considered

1. **I2S amp (MAX98357A) on the ESP32, firmware synthesises the tones** — chosen. Clean sines,
   identical over USB and WiFi, only a short tone list crosses the link. Costs a firmware change.
2. Analog amp (PAM8403) fed by an LEDC square wave — least code, but buzzer-like, and an analog
   line near the servo rail picks up hum.
3. Keep audio on the laptop and run a cable / Bluetooth speaker to the arm — no firmware, but
   only works while the laptop is near; Bluetooth latency breaks the self-mute timing.

## Design

**Firmware (`src/main.c`, maybe a new `src/audio.c`):**
- New command `T f1 ms1 f2 ms2 ...` (frequency in Hz, 0 = silence; up to ~16 pairs). Accepted on
  UART and on the logged-in TCP session. A new `T` replaces whatever is playing. No reply.
- An audio task owns the I2S peripheral (std mode, 16-bit, mono into the amp, e.g. 16 kHz). It
  renders sines with the same envelope as `hearing.py:_tone` (ramp = min(n/4, 8 ms)) at a fixed
  amplitude constant, then writes silence/stops. Command parsing only copies the tone list to
  the task (queue/notify); it never blocks on I2S.
- New query `CAPS`, answered `K tone`. Old firmware ignores it (no reply), so the server can tell
  firmware that knows `T`. The `GET` reply is **not** changed: the desktop app runs `master`, whose
  `STATE_RE` requires the line to end right after `E0|E1`, so a token there would stop it connecting.

**Server (`hearing.py` `Sounds`, `server.py`, `armlink.py` as needed):**
- `Sounds.play(name, pitch, tempo)` builds the tone list with pitch and tempo applied (the
  frequencies and durations `_tone` would use), and if the arm is connected and advertised `T`,
  sends `T ...` over the arm link; otherwise plays the WAV on the laptop as now.
- Returns the same duration either way, so `Hearing.sound`'s mute window is unchanged.
- The arm link write must be safe from the recognise thread (the servo stream writes on the
  server loop) — route it through whatever the server already uses to send lines to the arm.

**Docs:** HARDWARE.md — BOM line, wiring above, `T` and `CAPS` in the serial protocol table.

## Left to the builder

- Exact sample rate, buffer sizes, task priority/core, amplitude constant (tuned by ear after flashing).
- Tests: tone list from name/pitch/tempo, `T` line formatting, fallback to laptop with no arm /
  old firmware. Firmware verified by `./flash.sh` build, then on the bench.
- Work happens on `feat/arm-speaker`, branched from `master`.
