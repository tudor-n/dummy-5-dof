# Arm Speaker Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Dummy's earcons play on a MAX98357A + 8 Ω speaker wired to the ESP32, over USB and WiFi, falling back to the laptop when the arm can't play them.

**Architecture:** The firmware gains a `T f ms f ms …` command rendered by its own I2S audio task, and a `CAPS` query answered `K tone`. The server asks `CAPS` once per connect; `hearing.Sounds.play` turns a sound into a `T` line and hands it to a server callback that writes it on the event loop, or plays the WAV on the laptop as now.

**Tech Stack:** ESP-IDF 5.5 (`driver/i2s_std.h`, FreeRTOS), Python 3 (`server.py`, `hearing.py`), tests as plain `test_*.py` scripts run with `~/.local/share/dummy/venv/bin/python test_x.py` (no pytest installed; `test_serial.py` runs every `test_*` function, `test_voice.py`'s `main()` collects every `test_*` function too).

**Spec:** `docs/superpowers/specs/2026-12-17-arm-speaker-design.md`

## Global Constraints

- Work in `/home/tudor/dev/RobotArmControl-arm-speaker` on branch `feat/arm-speaker` (from `master`).
- Never use PlatformIO; build firmware with `./flash.sh --build`, flash with `./flash.sh`.
- No `Co-Authored-By` trailer in commits.
- The `GET` reply `S a0 … a5 E<0|1>\n` must stay byte-for-byte as it is (the desktop app runs `master`, whose `STATE_RE` needs it).
- I2S pins: BCLK GPIO26, LRC/WS GPIO25, DIN/DOUT GPIO27. Sample rate 16000 Hz, 16-bit, mono.
- Tone envelope and amplitude match `hearing._tone`: linear ramp of `min(n // 4, int(SR * 0.008))` samples in and out per tone, phase restarting at 0 each tone, amplitude `0.22 * 32767`.
- Command lines must fit `NET_LINE_MAX` / the UART buffer: under 128 bytes including `\n`. At most 16 tone pairs.
- Audio must never block `handle_line` or the 50 Hz servo loop.
- No new settings, no UI changes.

## Review Focus

- **New firmware with the `master` server (the desktop app):** the app must still connect; nothing about `GET` changes (Task 1 keeps it, existing `test_parse_state_*` tests pin the format).
- **Old firmware with the new server:** `CAPS` gets no answer, connect still succeeds, sounds stay on the laptop (test in Task 2).
- **The wake chime fires from Hearing's recognise thread:** the write to the arm must happen on the event loop, never on that thread, or a failing write runs `link_lost` off-loop (test in Task 2).
- **Link lost between connect and the sound:** `arm_play` returns False and the laptop plays it (test in Task 2).
- **Slow mood tempo stretches the line:** every sound at pitch 0.5–2 and tempo 0.5–2 must still fit in 128 bytes (test in Task 3).

---

### Task 1: Firmware plays tones and answers CAPS

**Files:**
- Create: `src/audio.h`, `src/audio.c`
- Modify: `src/main.c` (header comment, `handle_line`, `app_main`)
- Modify: `docs/HARDWARE.md` (BOM table, Wiring, Serial protocol table)

**Interfaces:**
- Produces (firmware protocol, used by Tasks 2–3):
  - `T f1 ms1 [f2 ms2 …]` — integers; `f = 0` is silence; up to 16 pairs; replaces whatever is playing; no reply. Accepted on UART and logged-in TCP.
  - `CAPS` — replies `K tone\n`. Accepted on UART and TCP.
- Produces (C): `void audio_start(void);` and `int audio_play(const char *args);` (returns 1 when at least one pair parsed and was queued, else 0).

- [ ] **Step 1: Write `src/audio.h` / `src/audio.c`**

  - `audio_start()`: create an I2S std TX channel, master, `I2S_NUM_AUTO`, with `auto_clear = true` (underflow sends zeros, so idle is silent); `I2S_STD_CLK_DEFAULT_CONFIG(16000)`, `I2S_STD_PHILIPS_SLOT_DEFAULT_CONFIG(I2S_DATA_BIT_WIDTH_16BIT, I2S_SLOT_MODE_MONO)`, pins above, `mclk`/`din` unused; enable it. Create a length-1 FreeRTOS queue of `struct { int n; uint16_t f[16]; uint16_t ms[16]; }` and a task pinned to core 1, priority 5, 4096-byte stack.
  - `audio_play(args)`: parse pairs with `strtol` until the string ends or 16 pairs; `xQueueOverwrite` the sequence. Never blocks.
  - Task: `xQueueReceive(…, portMAX_DELAY)`; render each tone in 256-sample chunks (sine via `sinf`, envelope per Global Constraints) and `i2s_channel_write(…, portMAX_DELAY)`; before each chunk, `xQueueReceive(…, 0)` — if a new sequence arrived, drop the current one and start the new one.
  - Pins, rate, amplitude, max pairs as `#define`s at the top of `audio.c` with one-line comments.

- [ ] **Step 2: Wire into `src/main.c`**

  - `handle_line`: `else if (s[0] == 'T' && s[1] == ' ') audio_play(s + 2);` and `else if (strcmp(s, "CAPS") == 0) reply(fd, "K tone\n");` — neither gated on `fd == UART_FD`.
  - `app_main`: call `audio_start()` after `pca_push()` and before `net_start()`.
  - Add `T …` and `CAPS` lines to the protocol comment at the top. Do not touch the `GET` branch.

- [ ] **Step 3: Build**

  Run: `./flash.sh --build`
  Expected: build completes with no errors and no new warnings from `audio.c` / `main.c`.

- [ ] **Step 4: Document in `docs/HARDWARE.md`**

  - BOM: row `MAX98357A + 8 Ω speaker` — "I2S class-D amp for Dummy's sounds. Powered from the servo PSU's 5 V".
  - Wiring: the spec's wiring block and its three bullets (twisted VIN/GND pair to the PSU with 470 µF at the amp; no separate amp-GND wire to the ESP32 — reference comes through the PCA9685 common ground; 1 kΩ series on the three signal lines). Note that with the servo PSU off the arm is silent.
  - Serial protocol table: rows for `T f ms [f ms …]` ("Plays a tone sequence on the arm's speaker; f 0 = silence; a new T cuts the old one off; up to 16 pairs") and `CAPS` ("Replies `K tone`. Firmware older than this ignores it").

- [ ] **Step 5: Commit**

```bash
git add src/audio.h src/audio.c src/main.c docs/HARDWARE.md
git commit -m "feat(firmware): a speaker on the arm: T plays a tone sequence over I2S, CAPS says so"
```

---

### Task 2: Server learns what the firmware can do and sends tones on the loop

**Files:**
- Modify: `server.py` (`State` class ~line 316, `connect_serial` ~2663, `start_reader` ~2685, new `arm_play` next to `ser_write` ~1168)
- Test: `test_serial.py`

**Interfaces:**
- Consumes: firmware `CAPS` → `K tone\n` (Task 1).
- Produces: `S.arm_caps: set[str]` (empty when unknown/old firmware), set on every successful `connect_serial`; `arm_play(line: bytes) -> bool` — True when the line was handed to the arm (the caller must then not play it locally), False when there is no link, no `"tone"` capability, or no `LOOP`.

- [ ] **Step 1: Write the failing tests in `test_serial.py`**

  Add `import asyncio` to `test_serial.py` if it isn't there. Extend `FakePort` with an optional `caps=b""` reply, returned by `read` once `b"CAPS\n"` is in `writes`. Then:

```python
def test_handshake_reads_what_the_firmware_can_do():
    fake = FakePort(answer=REPLY, caps=b"K tone\n")
    ser, pose = connect(fake)
    assert ser is fake and S.S.arm_caps == {"tone"}
    fake.close()

def test_old_firmware_without_caps_still_connects_and_has_no_tone():
    fake = FakePort(answer=REPLY)
    t = time.time(); ser, pose = connect(fake)
    assert ser is fake and pose == [90.0, 16.0, 10.0, 72.0, 90.0, 100.0]
    assert S.S.arm_caps == set() and time.time() - t < 2.0
    fake.close()

def test_arm_play_needs_a_link_and_tone_firmware():
    fake = FakePort(); S.S.ser = fake; S.LOOP = asyncio.new_event_loop()
    try:
        S.S.arm_caps = set();    assert S.arm_play(b"T 660 70\n") is False
        S.S.ser = None; S.S.arm_caps = {"tone"}; assert S.arm_play(b"T 660 70\n") is False
        assert fake.writes == []
    finally: S.LOOP.close(); S.LOOP = None; S.S.ser = None; S.S.arm_caps = set()

def test_arm_play_from_another_thread_writes_on_the_loop():
    fake = FakePort(); S.S.ser = fake; S.S.arm_caps = {"tone"}
    loop = asyncio.new_event_loop(); S.LOOP = loop; got = []
    try:
        t = threading.Thread(target=lambda: got.append(S.arm_play(b"T 660 70\n"))); t.start(); t.join()
        assert got == [True] and fake.writes == []          # nothing written from the thread
        loop.run_until_complete(asyncio.sleep(0.05))
        assert fake.writes == [b"T 660 70\n"]
    finally: loop.close(); S.LOOP = None; S.S.ser = None; S.S.arm_caps = set()
```

- [ ] **Step 2: Run the tests to verify they fail**

  Run: `~/.local/share/dummy/venv/bin/python test_serial.py`
  Expected: FAIL (`FakePort` has no `caps`, `S.arm_caps` / `S.arm_play` don't exist).

- [ ] **Step 3: Implement**

  - `State`: `arm_caps = set()`.
  - `connect_serial`: once `parse_state` succeeds and before `start_reader`, write `b"CAPS\n"` and read for up to `CAPS_S = 0.6` s matching `CAPS_RE = re.compile(rb"K ([a-z ]*)\r?\n")`; set `S.arm_caps = set(m.group(1).decode().split())` or `set()`.
  - `start_reader`: also skip lines starting `"K "` when logging.
  - `arm_play(line)`: False unless `S.ser is not None and "tone" in S.arm_caps and LOOP is not None`. If `asyncio.get_running_loop()` is `LOOP` (catch the RuntimeError a thread without a loop raises), return `ser_write(line)`; otherwise `LOOP.call_soon_threadsafe(ser_write, line)` and return True.

- [ ] **Step 4: Run the whole serial suite**

  Run: `~/.local/share/dummy/venv/bin/python test_serial.py`
  Expected: all pass, including the existing `test_parse_state_*` and handshake tests.

- [ ] **Step 5: Commit**

```bash
git add server.py test_serial.py
git commit -m "feat(server): ask the arm what it can do (CAPS), and send it tones from any thread"
```

---

### Task 3: Sounds go to the arm, the laptop when it can't

**Files:**
- Modify: `hearing.py` (`_tone` neighbour: new `tone_line`; `Sounds.__init__`/`play`; `Hearing.__init__` and the `Sounds()` call in `_recognise`)
- Modify: `server.py` (`Hearing(...)` call ~line 1596)
- Test: `test_voice.py`

**Interfaces:**
- Consumes: `arm_play(line: bytes) -> bool` (Task 2).
- Produces: `tone_line(name: str, pitch: float = 1.0, tempo: float = 1.0) -> tuple[bytes, float]` — the `T` line and its duration in seconds, identical to `_tone(SOUNDS[name], pitch=pitch, tempo=tempo)[1]`; `Sounds(arm_tone=None)`; `Hearing(settings, log, on_event, save, arm_tone=None)`.

- [ ] **Step 1: Write the failing tests in `test_voice.py`**

```python
def test_tone_line_is_the_sound_as_a_T_command():
    line, dur = H.tone_line("wake")
    assert line == b"T 660 70 0 25 990 90\n"
    assert dur == H._tone(H.SOUNDS["wake"])[1]

def test_tone_line_carries_pitch_and_tempo():
    line, dur = H.tone_line("wake", pitch=1.5, tempo=2.0)
    assert line == b"T 990 35 0 12 1485 45\n"           # round(), so 12.5 ms -> 12
    assert dur == H._tone(H.SOUNDS["wake"], pitch=1.5, tempo=2.0)[1]

def test_every_sound_fits_the_arms_line_at_any_mood():
    for name in H.SOUNDS:
        for p in (0.5, 1.0, 2.0):
            for t in (0.5, 1.0, 2.0):
                line, _ = H.tone_line(name, p, t)
                assert len(line) < 128 and line.count(b" ") // 2 <= 16, (name, p, t, line)

@contextlib.contextmanager
def _no_laptop_player(popen):
    real_popen, real_which = H.subprocess.Popen, H.shutil.which
    H.subprocess.Popen = lambda *a, **k: popen.append(a); H.shutil.which = lambda n: "/usr/bin/pw-play"
    try: yield
    finally: H.subprocess.Popen, H.shutil.which = real_popen, real_which

def test_a_sound_goes_to_the_arm_when_it_takes_it():
    sent, popen = [], []
    with _no_laptop_player(popen):
        s = H.Sounds(arm_tone=lambda b: sent.append(b) or True)
        assert s.play("ok") == H.tone_line("ok")[1]
    assert sent == [H.tone_line("ok")[0]] and popen == []

def test_a_sound_plays_on_the_laptop_when_the_arm_cant():
    popen = []
    with _no_laptop_player(popen):
        for arm in (None, lambda b: False, lambda b: 1 / 0):
            popen.clear(); H.Sounds(arm_tone=arm).play("ok")
            assert len(popen) == 1, arm

def test_hearing_hands_its_arm_tone_to_its_sounds():
    f = lambda b: True
    h = H.Hearing({}, lambda *a: None, lambda ev: None, lambda s: None, arm_tone=f)
    assert h.arm_tone is f
```


- [ ] **Step 2: Run the tests to verify they fail**

  Run: `~/.local/share/dummy/venv/bin/python test_voice.py`
  Expected: FAIL (`tone_line` not defined, `Sounds` takes no `arm_tone`).

- [ ] **Step 3: Implement**

  - `tone_line`: frequencies `round(f * pitch)` (0 stays 0), durations `round(ms / tempo)`; duration in seconds computed exactly as `_tone` counts samples (`sum(int(SR * ms / 1000 / tempo)) / SR`), without synthesising audio.
  - `Sounds.__init__(self, arm_tone=None)`: store it. `play`: if `self.arm_tone`, call it with `tone_line(...)[0]` inside `try`; True → return `tone_line(...)[1]`; False or exception → the existing laptop path, unchanged.
  - `Hearing.__init__(..., arm_tone=None)` stores `self.arm_tone`; `_recognise` creates `Sounds(arm_tone=self.arm_tone)`.
  - `server.py`: `Hearing(s, log, voice_from_thread, voice_save, arm_tone=arm_play)`.

- [ ] **Step 4: Run the suites**

  Run: `~/.local/share/dummy/venv/bin/python test_voice.py && ~/.local/share/dummy/venv/bin/python test_serial.py && ~/.local/share/dummy/venv/bin/python test_life_server.py`
  Expected: all pass (`test_a_reaction_sound_is_pitched_by_mood` still sees the pitched sound).

- [ ] **Step 5: Commit**

```bash
git add hearing.py server.py test_voice.py
git commit -m "feat(voice): Dummy's sounds play on his own speaker, the laptop's when he can't"
```

---

### Task 4: Bench check (with the owner)

- [ ] **Step 1:** Owner flashes: `./flash.sh` (arm on USB).
- [ ] **Step 2:** Over USB, `printf 'CAPS\n'` / `T 660 70 0 25 990 90` through the server (or a serial terminal): expect `K tone` and the wake chime from the arm's speaker.
- [ ] **Step 3:** Run this branch's server, say "Dummy" then "good boy": wake chime and happy jingle from the arm, nothing from the laptop; the dance still happens on time (servo stream not delayed).
- [ ] **Step 4:** Switch to WiFi (unplug USB, phone charger): same sounds from the arm.
- [ ] **Step 5:** Tune `AMP` in `audio.c` by ear if too loud/quiet; rebuild, reflash, commit the value.
