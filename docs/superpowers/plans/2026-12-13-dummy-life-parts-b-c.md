# DUMMY's life, Parts B and C: presence and Appy — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** DUMMY reacts to where Tudor is (from Appy's presence) and answers Appy's teases, praise and orders with attitude, and reports what he did back to Appy.

**Architecture:** Part A's pure `life.py` grows the decisions: a place reaction table with a 10 s pending window, and an Appy-intent handler with a 60 s cooldown. Both return one new composite `Behaviour` kind, `"seq"`: rise if down, look toward a saved spot (or away from one), then gestures. `server.py` stays thin glue. It adds saved spots, one runner for `"seq"`, the two hooks the Appy link already left (`APPY_ON_PRESENCE`, `APPY_ON_UNMATCHED`), the intent passed down from `/appy/say`, and `report` events pushed when an Appy-directed sequence ends.

**Tech Stack:** Python 3 (aiohttp server, asyncio), pure modules tested with the repo's script-style tests (`.venv/bin/python test_x.py` → `N/N passed`); ES5 page code (`voice_panel.js`).

**Spec:** `docs/superpowers/specs/2026-12-12-dummy-life-design.md` (Parts B and C, the Decided calls, Left to the builder).

## Global Constraints

- Every unprompted move goes through the existing gesture runner and gates: `voice_gesture(..., by_life=True)`, `gesture_check()`, `life_gates()`, `S.voice_task`/`S.life_task`; STOP, manual control, another command, follow, voice off, Live off, the last page closing and a hand in view cancel it exactly as they do for Part A's moves.
- Life moves only while a page is open (`S.clients` not empty). Life never turns Live on and never un-limps.
- Keep new logic in `life.py` / `gestures.py`; `server.py` changes are thin glue next to the existing life and Appy sections.
- `life.py` and `gestures.py` stay pure: injected clock, wall and `rng`; no server, no asyncio, no arm.
- Pose changes nobody asked for are slow: rise / settle / ease-back stay at `REST_DESCENT_DPS` (20 °/s); a look toward a spot moves at `LOOK_DPS = 60.0` °/s at most (ruling: the spec says "slow, at gesture speed"; 60 °/s is slow next to the 120 °/s gesture default).
- Bicker brake: at most one Appy-directed reaction per `APPY_REACT_GAP_S = 60.0` s; at most one reaction per tease; no attitude and no comebacks while Appy is in focus (`APPY.mode == "focus"` and `APPY.alive()`); relayed real tasks always run plainly.
- Quiet hours and Appy's focus mean calm: no idle motion, no attention-seeking, no comebacks or attitude; place reactions still run, small (`CALM_SIZE = 0.6`).
- Mood shows through size, tempo, variant and earcon pitch, never by refusing Tudor. Only `appy_own` gesture orders may be refused (with a shake or a mock at Appy).
- A `report` about a sequence that was cut short says so: `ok: False` and `interrupted: True`.
- Places are Appy's: `desk`, `workbench`, `doorway`, `corner`, `out`, `unknown`. Older than `appy_link.PRESENCE_STALE_S` (120 s) means `unknown`.
- The page is ES5 for the Android 4.2 WebView: no CSS grid, no transitions, the existing absolute layout and helpers in `voice_panel.js`.
- Tests: `.venv/bin/python test_life.py`, `test_gestures.py`, `test_life_server.py`, `test_appy_link.py` each end in `N/N passed`; every other `test_*.py` still passes (`test_life_server.py` takes ~5 min). `test_markers.py` is a manual camera script, not a test.

## Review Focus

1. **Appy's presence heartbeat every 60 s with the same place** must not re-trigger a reaction: only a change of place or an arrival (`first_today` or a numeric `away_s`) does. Test in Task 1.
2. **A spot saved at a base angle outside the joint limits, or no spot saved at all**, must make that reaction skip the look and still greet from the perch, never raise. Test in Task 3.
3. **A tease while Dozing at rest in quiet hours** must raise the grudge without getting him up. Test in Task 2.
4. **Appy's relayed "good boy" arriving within 3 s of DUMMY's own ear hearing it in banter** must move him once and lift the score once. Test in Task 5.
5. **A hand appearing during a look or a mock** must stop him where he is, send a report with `interrupted: True`, and ease him back to the perch once the hand has been gone 3 s. Test in Task 5.

---

### Task 1: Place reactions in `life.py` (pure)

