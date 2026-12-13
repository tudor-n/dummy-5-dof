# DUMMY's life, Part A (life, mood, modes) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** DUMMY moves on his own (modes Off / Dozing / Always awake), has a mood that lasts (praise score, energy from the time of day, attention need, a grudge field for later), remembers across restarts, and every reaction is varied and shaped by that mood.

**Architecture:** A new pure module `life.py` (no arm, injected clock and random source, like `FollowController`) holds the mood and decides behaviours. `gestures.py` gains idle and flourish gestures plus keyframe jitter. `server.py` gets thin glue: it feeds events into `Life`, checks the safety gates, and runs what `Life` returns through the existing gesture runner (`voice_gesture` / `run_gesture` as `S.voice_task`) and `park()`. Settings sit with the personality settings in `voice.json`. The mood is saved in `life_state.json`.

**Tech Stack:** Python 3 asyncio (aiohttp server), plain-ES5 `voice_panel.js`, tests as plain `test_*.py` files with their own `main()` runner (pytest is not installed).

**Spec:** `docs/superpowers/specs/2026-12-12-dummy-life-design.md` (Part A, plus the "Decided calls" and the hand rules under Part B, which Part A's hand check already implements).

## Global Constraints

- Work in the worktree `/home/tudor/dev/RobotArmControl-life`, branch `feat/dummy-life` (based on `origin/master` e8ba4f4). Never touch `/home/tudor/dev/RobotArmControl`: other sessions have uncommitted work there.
- Run tests with `/home/tudor/dev/RobotArmControl/.venv/bin/python <test file>` from the worktree. The `sys.prefix` RuntimeWarning it prints is harmless. Each test file ends with the same `main()` runner as `test_gestures.py` (it collects `test_*` functions and prints `N/N passed`).
- Commits: no `Co-Authored-By` trailer (Tudor's rule for this repo). Conventional style as in the log: `feat(life): ...`, `test(life): ...`, `docs(life): ...`.
- `life.py` is pure: no `server`, no asyncio, no serial, no wall-clock calls except through the injected `clock` / `wall` callables, randomness only through the injected `random.Random`.
- Every unprompted move goes through `voice_gesture` (with its `gesture_check()` and `plan()` checks) or `park()` / the new `rise()`, and runs as `S.voice_task` so STOP, manual control, another command, follow, voice off and losing the link cancel it.
- Life never turns Live on, never un-limps an arm joint (0x0F), and never moves with no page open (`S.clients` empty).
- No unprompted motion with a hand in view, during a pick, during follow, while a pick waits for yes (`S.voice_ask`), while holding something (`S.held`), within 30 s of manual control, or with Live off.
- A real task is never refused because of mood. Mood only changes size, tempo, variant and earcon pitch.
- Modes: `off`, `dozing` (default), `awake`. Starting values from the spec: score half-life 8 h, grudge half-life 2 h, manual hush 30 s, idle gap about every 1-3 min (setting `idle_every`, default 120 s, randomized ×0.5-1.5).
- `voice_panel.js` is ES5 for the Android 4.2 WebView: absolute layout, `txt()` / `tog()` / `A.cls()` dirty writes, no CSS grid, transitions or `gap`.
- Keep `server.py` changes small, grouped near the existing personality block, so the merge with `feat/appy-link` and the WiFi fix stays easy.

## Review Focus

1. **The arm is limp or relaxed** (after "relax", or at boot, `S.limp & 0x0F`): life must do nothing at all, not even a rise. A person expects a relaxed arm to stay down. Pinned in Task 5 (`test_life_never_moves_a_limp_arm`).
2. **The last page closes during a life move:** the move is cancelled where it is, and nothing new starts. Pinned in Task 5 (`test_closing_the_last_page_cancels_and_blocks_life`).
3. **No hand tracking** (no camera, mediapipe missing, tracker error, stale observation): no unprompted motion, the page says why, spoken reactions still work. Pinned in Task 5 (`test_no_hand_tracking_means_no_unprompted_motion_but_reactions_work`).
4. **A missing, corrupt or future-dated `life_state.json`** (a clock change, or a file from a newer version): defaults, no crash, no negative-time decay blow-up. Pinned in Task 1 (`test_load_survives_garbage_and_a_clock_that_went_back`).
5. **Holding something, or a pick waiting for "yes":** no life moves, so a held object is never waved around. Pinned in Task 5 (`test_no_life_moves_while_holding_or_asking`).

---

### Task 1: The mood (`life.py`, part 1)

**Files:**
- Create: `life.py`
- Create: `test_life.py`
- Modify: `.gitignore` (add `life_state.json`)

**Interfaces:**
- Produces:
  - `class Mood` with `__init__(self, clock=time.time, wall=datetime.now)`.
  - Attributes: `score: float` (-1..1), `grudge: float` (0..1), `last_touch: float` (epoch s of the last interaction), `greeted: str` (ISO date of the last first-of-day greeting, `""` if none), `events: collections.deque(maxlen=20)` of `{"t": float, "what": str, "effect": str}`.
  - `Mood.feed(kind: str) -> None`, with `kind` in `"praise"`, `"scold"`, `"thanks"`, `"hello"`, `"command"`, `"appy_tease"`, `"appy_praise"`. It decays first, then applies `MOOD_EFFECT[kind]`, sets `last_touch`, and appends an event.
  - `Mood.score_now() -> float` and `Mood.grudge_now() -> float`, decayed to now. They don't mutate.
  - `Mood.energy(quiet: tuple[int, int]) -> float` (0..1).
  - `Mood.attention() -> float` (0..1).
  - `Mood.size_mult(quiet) -> float` and `Mood.tempo_mult(quiet) -> float`.
  - `Mood.pitch(quiet) -> float`.
  - `Mood.dump() -> dict` and `Mood.load(d: dict) -> None`.
  - `Mood.snapshot(quiet) -> dict` with keys `score`, `energy`, `attention`, `grudge`, `events` (newest first, each `{"t", "what", "effect"}`).
  - Module constants: `SCORE_HALF_LIFE_S = 8 * 3600`, `GRUDGE_HALF_LIFE_S = 2 * 3600`, `ATTENTION_FULL_S = 1800`, `MOOD_EFFECT = {"praise": ("score", +0.25), "scold": ("score", -0.3), "thanks": ("score", +0.1), "hello": ("score", +0.05), "command": None, "appy_tease": ("grudge", +0.2), "appy_praise": ("grudge", -0.15)}`.
  - `in_quiet(hour: int, quiet: tuple[int, int]) -> bool`. It wraps midnight: `(23, 8)` contains 23, 0 and 7, but not 8.

- [ ] **Step 1: Write the failing tests in `test_life.py`** (with a fake clock: `t = [1_000_000.0]; clock = lambda: t[0]`, and a fixed `wall` returning a `datetime` at a chosen hour):

```python
def test_praise_lifts_and_scold_drops_the_score_within_bounds():
    m = mood(); m.feed("praise"); assert abs(m.score_now() - 0.25) < 1e-9
    for _ in range(10): m.feed("praise")
    assert m.score_now() == 1.0
    for _ in range(20): m.feed("scold")
    assert m.score_now() == -1.0

def test_score_halves_in_eight_hours_and_grudge_in_two():
    m = mood(); m.feed("praise"); m.feed("appy_tease")
    t[0] += 8 * 3600; assert abs(m.score_now() - 0.125) < 1e-6
    m2 = mood(); m2.feed("appy_tease"); t[0] += 2 * 3600; assert abs(m2.grudge_now() - 0.1) < 1e-6

def test_appy_teasing_never_touches_the_score():
    m = mood(); m.feed("appy_tease"); assert m.score_now() == 0.0 and m.grudge_now() > 0

def test_quiet_hours_wrap_midnight():
    assert in_quiet(23, (23, 8)) and in_quiet(0, (23, 8)) and in_quiet(7, (23, 8)) and not in_quiet(8, (23, 8))
    assert in_quiet(14, (13, 15)) and not in_quiet(15, (13, 15))

def test_energy_is_low_in_quiet_hours_and_high_late_morning():
    assert mood(hour=2).energy((23, 8)) <= 0.3
    assert mood(hour=11).energy((23, 8)) >= 0.8

def test_attention_need_grows_while_ignored_and_resets_on_any_interaction():
    m = mood(); m.feed("command"); assert m.attention() == 0.0
    t[0] += 900; assert abs(m.attention() - 0.5) < 1e-6
    t[0] += 5000; assert m.attention() == 1.0
    m.feed("command"); assert m.attention() == 0.0

def test_mood_shapes_size_and_tempo_monotonically_and_within_bounds():
    hi, lo = mood(hour=11), mood(hour=11)
    for _ in range(4): hi.feed("praise"); lo.feed("scold")
    assert hi.size_mult((23, 8)) > lo.size_mult((23, 8))
    assert 0.6 <= lo.size_mult((23, 8)) and hi.size_mult((23, 8)) <= 1.2
    assert mood(hour=2).tempo_mult((23, 8)) < mood(hour=11).tempo_mult((23, 8))
    assert 0.6 <= mood(hour=2).tempo_mult((23, 8)) and mood(hour=11).tempo_mult((23, 8)) <= 1.2
    assert 0.85 <= lo.pitch((23, 8)) < hi.pitch((23, 8)) <= 1.15

def test_dump_and_load_round_trip_and_keep_decaying_across_a_restart():
    m = mood(); m.feed("praise"); d = m.dump()
    t[0] += 8 * 3600; m2 = mood(); m2.load(d)
    assert abs(m2.score_now() - 0.125) < 1e-6 and m2.events[-1]["what"] == "praise"

def test_load_survives_garbage_and_a_clock_that_went_back():
    m = mood(); m.load({"score": "x", "events": 5}); assert m.score_now() == 0.0
    m = mood(); m.load({"score": 0.5, "score_t": t[0] + 3600}); assert m.score_now() == 0.5   # a future stamp: no growth, no crash
    m = mood(); m.load({"score": 7}); assert m.score_now() == 1.0

def test_every_mood_change_is_logged_with_its_effect():
    m = mood(); m.feed("praise"); m.feed("appy_tease")
    whats = [e["what"] for e in m.snapshot((23, 8))["events"]]
    assert whats[:2] == ["appy_tease", "praise"] and m.snapshot((23, 8))["events"][0]["effect"] == "grudge+"
```

- [ ] **Step 2: Run them and see them fail.** Run `/home/tudor/dev/RobotArmControl/.venv/bin/python test_life.py`. Expected: an ImportError / every test ERROR (`life` doesn't exist).

- [ ] **Step 3: Implement `Mood` and `in_quiet` in `life.py`.** Store each decaying value as `(value, stamp)`. `score_now = v * 0.5 ** (max(0, now - stamp) / half_life)`, so a future stamp counts as zero elapsed. `load()` coerces each field with try/except to its default and clamps it to range. `energy` is a time-of-day curve: inside quiet hours 0.2. Outside them it rises from 0.5 at the end of quiet hours to 0.9 at 11:00, then falls to 0.7 at 15:00 and 0.5 by the start of quiet hours. Add a recency boost of up to +0.1 for an interaction in the last 10 min, capped at 1. `effect` strings: `"score+"`, `"score-"`, `"grudge+"`, `"grudge-"`, or `""` for a plain `command`. Plain commands don't go in `events`, so the list stays about mood. They only reset `last_touch`. The exact `size_mult` / `tempo_mult` / `pitch` formulas are the builder's, within the tested bounds and directions (score and energy both raise size and tempo; pitch follows score and energy).

- [ ] **Step 4: Run the tests and see them pass.** Run the same command. Expected: `10/10 passed`.

- [ ] **Step 5: Commit.**
```bash
git add life.py test_life.py .gitignore
git commit -m "feat(life): DUMMY's mood - a praise score, energy from the hour, attention, a grudge, saved across restarts"
```

---

### Task 2: Idle and flourish gestures, and variety (`gestures.py`)

**Files:**
- Modify: `gestures.py`
- Test: `test_gestures.py` (the planner half)

**Interfaces:**
- Produces:
  - New `GESTURES` entries: `"breathe"` (a slow few-degree wrist pitch, down 4 then back, about 2.5 s in all), `"glance"` (base ±12° one way, hold about 0.6 s, back), `"fidget"` (roll ±12° twice, quick), `"perk"` (an excited little bounce: head up -8, down +6, up -6, home, quick), `"yawn"` (head up slowly -10, hold, sag down +12 slowly, home). Add `TEMPO` for `"breathe": 0.4` and `"yawn": 0.4`, plus `DONE` / `VERB` entries for each (`"breathed"`/`"breathe"`, `"glanced around"`/`"glance around"`, `"fidgeted"`/`"fidget"`, `"perked up"`/`"perk up"`, `"yawned"`/`"yawn"`).
  - `vary(names: tuple[str, ...], rng: random.Random, amount: float = 0.12) -> list[tuple[float, dict]]`: the keyframes of each named gesture, one after another. Every offset and every duration is scaled by its own factor drawn from `[1 - amount, 1 + amount]`. A `{}` keyframe (home) stays `{}`, and `"grip"` offsets are never jittered (the clap has to stay symmetric).
  - `plan(name, home, joints, tip_z, floor_z, size=1.0, clap=True, frames=None)`: when `frames` is given, it plans those keyframes instead of `GESTURES[name]`. `name` is still used for nothing but messages. Everything else is unchanged.

- [ ] **Step 1: Write the failing tests** in the planner half of `test_gestures.py` (and add them to its runner):

```python
def test_the_new_idle_gestures_fit_at_the_start_pose_and_end_home():
    for name in ("breathe", "glance", "fidget", "perk", "yawn"):
        steps, scale, why = plan(name)
        assert steps and scale == 1.0, (name, why)
        assert steps[-1][1][:5] == START[:5]

def test_idle_gestures_are_small():
    for name in ("breathe", "glance", "fidget"):
        for _, o in G.GESTURES[name]: assert all(abs(v) <= 15 for k, v in o.items()), name

def test_vary_jitters_offsets_and_times_but_keeps_home_and_the_clap():
    import random
    a = G.vary(("dance",), random.Random(1)); b = G.vary(("dance",), random.Random(2))
    assert a != b and len(a) == len(G.GESTURES["dance"])
    for (t0, o0), (t1, o1) in zip(G.GESTURES["dance"], a):
        assert 0.88 * t0 - 1e-9 <= t1 <= 1.12 * t0 + 1e-9 and set(o0) == set(o1)
        if "grip" in o0: assert o1["grip"] == o0["grip"]
        if not o0: assert o1 == {}

def test_vary_chains_gestures_and_plan_accepts_the_frames():
    import random
    fr = G.vary(("wave", "nod"), random.Random(3))
    assert len(fr) == len(G.GESTURES["wave"]) + len(G.GESTURES["nod"])
    steps, scale, why = plan("wave", frames=fr)
    assert steps and steps[-1][1][:5] == START[:5], why
```

- [ ] **Step 2: Run them and see them fail.** Run `/home/tudor/dev/RobotArmControl/.venv/bin/python test_gestures.py`. Expected: the four new tests FAIL or ERROR (`KeyError: 'breathe'`, no `vary`), and the old 32 still pass.

- [ ] **Step 3: Implement** the gesture entries, `vary()` and the `frames=` parameter in `gestures.py`. In `plan()`, the only change is `frames = [(t, o) for t, o in (frames if frames is not None else GESTURES[name]) if clap or "grip" not in o]`.

- [ ] **Step 4: Run the tests and see them pass.** Same command. Expected: `36/36 passed`.

- [ ] **Step 5: Commit.**
```bash
git add gestures.py test_gestures.py
git commit -m "feat(gestures): breathe, glance, fidget, perk and yawn, and vary() so no two reactions are the same"
```

---

### Task 3: What DUMMY does (`life.py`, part 2)

**Files:**
- Modify: `life.py`
- Test: `test_life.py`

**Interfaces:**
- Consumes: `Mood` (Task 1), `gestures.vary` (Task 2).
- Produces:
  - `@dataclass class Behaviour`: `kind: str` (`"gesture"`, `"rise"` or `"settle"`), `names: tuple = ()` (the gestures, for `vary`), `frames: list | None = None`, `size: float = 1.0` (a multiplier on the `gesture_size` setting), `tempo: float = 1.0` (a multiplier on the gesture speed), `why: str = ""` (for the log and page, e.g. `"idle"`, `"praised"`, `"nobody around for 2 min"`).
  - `@dataclass class Ctx`: `mode: str` (`"off"`, `"dozing"` or `"awake"`), `can_move: bool` (the server's gates all passed), `pose: str` (`"rest"`, `"perch"`, `"other"` or `"limp"`), `quiet: tuple[int, int]`, `calm: bool = False` (Appy's focus, from Part C; always False in Part A), `idle_every: float = 120.0`.
  - `class Life` with `__init__(self, clock=time.time, wall=datetime.now, rng=None)`. It holds `self.mood = Mood(clock, wall)` and `self.rng = rng or random.Random()`.
  - `Life.react(reaction: str, ctx: Ctx) -> Behaviour`: a spoken reaction (`"yes"`, `"no"`, `"praise"`, `"dance"`, `"hello"`, `"thanks"`, `"scold"`, `"trick"`, `"huh"`, `"wake"`). It feeds the mood first (`praise` and `dance` feed `"praise"`, `scold` feeds `"scold"`, `thanks` feeds `"thanks"`, `hello` feeds `"hello"`, the rest feed `"command"`), then picks a variant from `REACTIONS`. It returns a `"gesture"` Behaviour with jittered `frames` and the mood's `size` / `tempo`. In mode `off` it returns today's gesture (`GESTURE_FOR` in server.py: one name, `frames=None`, size and tempo 1.0, no jitter), but the mood is still fed.
  - `Life.touch() -> None`: any other command or manual control. It feeds `"command"` and restarts the settle timer.
  - `Life.step(ctx: Ctx) -> Behaviour | None`: an unprompted behaviour, or None.
  - `Life.snapshot(ctx: Ctx) -> dict`: the `Mood.snapshot` plus `mode` and `"next"` (seconds until the next idle move, or None).
  - Module constants: `SETTLE_AFTER_S = 120.0` (Dozing: perched and quiet this long, then he settles), and `REACTIONS`: a dict from reaction to a list of `(when, names)`, where `when` is `"any"`, `"high"` (score > 0.3) or `"low"` (score < -0.3). It must contain at least:
    - `"hello": [("any", ("wave",)), ("high", ("wave", "nod")), ("low", ("wave",))]`. The low variant gets `size` × 0.7.
    - `"praise": [("any", ("dance",)), ("any", ("perk", "nod")), ("high", ("dance", "perk"))]`
    - `"yes": [("any", ("nod",))]`, `"no": [("any", ("shake",))]`, `"thanks": [("any", ("bow",))]`, `"scold": [("any", ("sad",))]`, `"huh": [("any", ("huh",))]`, `"dance": [("any", ("dance",))]`, `"wake": [("any", ("nod",)), ("any", ("perk",))]`
    - `"trick"` picks any one of nod, shake, wave, bow, dance, perk.

- [ ] **Step 1: Write the failing tests** (seeded `random.Random(0)`, fake clock and wall as in Task 1, `ctx(**kw)` building a `Ctx` with `mode="awake", can_move=True, pose="perch", quiet=(23, 8)`):

```python
def test_praise_feeds_the_score_and_returns_a_varied_dance_or_perk():
    L = life(); b = L.react("praise", ctx())
    assert L.mood.score_now() > 0 and b.kind == "gesture" and b.frames and b.names[0] in ("dance", "perk")

def test_the_same_variant_never_runs_twice_in_a_row():
    L = life(); names = [L.react("praise", ctx()).names for _ in range(30)]
    assert all(a != b for a, b in zip(names, names[1:]))

def test_a_low_score_makes_a_small_hello_and_a_high_one_adds_a_nod():
    lo = life()
    for _ in range(4): lo.mood.feed("scold")
    b = lo.react("hello", ctx()); assert b.size < 0.75
    hi = life()
    for _ in range(4): hi.mood.feed("praise")
    assert any(hi.react("hello", ctx()).names == ("wave", "nod") for _ in range(10))

def test_mode_off_reacts_exactly_as_today_but_still_remembers():
    L = life(); b = L.react("praise", ctx(mode="off"))
    assert b.names == ("dance",) and b.frames is None and b.size == 1.0 and b.tempo == 1.0
    assert L.mood.score_now() > 0

def test_off_never_moves_on_its_own():
    L = life(); t[0] += 3600
    assert L.step(ctx(mode="off")) is None

def test_nothing_unprompted_when_the_server_says_no():
    L = life(); t[0] += 3600
    assert L.step(ctx(can_move=False)) is None

def test_awake_idles_about_every_idle_every_seconds_with_small_gestures():
    L = life(); got = []
    for _ in range(3600):
        t[0] += 1; b = L.step(ctx())
        if b: got.append((t[0], b))
    assert 15 <= len(got) <= 60, len(got)            # idle_every 120 s, x0.5-1.5, over an hour
    assert all(b.kind == "gesture" and set(b.names) <= {"breathe", "glance", "fidget", "perk", "wave", "yawn"} for _, b in got)

def test_quiet_hours_and_calm_mean_no_idle_moves():
    L = life(hour=2)
    for _ in range(1800): t[0] += 1; assert L.step(ctx()) is None
    L = life()
    for _ in range(1800): t[0] += 1; assert L.step(ctx(calm=True)) is None

def test_dozing_settles_after_a_quiet_spell_on_the_perch_and_stays_at_rest():
    L = life(); L.touch()
    t[0] += 119; assert all(b is None or b.kind != "settle" for b in [L.step(ctx(mode="dozing"))])
    t[0] += 2; b = L.step(ctx(mode="dozing")); assert b is not None and b.kind == "settle"
    for _ in range(600): t[0] += 1; assert L.step(ctx(mode="dozing", pose="rest")) is None

def test_awake_at_rest_rises_and_never_settles():
    L = life(); t[0] += 10
    assert L.step(ctx(pose="rest")).kind == "rise"
    for _ in range(600):
        t[0] += 1; b = L.step(ctx())
        assert b is None or b.kind != "settle"

def test_a_limp_arm_gets_nothing():
    L = life()
    for _ in range(600): t[0] += 1; assert L.step(ctx(pose="limp")) is None

def test_snapshot_says_mode_mood_and_when_the_next_idle_is():
    L = life(); L.react("praise", ctx()); s = L.snapshot(ctx())
    assert s["mode"] == "awake" and s["score"] > 0 and s["events"][0]["what"] == "praise" and "next" in s
```

- [ ] **Step 2: Run them and see them fail.** Run `/home/tudor/dev/RobotArmControl/.venv/bin/python test_life.py`. Expected: the 12 new tests ERROR (no `Life`, `Ctx` or `Behaviour`), and the 10 from Task 1 pass.

- [ ] **Step 3: Implement** `Behaviour`, `Ctx`, `REACTIONS`, `Life.react/touch/step/snapshot` in `life.py`. In `step()`:
  - return None if mode is off, `can_move` is False, or the pose is limp;
  - awake at rest returns `rise`;
  - dozing, perched or `other`, and quiet for `SETTLE_AFTER_S` since the last behaviour or touch returns `settle`, with `names=("yawn",)` frames to play first;
  - dozing at rest returns None (Part B adds place events);
  - otherwise an idle move when its time comes. The next idle time is drawn as `idle_every * rng.uniform(0.5, 1.5)` after each idle move, touch or reaction. When `can_move` is False at that moment, the move is dropped and a new time drawn, never queued. In quiet hours or `calm`, return no idle at all.
  - The idle choice: with `attention() > 0.7` and `energy > 0.6`, `glance` or a small `wave` (attention-seeking); with `attention() > 0.7` and `energy <= 0.4`, `yawn`; otherwise `breathe`, `glance` or `fidget`, weighted toward `breathe`.
  - A behaviour's size and tempo come from the mood, and idle moves get size × 0.8.

- [ ] **Step 4: Run the tests and see them pass.** Same command. Expected: `22/22 passed`.

- [ ] **Step 5: Commit.**
```bash
git add life.py test_life.py
git commit -m "feat(life): what DUMMY does - varied, mood-shaped reactions, idle moves, dozing and waking"
```

---

### Task 4: Spoken reactions go through life (server glue, settings, mood in the beeps)

**Files:**
- Modify: `server.py`: the personality block (`GESTURE_FOR`, `REACTION_SOUND`, `voice_gesture`, `plan_gesture`), `voice_act`'s gesture branch, `voice_event`'s bare-wake / huh branch, `voice_boot`, and a new `LIFE` global next to `HEAR`.
- Modify: `hearing.py`: `DEFAULTS`, `Hearing.set`, `SOUNDS` / `Sounds.play`, `Hearing.sound`
- Create: `test_life_server.py`

**Interfaces:**
- Consumes: `Life`, `Ctx`, `Behaviour` (Task 3), `gestures.plan(..., frames=)` (Task 2).
- Produces:
  - `server.LIFE: life.Life | None`, built in `voice_boot()` (built even when `HEAR` is None), loading `HERE / "life_state.json"`.
  - `server.life_save()`: an atomic write (`.tmp` plus `os.replace`) of `LIFE.mood.dump()`, called after every `react` / `feed` that changed the mood, never per tick.
  - `server.life_ctx() -> life.Ctx`, built from the settings and the gates. Task 5 fills in `can_move` and `pose`; in this task it returns `can_move=False, pose="other"`.
  - `voice_gesture(name, spoken=False, size=1.0, tempo=1.0, frames=None, by_life=False)`. `size` multiplies `HEAR.s["gesture_size"]`, `tempo` multiplies the gesture speed (after `gestures.TEMPO`), `frames` goes to `plan()`, and `by_life` sets `S.life_move = True` for the run (a new `S` field, cleared in `run_gesture`'s `finally`).
  - `Hearing.sound(name, pitch=1.0, tempo=1.0)`, with `Sounds.play(name, pitch=1.0, tempo=1.0)` synthesizing a pitched or stretched copy (frequencies × pitch, durations ÷ tempo, cached by `(name, round(pitch, 2), round(tempo, 2))`).
  - New settings in `hearing.DEFAULTS`: `"life_mode": "dozing"`, `"idle_every": 120.0`, `"quiet_from": 23`, `"quiet_to": 8`.
  - `Hearing.set` validates them: `life_mode` must be in `("off", "dozing", "awake")` (otherwise it returns `"unknown life mode ..."`); `idle_every` is clamped to 30-600; `quiet_from` / `quiet_to` are ints clamped to 0-23.

- [ ] **Step 1: Write the failing tests** in `test_life_server.py`. Reuse the harness: `from test_gestures import _run, _done, _Hear, _Page, _Ser, START`. Extend the harness's saved-state list locally with `life_move`, and set `sv.LIFE = life.Life(clock=..., rng=random.Random(0))` in each test. Also check the `_Hear` fake in `test_gestures.py`: it must accept the new `sound(name, pitch=1.0, tempo=1.0)` signature, so update `_Hear.sound` there to `def sound(self, n, pitch=1.0, tempo=1.0): self.sounds.append((n, pitch))`, with `self.sounds = []` in `__init__`.

```python
def test_good_boy_lifts_the_score_and_dances_a_varied_dance():
    async def go():
        sv.LIFE = life.Life(rng=random.Random(0))
        r, ok = await sv.voice_act("praise", "good boy", None, {})
        assert ok and sv.LIFE.mood.score_now() > 0 and S.gesture is not None
        await _done()
        assert S.cur[:5] == START[:5]
    _run(go)

def test_mode_off_keeps_todays_exact_dance():
    seen, real = [], sv.gestures.plan
    def spy(name, *a, **k): seen.append((name, k.get("frames"), k.get("size"))); return real(name, *a, **k)
    async def go():
        sv.LIFE = life.Life(rng=random.Random(0))
        await sv.voice_act("praise", "good boy", None, {}); await _done()
    sv.gestures.plan = spy
    try: _run(go, life_mode="off")
    finally: sv.gestures.plan = real
    assert seen and seen[0][0] == "dance" and seen[0][1] is None and seen[0][2] == 1.0

def test_a_reaction_sound_is_pitched_by_mood():
    async def go():
        sv.LIFE = life.Life(rng=random.Random(0))
        for _ in range(4): sv.LIFE.mood.feed("praise")
        await sv.voice_event({"kind": "command", "cmd": "praise", "say": "good boy", "gen": sv.HEAR.gen})
        assert sv.HEAR.sounds[-1][0] == "happy" and sv.HEAR.sounds[-1][1] > 1.0
    _run(go)

def test_the_mood_is_saved_after_a_change_and_loaded_at_boot():
    with tempfile.TemporaryDirectory() as d:
        saved = sv.LIFE_PATH; sv.LIFE_PATH = pathlib.Path(d) / "life_state.json"
        try:
            async def go():
                sv.LIFE = life.Life(rng=random.Random(0))
                await sv.voice_act("praise", "good boy", None, {}); await _done()
            _run(go)
            L = life.Life(); L.mood.load(json.loads(sv.LIFE_PATH.read_text()))
            assert L.mood.score_now() > 0.2
            assert not sv.LIFE_PATH.with_suffix(".tmp").exists()
        finally: sv.LIFE_PATH = saved

def test_life_settings_validate():
    h = hearing.Hearing({}, print, lambda e: None, lambda s: None)
    assert h.s["life_mode"] == "dozing"
    assert h.set("life_mode", "sleepy").startswith("unknown life mode")
    h.set("idle_every", 5); assert h.s["idle_every"] == 30
    h.set("quiet_from", 30); assert h.s["quiet_from"] == 23
```

- [ ] **Step 2: Run them and see them fail.** Run `/home/tudor/dev/RobotArmControl/.venv/bin/python test_life_server.py`. Expected: FAIL or ERROR (no `sv.LIFE`, no settings). Then run `test_gestures.py` and expect `36/36 passed` (the harness change must not break it).

- [ ] **Step 3: Implement.**
  - In `voice_act`, the reaction branch builds `b = LIFE.react(cmd, life_ctx())` and calls `voice_gesture(b.names[0], spoken=True, size=b.size, tempo=b.tempo, frames=b.frames)`. It then calls `life_save()`. Today's `random.choice` for `trick` moves into `Life.react`.
  - The bare-wake nod and the `huh` in `voice_event` go through `LIFE.react("wake" / "huh", ...)` the same way.
  - `voice_event` passes `pitch=LIFE.mood.pitch(quiet)` (and `tempo_mult`) to `HEAR.sound` for reaction sounds only.
  - Every other recognised command calls `LIFE.touch()`.
  - `LIFE_PATH = HERE / "life_state.json"`.
  - If `LIFE` is None (life.py failed to import), everything behaves exactly as before.

- [ ] **Step 4: Run the tests and see them pass.** Run `test_life_server.py`, `test_gestures.py`, `test_voice.py` and `test_life.py`. Expected: all `N/N passed`.

- [ ] **Step 5: Commit.**
```bash
git add server.py hearing.py test_life_server.py test_gestures.py
git commit -m "feat(life): spoken reactions feed his mood, vary, and sound happier or sadder with it"
```

---

### Task 5: Moving on his own (gates, hand check, rise, settle, perch)

**Files:**
- Modify: `server.py`: `S` (new fields), `handle()` (the manual hush, the `setperch` message), `follow_on` / `follow_off` (sharing `HT`), `control_loop` (a `life_tick` every 10th tick), a new `rise()` next to `park()`, new `life_tick`, `life_gates`, `life_pose`, `life_run`, and `client_gone` (already cancels; check it).
- Modify: `finger.py`: `HandTracker` gets an `hz` attribute (default `TRACK_HZ`) used in its loop's sleep.
- Test: `test_life_server.py`

**Interfaces:**
- Consumes: `Life.step`, `Ctx`, `Behaviour` (Task 3), `voice_gesture(..., by_life=True)` and `life_ctx()` (Task 4).
- Produces:
  - `S.manual_at = 0.0`: the time of the last page message for which `follow_breaks(t, m)` is True (`ws is not VOICE`).
  - `S.life_move = False`, `S.life_why = ""` (why life isn't moving, for the page), `S.hand_at = 0.0` (the last time a hand was seen).
  - `LIFE_HUSH_S = 30.0`, `LIFE_HAND_HZ = 5.0`, `HAND_STALE_S = 1.0`, `HAND_CLEAR_S = 3.0`.
  - `life_gates(now) -> str`: `""` when life may start a move, otherwise the first reason, in this order:
    1. `gesture_check()`'s reason
    2. `"no page is open"`
    3. `"a pick is running"` (covered by gesture_check) / `"follow is on"`
    4. `"waiting for yes"` (`S.voice_ask`)
    5. `"holding something"` (`S.held`)
    6. `"busy"` (a voice task running)
    7. `"the arm is moving"`
    8. `"you touched the controls"` (within `LIFE_HUSH_S` of `S.manual_at`)
    9. `"can't see hands"` (`V` is None, `HT` is None / unavailable / has `error`, or `HT.latest` is None or older than `HAND_STALE_S`)
    10. `"a hand is in view"` (`HT.latest.hand`, which also sets `S.hand_at`), or within `HAND_CLEAR_S` of `S.hand_at`
  - `life_pose() -> str`: `"limp"` if `S.limp & 0x0F`; `"rest"` if joints 0-3 of `S.tgt` are within 1.0 of `rest_servos()[0]`; `"perch"` if joints 0-4 are within 1.0 of `perch_servos()`; otherwise `"other"`.
  - `perch_servos() -> list[float]`: `S.cfg["perch"]` (5 servo values) if saved, otherwise `START_POSE[:5]`.
  - `async def rise() -> bool`: the reverse of `park()`. Go up through `rest_approach(rest)` from the lowest waypoint to the highest, at `S.slow = REST_DESCENT_DPS`, then to `perch_servos()`, using `settle()` at each step. It returns False the moment `settle()` does (Live off). `S.slow` is reset in a `finally`.
  - `async def life_run(b: Behaviour)`, started as `S.voice_task` with `S.life_move = True`:
    - `gesture`: hand over to `voice_gesture(b.names[0], size=b.size, tempo=b.tempo, frames=b.frames, by_life=True)`.
    - `rise`: `await rise()`.
    - `settle`: run the yawn gesture, wait for it, then `await park()`. The arm stays engaged (never `relax`).
  - `life_tick(now)`, every 10th control-loop tick:
    - If `S.life_move` and a hand is in view, `voice_cancel()` (it stops where it is) and log `"Life: a hand came close, stopped"`.
    - Otherwise compute the gates and set `S.life_why`, call `LIFE.step(ctx)`, and if it returns a behaviour, start `life_run`.
    - Keep `HT` running at `LIFE_HAND_HZ` while the mode isn't off and `V` is there. Create it lazily, exactly as `follow_on` does, with the same import guard.
  - When no hand has been seen for `HAND_CLEAR_S` and `life_pose() == "other"` right after a hand-stop, the arm eases back to perch (Ctx `pose="other"` + a flag in `Life`, or a server-side `rise`-like slow move; builder's call, tested below).
  - The `{"type": "setperch"}` page message saves the current `S.tgt[:5]` as `S.cfg["perch"]`, the same way the `setrest` branch saves the config.
  - `follow_on` sets `HT.hz = TRACK_HZ`. `follow_off` stops `HT` only when `LIFE` is None or the mode is off, and otherwise sets `HT.hz = LIFE_HAND_HZ`.

- [ ] **Step 1: Write the failing tests** in `test_life_server.py`. Use a fake `HT` (`types.SimpleNamespace(latest=finger.Observation(time.time()), error="", hz=5, running=True, start=lambda: None, stop=lambda: None, available=lambda: (True, ""))`, with `latest` refreshed every 0.1 s by a helper task, and `hand=True/False` switchable) and a fake `V` (`types.SimpleNamespace(table_z=lambda x, y: 5.0, s={}, follow_overlay=None)`):

```python
def test_awake_idles_from_the_perch_and_comes_back_to_it():      # idle_every 30, run ~90 s of fake time compressed:
    ...                                                           # Life with a fast clock; at least one life gesture ran; S.cur back at START
def test_life_never_moves_a_limp_arm():                           # S.limp = 0x3F, mode awake, 5 s: S.cur unchanged, S.limp unchanged
def test_closing_the_last_page_cancels_and_blocks_life():         # life gesture running, sv.client_gone(page): task cancelled; next ticks: life_why == "no page is open"
def test_no_hand_tracking_means_no_unprompted_motion_but_reactions_work():   # sv.HT = None: life_why == "can't see hands", no move; voice_act("praise") still dances
def test_a_hand_in_view_stops_a_life_move_where_it_is():          # hand=True mid-gesture: voice_task cancelled, S.tgt frozen (within 1 deg of S.cur)
def test_a_hand_in_view_blocks_new_moves_until_it_has_been_gone_3s():
def test_no_life_moves_while_holding_or_asking():                 # S.held = {...} then S.voice_ask = {...}: life_why says so, arm still
def test_manual_control_hushes_life_for_30s():                    # handle(page, {"type":"jog",...}) then: life_why == "you touched the controls" until 30 s later
def test_dozing_settles_to_rest_engaged_and_awake_rises_from_it():  # dozing, perched, quiet 120 s (fast clock): ends at rest_servos(), S.limp & 0x0F == 0; switch to awake: rises to perch; the tool never below the table + 5 mm on the way
def test_live_off_mid_rise_stops_for_good():                      # S.live = False during rise(): returns False, nothing queued, S.slow == 0
def test_setperch_saves_the_pose_and_life_uses_it():
def test_follow_off_keeps_the_hand_tracker_for_life():
```

Write each one out in full in the file. The comment after each name is what it asserts; use the `_run` harness and a `life.Life(clock=fake)` whose clock the test advances, so minutes of life take well under a second of real time.

- [ ] **Step 2: Run them and see them fail.** Run `/home/tudor/dev/RobotArmControl/.venv/bin/python test_life_server.py`. Expected: the 12 new tests FAIL or ERROR, and Task 4's pass.

- [ ] **Step 3: Implement** everything in the Interfaces block above.

- [ ] **Step 4: Run all the offline tests and see them pass.** Run `test_life.py`, `test_life_server.py`, `test_gestures.py`, `test_voice.py`, `test_finger.py`, `test_serial.py` and `test_geometry.py`. Expected: each `N/N passed`.

- [ ] **Step 5: Commit.**
```bash
git add server.py finger.py test_life_server.py
git commit -m "feat(life): DUMMY moves on his own - dozes on the desk, rises, idles, and freezes when a hand comes close"
```

---

### Task 6: The Personality page shows and sets his life

**Files:**
- Modify: `voice_panel.js` (the Personality page `vpgper`, `renderPer`, `act` handlers)
- Modify: `server.py` (`voice_status` adds `vs["life"]`, and `vs["life"]["why"] = S.life_why`)
- Test: `test_life_server.py` (status shape); a manual check in the desktop app and with `?legacy=1` at 1024×600

**Interfaces:**
- Consumes: `LIFE.snapshot(ctx)` (Task 3), `S.life_why` (Task 5), the settings `life_mode`, `idle_every`, `quiet_from` and `quiet_to` (Task 4), and the `setperch` message (Task 5).
- Produces:
  - `voice_status()["life"] = {"mode", "score", "energy", "attention", "grudge", "events": [...up to 5, newest first], "next", "why"}`.
  - On the page, in the free space between the sliders (`top:200`) and the footer note (`top:362`):
    - a three-way segmented control `Off / Dozing / Awake`. Each segment sends `{type: "voice_set", key: "life_mode", value}`.
    - a slider "Idle moves", 30-600 s, labelled "about every N s".
    - quiet hours as two small `-`/`+` steppers (from / to, in hours).
    - three thin mood bars: Happy (score, centred at 0), Energy and Needs attention.
    - one line "why still: ..." (`life.why`, amber when not empty).
    - the last 3 mood events as `HH:MM praised (+)`.
    - a "Save perch here" button that sends `{type: "setperch"}`.
  - The bars and text update only through `txt()` / `tog()` / `A.cls()`, inside the existing `renderPer`.

- [ ] **Step 1: Write the failing test.** `test_voice_status_carries_life`: with `sv.LIFE` set and a praise fed, `sv.voice_status()["life"]` has every key above, and `events[0]["what"] == "praise"`.
- [ ] **Step 2: Run it and see it fail.** Run `test_life_server.py`. Expected: `KeyError: 'life'`.
- [ ] **Step 3: Implement** the status field and the page. Reuse the Voice tab's existing helpers (`sw()`, `act()`, `SL` sliders, `PSLD`). No new CSS beyond fixed-size bar boxes.
- [ ] **Step 4: Check it.**
  - Run `test_life_server.py` and expect it to pass.
  - Start the server without the arm (`/home/tudor/dev/RobotArmControl/.venv/bin/python server.py --no-camera`, or however `README.md` says to run it offline) and open `http://localhost:8080/?legacy=1` at 1024×600.
  - On the Personality page, the mode switch changes `voice.json`, the bars move after a Try → dance, and "why still" shows `Live is off`.
  - Stop the server you started (by its process id).
- [ ] **Step 5: Commit.**
```bash
git add voice_panel.js server.py test_life_server.py
git commit -m "feat(life): the Personality page shows his mood and why he's still, and sets dozing / awake / off"
```

---

### Task 7: Docs and the bench test

**Files:**
- Modify: `docs/ARCHITECTURE.md` (a new "Life" section after "Personality", and the diagram line `life.py`)
- Modify: `README.md` (a short "He has a life" paragraph next to the personality one)
- Modify: `TEST_INSTRUCTIONS.md` (hardware steps)

- [ ] **Step 1: Write the ARCHITECTURE "Life" section:** `life.py` pure (Mood, Life, Ctx, Behaviour), the modes table from the spec, the gate list in `life_gates` order, the hand check and how it shares `HT` with follow, rise / settle and the perch, `life_state.json`, and the settings.
- [ ] **Step 2: Write the TEST_INSTRUCTIONS steps** for the bench:
  1. Awake: idles within 3 min. A hand on the table freezes him, and he waits about 3 s after it's gone.
  2. Dozing: after 2 min quiet he yawns and parks, engaged (the joints resist a push). "Dummy, good boy" rises and dances.
  3. Relax: he goes limp, and nothing moves for 5 min.
  4. Close the page: nothing moves.
  5. Touch a slider: 30 s of stillness.
  6. Late at night (or with quiet hours set to now): no idle moves, slower reactions.
  7. Restart the server: the score on the page is the same.
- [ ] **Step 3: Run every offline test once more.** Run `for f in test_life.py test_life_server.py test_gestures.py test_voice.py test_finger.py test_serial.py test_geometry.py test_camctl.py test_frame_raw.py; do /home/tudor/dev/RobotArmControl/.venv/bin/python $f | tail -1; done`. Expected: each line `N/N passed`.
- [ ] **Step 4: Commit.**
```bash
git add docs/ARCHITECTURE.md README.md TEST_INSTRUCTIONS.md
git commit -m "docs(life): how DUMMY's life works, and the bench test steps"
```
