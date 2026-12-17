// Dummy's speaker: a MAX98357A I2S amp on the ESP32, playing tone sequences (see audio.c).
#pragma once

void audio_start(void);              // sets up I2S and the audio task; call once at boot
int audio_ready(void);               // 1 once I2S and the audio task are up (CAPS says "tone" only then)
int audio_play(const char *args);    // "f1 ms1 f2 ms2 ...": queue it, replacing what plays. 1 if any pair parsed