**Files:**
- Modify: `life.py` (the `Behaviour` and `Ctx` dataclasses, `Life`, `Mood.energy`)
- Test: `test_life.py`

**Interfaces:**
- Produces:
  - `Behaviour` gains `spot: str = ""` (face this saved spot first), `away: bool = False` (face away from `spot`), `report: dict = None` (for Task 2) and the new kind `"seq"`: rise first if down, then the look, then `names` in order.
  - `Ctx` gains `place: str = "unknown"` (already fresh or `"unknown"`, decided by the server).
  - `Life.presence(body: dict) -> None`: `body` is Appy's `{place, first_today, away_s, t}`. It stores a pending place event when the place changed or it is an arrival.
  - `Life.step(ctx)` returns the pending place behaviour (a `"seq"`) before anything else, once `ctx.can_move` holds. A pending one older than `PLACE_WAIT_S = 10.0` s is dropped.
  - Constants: `PLACE_WAIT_S = 10.0`, `LONG_AWAY_S = 1800.0`, `CALM_SIZE = 0.6`.
  - `Mood.energy(quiet, out=False)`: with `out=True`, energy is `min(energy, 0.3)`.

- [ ] **Step 1: Write the failing tests** in `test_life.py`. Use `_life()` (`Life(wall=_NOON, rng=random.Random(0))`) and a fake clock, and build `Ctx(mode="dozing", can_move=True, pose="perch", quiet=(23, 8), place=...)`:
  - `test_first_arrival_of_the_day_is_a_big_greeting_toward_the_door`: `presence({"place": "doorway", "first_today": True, "away_s": 40000.0})`, then `step()` → `b.kind == "seq"`, `b.spot == "door"`, `b.names[0] == "wave"`, `"perk" in b.names`, and `b.size` is larger than the size of a later-arrival greeting made with the same mood. `mood.greeted` is now today's `YYYY-MM-DD`.
  - `test_a_later_long_absence_gets_a_wave_and_a_bounce`: `first_today=False, away_s=3600.0`, place `desk` → names `("wave", "perk")`, spot `"desk"`.
  - `test_the_same_place_again_is_no_event`: after the desk reaction has been taken, `presence({"place": "desk", "first_today": False, "away_s": None})` → `step()` gives no `"seq"`.
  - `test_settling_at_the_desk_looks_and_waves_small`: a change from `corner` to `desk` with no arrival → spot `"desk"`, names `("wave",)`, size ≤ 0.8 × the mood's `size_mult`.
  - `test_the_bench_is_exciting_unless_appy_is_in_focus`: workbench in banter → spot `"bench"`, names `("perk",)` or `("dance",)` (energy > 0.6 → dance). With `calm=True` → spot `"bench"` and `names == ()`: he only looks.
  - `test_the_corner_gets_a_glance_and_nothing_at_rest`: corner when perched → `("glance",)` with no spot. At `pose="rest"` → nothing.
  - `test_going_out_droops_if_he_likes_tudor_then_dozing_settles`: score 0.5, `out` → `("sad",)` at size ≤ 0.5. Score -0.5 → nothing. Then in Dozing with `ctx.place == "out"`, `step()` gives `"settle"` without waiting `SETTLE_AFTER_S`.
  - `test_out_means_low_energy_in_awake`: `mood.energy(quiet, out=True) <= 0.3`.
  - `test_a_pending_greeting_waits_10s_for_the_hand_then_is_dropped`: an arrival, then `step()` with `can_move=False` for 9 s → None. Then `can_move=True` → the greeting. Again with 11 s blocked → None for good.
  - `test_quiet_hours_and_focus_make_place_reactions_small`: in quiet hours or with `calm=True`, `b.size <= CALM_SIZE * size_mult`.
  - `test_mode_off_has_no_place_reactions`: `mode="off"` → `step()` is None and the pending event is cleared.
- [ ] **Step 2:** Run `.venv/bin/python test_life.py`. Expected: the new tests FAIL (no `presence`, no `place`).
- [ ] **Step 3: Implement.** Use the table below. Mood applies through `_shaped()`; `size` is a multiplier on top of it. Use `"seq"` even when there is no spot, so the server gets him up first when he is down. A pending event is replaced by a newer one.

| Event | spot | names | size |
|---|---|---|---|
| arrival, `first_today` or `mood.greeted != today` | `door` | `("wave", "perk")`, plus `"nod"` when score > HIGH | 1.15 |
| arrival, `away_s >= LONG_AWAY_S` | the new place's spot (`desk`/`bench`, else `door`) | `("wave", "perk")` | 1.0 |
| change to `desk` | `desk` | `("wave",)` | 0.7 |
| change to `workbench` | `bench` | calm: `()`; energy > 0.6: `("dance",)`; else `("perk",)` | 1.0 |
| change to `corner` | none | `("glance",)`; nothing at rest | 0.8 |
| change to `out` | none | `("sad",)` if score > 0, else nothing | 0.5 |
| `doorway` / `unknown` with no arrival | — | nothing | — |

  In quiet hours or with `ctx.calm`, multiply the size by `CALM_SIZE`. An arrival sets `mood.greeted` to today's date, from `mood.wall()`. Dozing with `ctx.place == "out"` settles at once from the perch (the same `"settle"` behaviour as Part A).
- [ ] **Step 4:** Run `.venv/bin/python test_life.py`. Expected: `N/N passed`.
- [ ] **Step 5: Commit** `feat(life): place reactions - he greets, looks and settles by where Tudor is (Part B)`.

### Task 2: Appy's intents in `life.py` (pure)

**Files:**
- Modify: `life.py`
- Test: `test_life.py`

**Interfaces:**
- Consumes: `Behaviour.spot/away/report`, `"seq"`, `CALM_SIZE` (Task 1).
- Produces:
  - `Life.appy(intent: str, ctx: Ctx) -> Behaviour | None`, for `"appy_tease"`, `"appy_praise"` and `"appy_about"`. It always feeds the mood (`MOOD_EFFECT` already has both). A reaction comes back only when `ctx.mode != "off"`, not `ctx.calm`, not in quiet hours, and at least `APPY_REACT_GAP_S = 60.0` s after the last Appy-directed reaction.
  - `Life.react(reaction, ctx, intent="tudor_asked", feed=True) -> Behaviour`. `feed=False` skips `mood.feed` (Task 5's ear dedupe). With `intent == "appy_own"` (and not calm, the cooldown passed, the mode not off), attitude by `mood.grudge_now()`:
    - grudge ≥ 0.6: refused. A `"seq"` with spot `"appy"` and `("shake",)` or `("mock",)`.
    - 0.3 ≤ grudge < 0.6: done, then a shake at Appy. A `"seq"` with the asked names plus `"shake"`, `tempo × 0.7`, and the trailing shake facing `"appy"` (ruling: the look comes after the asked gesture, so the `"seq"` carries `spot="appy"`, `look_last=True`).
    - grudge < 0.3: done with a tilt toward Appy first. A `"seq"` with `("huh",)` + the asked names, `spot="appy"`.

    Otherwise it is Part A's behaviour unchanged.
  - Every Appy-directed behaviour carries `report = {"did": str, "why": str, "at": "appy"}`. Examples: `did="turned his back on you"`, `why="you teased him"`; `did="did it, then shook his head at you"`, `why="you ordered him about"`; `did="refused and shook his head at you"`.
  - `Behaviour` gains `look_last: bool = False`.
  - `Life.mood_brief() -> dict`: `{"score", "energy", "grudge"}` rounded to 2 places, for reports.
- Tease reactions, weighted by grudge (the higher the grudge, the more `turn_back`/`mock`):
  - `turn_back`: spot `"appy"`, `away=True`, names `("turn_back",)`.
  - shake at Appy: spot `"appy"`, `("shake",)`.
  - `mock`: spot `"appy"`, `("mock",)`.

  Never the same one twice in a row. Praise: spot `"appy"`, `("perk",)`, `did="gave you a pleased little bounce"`.
- `"appy_about"` (added 13 Dec, Tudor: he reacts to whatever Appy says about him, digs most of all): a line of Appy's about him that is neither a dig nor praise. No mood change. Reaction: spot `"appy"`, `("huh",)` (a head tilt at Appy), `did="tilted his head at you"`, `why="you were talking about him"`. The same mode / calm / quiet-hours rules apply. It has its own cooldown `APPY_ABOUT_GAP_S = 60.0` (`self._about_at`), and it never starts or blocks the tease cooldown: a dig right after a mention still gets its comeback (ruling: digs matter most, and a tilt isn't a comeback).
- The first presence after a start (or after a stretch of `unknown`) is a baseline, not a change: no reaction unless it is an arrival (Task 1 review, minor finding).

- [ ] **Step 1: Write the failing tests:**
  - `test_a_tease_raises_the_grudge_and_he_answers_at_appy`
  - `test_one_reaction_per_minute_at_appy_but_the_grudge_still_rises`
  - `test_no_comebacks_in_focus_or_quiet_hours`
  - `test_appy_praise_lowers_the_grudge_with_a_bounce_at_appy`
  - `test_appy_own_order_attitude_follows_the_grudge` (all three bands)
  - `test_appy_own_order_is_plain_in_focus`
  - `test_tudor_asked_is_unchanged` (the same behaviour as Part A)
  - `test_feed_false_moves_without_feeding`
  - `test_tease_variants_never_repeat_twice_in_a_row`
  - `test_a_tease_at_rest_in_quiet_hours_only_raises_the_grudge` (Review Focus 3)
  - `test_appy_talking_about_him_gets_a_tilt_at_appy_and_no_mood_change`
  - `test_a_mention_never_blocks_the_next_digs_comeback`
  - `test_the_first_presence_after_a_start_is_a_baseline`
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement `Life.appy`, the `react` parameters, `mood_brief`, and `APPY_REACT_GAP_S`. Keep the cooldown clock on `Life` (`self._appy_at`).
- [ ] **Step 4:** Run `test_life.py`. Expected: `N/N passed`.
- [ ] **Step 5: Commit** `feat(life): Appy's teases, praise and orders get an answer with attitude (Part C)`.

### Task 3: The new gestures, and facing away (`gestures.py`, pure)

**Files:**
- Modify: `gestures.py`
- Test: `test_gestures.py`

**Interfaces:**
- Produces:
  - `GESTURES["turn_back"]`: swing the base away by 40°, head up 8° (`down: -8`), hold ~1.5 s, then home.
  - `GESTURES["mock"]`: six rapid gripper pulses (`grip` ±30, 0.12 s each) with small `down` ±4 bobs, then home.
  - Entries for both in `DONE` and `VERB`: `"turned his back"` / `"turn his back"` and `"mocked"` / `"mock"`. `TEMPO` is unchanged for them.
  - `facing(frames: list, sign: float) -> list`: the same keyframes with every `base` offset multiplied by `sign` (±1).
- [ ] **Step 1: Write the failing tests:**
  - `test_turn_back_and_mock_plan_from_the_start_pose` (with the existing test fixture joints: `plan()` returns steps that end at home; mock's gripper ends braked at 90)
  - `test_facing_mirrors_only_the_base`
  - `test_every_gesture_has_done_and_verb_words`
- [ ] **Step 2:** Run `.venv/bin/python test_gestures.py`. Expected: FAIL.
- [ ] **Step 3:** Add the keyframes and `facing()`.
- [ ] **Step 4:** Run. Expected: `N/N passed`.
- [ ] **Step 5: Commit** `feat(gestures): turn_back and mock, and facing() for a gesture aimed by side`.

### Task 4: Spots, the look, and the `"seq"` runner (`server.py`)

**Files:**
- Modify: `server.py` (the life section next to `perch_servos`/`rise`/`life_run`, and `handle()` next to `setperch`)
- Test: `test_life_server.py`

**Interfaces:**
- Consumes: `Behaviour` kind `"seq"` with `spot/away/look_last/names/frames/size/tempo/report` (Tasks 1–2), and `gestures.facing` (Task 3).
- Produces:
  - `config.json` `"spots"`: `{name: {"base": joint_deg, "pitch": joint_deg | None}}`, with names from `SPOTS = ("desk", "appy", "bench", "door")`. Ruling: `door` is added for the spec's "look toward the doorway side"; an unsaved spot is skipped.
  - The page message `{"type": "setspot", "name": <spot>}` saves the arm's current base joint angle and wrist (joint 3) angle in joint degrees (`joint_angles(S.tgt, S.cfg)`), with the same limp check as `perch_ok()`. It logs `Spot "<name>" saved here: base <deg>°`, then `save_cfg(); push_limits()`. `{"type": "clearspot", "name"}` removes one.
  - `spot_servos(name: str, away: bool = False) -> list[float] | None`: `perch_servos()` with the base (and the wrist, when `pitch` is saved) set from the spot. With `away=True`, the base is mirrored around the perch's base. None when the spot isn't saved or a servo would be outside its joint `min`/`max`.
  - `async def look(name: str, away: bool = False) -> bool`: an absolute move to `spot_servos()` at `S.slow = min(LOOK_DPS, gesture speed)`. It returns `settle()`'s result and holds where it is on failure, like `rise()`.
  - `async def life_seq(b) -> Outcome`: get up first if `life_pose() == "rest" or low_over_rest()` (`rise()`), then, unless `b.look_last`, `look(b.spot, b.away)` when the spot resolves, then each name through `voice_gesture(name, by_life=<b is his own>, size, tempo, frames=None)`, awaiting each gesture's task. Then, with `look_last`, the look and the last name. `"turn_back"` is planned from the perch with `gestures.facing(frames, sign)`, where `sign` points away from the `appy` spot (default +1 without one). It returns `Outcome(text, ok)`, with `ok=False` when cut short. It stays facing the spot afterwards.
  - `life_run` handles `b.kind == "seq"` by awaiting `life_seq(b)`.
- [ ] **Step 1: Write the failing tests** in the `_alive()` harness style:
  - `test_setspot_saves_the_direction_and_clearspot_removes_it`
  - `test_a_spot_outside_the_limits_or_unsaved_skips_the_look` (Review Focus 2: the greeting still runs from the perch)
  - `test_a_seq_at_rest_rises_first_then_looks_then_gestures` (from the rest pose: the tool's heights never go back down while rising, as `_never_back_down`; it ends facing the spot)
  - `test_the_look_is_no_faster_than_LOOK_DPS`
  - `test_a_hand_during_the_look_stops_it_and_eases_back` (Review Focus 5, movement half)
  - `test_turn_back_faces_away_from_the_appy_spot`
- [ ] **Step 2:** Run `.venv/bin/python test_life_server.py`. Expected: the new tests FAIL.
- [ ] **Step 3:** Implement. Keep each function next to its Part A neighbour. `S.life_placed = False` after a seq of his own (a pose he got to himself).
- [ ] **Step 4:** Run `test_life_server.py` and `test_gestures.py`. Expected: `N/N passed`.
- [ ] **Step 5: Commit** `feat(life): saved spots, looking toward them, and his composite moves (Part B)`.

### Task 5: Wiring presence and Appy into life (`server.py`)

**Files:**
- Modify: `server.py` (the life section, `voice_act`/`life_react`, `voice_event`'s forward branch, boot where `LIFE` is made)
- Test: `test_life_server.py`, `test_appy_link.py`

**Interfaces:**
- Consumes: `Life.presence`, `Life.appy`, `Life.react(..., intent, feed)`, `Life.mood_brief`, `life_seq` (Tasks 1, 2, 4).
- Produces:
  - **Context:** `life_ctx()` fills `place` (`APPY.presence()`, fresh within `appy_link.PRESENCE_STALE_S`, else `"unknown"`) and `calm` (`APPY.alive() and APPY.mode == "focus"`).
  - **Presence:** at boot, when `LIFE` exists, `sv.APPY_ON_PRESENCE = life_presence`, where `async def life_presence(body)` calls `LIFE.presence(body)`.
  - **Teases and praise:** at boot, `sv.APPY_ON_UNMATCHED = life_appy_said`. `async def life_appy_said(text, intent, m) -> (str, bool) | None`:
    - `APPY_TALK_INTENTS` becomes `("appy_tease", "appy_praise", "appy_about")`: a line about him is talk, never an order, even when it holds a command phrase ("he could pick up the pliers").
    - for `appy_tease`/`appy_praise`/`appy_about`: `LIFE.appy(intent, life_ctx())`, then `life_save()`. If a behaviour comes back and `life_gates()` is clear, start it as his own (`life_start`) and return `("<did>", True)`. Otherwise return `("noted (grudge now <g>)", True)`. Gates closed means no move, never queued.
    - None for any other intent.
  - **Orders:** `voice_act` passes `ev.get("intent")` to `life_react(cmd, intent=...)`. A `"seq"` from `react` runs as `S.voice_task = asyncio.create_task(life_seq(b))` (not his own: it is an answer), so `appy_watch` reports its `Outcome`.
  - **Reports:** when a sequence carrying `b.report` ends, push `APPY.push("report", did=..., why=..., at="appy", mood=LIFE.mood_brief(), ok=<outcome ok>, interrupted=<not ok>)`, once per behaviour. If it was cut short, `did` becomes `"started to " + did + " but was stopped"`.
  - **Mood from the ear:** in `voice_event`'s forward branch, when `ev["kind"] == "command"` and `ev["cmd"] in life.FEEDS` and `LIFE` is set, call `LIFE.mood.feed(life.FEEDS[cmd])` and `life_save()`, and note `S.life_fed[cmd] = time.time()`. In `life_react`, an Appy-relayed `tudor_asked` reaction whose cmd is in `S.life_fed` within `appy_link.DEDUPE_S` reacts with `feed=False` (and the entry is popped). `S.life_fed` starts as `{}` in the state object.
- [ ] **Step 1: Write the failing tests.** Use `test_appy_link.py`'s harness for `/appy/*` calls and the `_alive()` harness for motion:
  - `test_presence_reaches_life_and_a_bench_arrival_greets` (POST `/appy/presence` workbench → a seq toward `bench` starts within a few ticks)
  - `test_stale_presence_is_unknown_in_the_ctx`
  - `test_focus_mode_is_calm_in_the_ctx`
  - `test_a_tease_from_appy_gets_a_reaction_and_a_report` (POST `/appy/say` `{"text": "he's such a golden retriever", "intent": "appy_tease"}` → `ok: true`. After the move, a `report` event with `at == "appy"`, a `mood` holding `grudge > 0`, and `ok: true`.)
  - `test_a_second_tease_within_a_minute_only_raises_the_grudge`
  - `test_appy_own_wave_with_a_high_grudge_is_refused_with_a_shake_and_reported`
  - `test_a_hand_during_a_mock_reports_interrupted` (Review Focus 5, report half)
  - `test_good_boy_heard_by_both_ears_moves_once_and_feeds_once` (Review Focus 4: the ear's forward feeds +0.25; Appy's relayed `tudor_asked` "good boy" within 3 s dances without a second +0.25)
  - `test_appy_about_with_a_command_phrase_is_never_an_order` (POST `/appy/say` `{"text": "Dummy could pick up the pliers if he tried", "intent": "appy_about"}`: nothing moves and no pick starts)
  - `test_without_life_the_hooks_stay_none` (`LIFE = None` at boot leaves both hooks None; Appy's old answers are unchanged)
- [ ] **Step 2:** Run `test_life_server.py` and `test_appy_link.py`. Expected: the new tests FAIL.
- [ ] **Step 3:** Implement the glue. Thin: decisions stay in `life.py`.
- [ ] **Step 4:** Run all four test files. Expected: `N/N passed` in each.
- [ ] **Step 5: Commit** `feat(life): presence and Appy's intents reach his life; he reports back to Appy (Parts B, C)`.

### Task 6: The Personality page and the docs

**Files:**
- Modify: `voice_panel.js` (the life block around the `vperch` button and the mood lines), `server.py` (only the `vs["life"]` status: `place`, and `spots` from `S.cfg`), `docs/ARCHITECTURE.md` (its Life section), `README.md`, `TEST_INSTRUCTIONS.md` (new §8h after §8g), `docs/APPY.md` (the `report` event: its fields `did`, `why`, `at`, `mood`, `ok`, `interrupted`; presence and intents now reach DUMMY's personality)
- Test: `test_life_server.py` (status only)

**Interfaces:**
- Consumes: `setspot` / `clearspot` (Task 4), `vs["life"]`.
- Produces:
  - **Buttons:** four buttons, "Save desk / Appy / bench / door direction". A saved spot's button is marked with the existing `on` class, and a long-press clears it with `clearspot`. They sit in the same absolute layout as `vperch` without overlapping anything.
  - **Where Tudor is:** a line such as "Tudor: at the bench" (or "Tudor: unknown").
  - **Status:** `vs["life"]["place"]` and `vs["life"]["spots"]` (the names saved).
- [ ] **Step 1: Write the failing test** `test_voice_status_carries_place_and_spots`.
- [ ] **Step 2:** Run it. Expected: FAIL.
- [ ] **Step 3: Implement** the status fields and the page (ES5: `var`, no arrow functions, the dirty-write `txt()`/`tog()` helpers). Then write the docs:
  - TEST_INSTRUCTIONS §8h covers saving the spots; each place reaction, triggered by walking with Appy running; a tease, praise and an Appy order at low and high grudge; the 60 s brake; focus calm; a hand during a look; and the report line Appy says.
  - ARCHITECTURE's Life section gains Places, Spots, Appy intents and Reports.
  - README gains a line for each new Personality page control.
- [ ] **Step 4:** Run `test_life_server.py`. Expected: `N/N passed`. Open the page against `server.py --sim --no-camera --http 8099` (never 8080) and check the buttons and the line render and send `setspot`.
- [ ] **Step 5: Commit** `feat(life): spot buttons and where Tudor is on the Personality page; docs for Parts B and C`.
