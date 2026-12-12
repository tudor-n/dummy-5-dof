# DUMMY's life: moving on his own, mood and memory, presence, and Appy

Status: design, approved approach (option 1), not built.
Related: the Appy link (branch `feat/appy-link`, `appy_link.py`, `docs/APPY.md` there), the Appy-side
robots design (`~/dev/appy-robots/docs/superpowers/specs/2026-12-12-robots-design.md`), Appy's
presence (`~/dev/appy-main/presence/`).

## Why

Today DUMMY is a tool that does tricks. Every gesture (nod, shake, dance, wave, bow, huh, sad) answers
a spoken command, plays identically every time, and between commands he is a statue. Tudor wants him
to feel like a creature that lives in the lab: he knows where Tudor is, looks at him, waves when Tudor
is at the coding desk, gets excited when Tudor sits down at the workbench. He has a mood that comes
from how he's been treated and what time it is, and he remembers across days. He also has a
running teasing friendship with Appy, the desk assistant.

## Goals

- **Moves on his own.** Three modes: **Off** (today's DUMMY: moves only when told), **Dozing**
  (the default), **Always awake**.
- **Knows where Tudor is** (from Appy) and reacts to it: looks toward him, waves at the coding desk,
  gets excited at the workbench, makes a bigger greeting the first time each day.
- **Has a mood that lasts:** a praise/scold score with Tudor, energy from the time of day, a need for
  attention that grows while he's ignored, and a grudge toward Appy. The mood shapes how big and how
  fast he moves and which reaction he picks.
- **Remembers across days:** the score and grudge survive restarts. The first sighting of the day
  is special, and yesterday's scolding makes him a bit shy today.
- **Never canned:** each reaction has variants and small random jitter, and never repeats the same
  variant twice in a row.
- **Teasing friends with Appy.** Appy (to DUMMY's right) treats him as an annoying puppy / golden
  retriever. DUMMY answers with attitude: turns his back on Appy, shakes his head at Appy, or mocks
  him (the gripper yapping like a mouth, facing Appy). He reports what he did so Appy can retort.
- **Legible:** the Personality page shows his mood and the last things that changed it, so his
  behaviour never feels random.

## Non-goals

- Speech. DUMMY keeps his earcons; Appy is the one who talks.
- Seeing Tudor himself. Where Tudor is comes from Appy. DUMMY's own camera is used only for the
  hand-safety check and gaze at the bench (see Part B).
- Idle motion in the firmware. Possibly later, not here.
- Changing how real tasks work (picks, moves, follow, calibration).

## Anti-goals (failure even if it works)

- **Irritating.** Servos are loud MG996Rs and Tudor works next to him. Unprompted motion must be
  rare enough and small enough that it reads as "alive", not "fidgety". Quiet hours and focus
  mean calm.
- **Unsafe.** No unprompted motion with a hand in his reach, during a pick, during follow, while
  someone is using the controls, or with Live off.
- **Disobedient where it matters.** A real task (a pick, a move, STOP, relax), whoever relays it,
  always gets done. Only the attitude around it varies.
- **Endless bickering.** Two robots arguing while Tudor works. At most one comeback per exchange,
  and none in Appy's focus mode.
- **Arbitrary.** A mood Tudor can't explain. Everything that moves the mood is logged and shown.

## Constraints

- **Safety rules already in the server stay authoritative.** Every unprompted move goes through the
  existing gesture runner (`voice_gesture` / `run_gesture` as `S.voice_task`): `gesture_check()`
  (personality on, Live on, no pick, no limp arm joint), the plan against joint limits and the
  table, and cancellation by STOP, manual control, another command, follow, voice off or losing
  the link.
- **A page means a STOP button on screen.** `S.clients` is the set of open pages. Appy is never one
  of them (it talks plain HTTP to `/appy/*`). Life follows the same rule: it moves only
  while at least one page is open (`S.clients` not empty). Closing the last page cancels a running
  life move, as `client_gone()` already does for every voice task. (Tudor: DUMMY has to be open to be
  controlled anyway, and Appy's wake opens the desktop app.)
- **The arm is cheap.** Hold current heats the servos. Dozing therefore sits on the desk at the rest
  pose, engaged but carrying almost nothing. Only Always awake holds a pose in the air for hours.
- **The rest pose is on the desk.** No gesture fits there (`plan()` refuses near the table). Getting
  up from rest must be the reverse of `park()`: straight up first, never a sweep across the desk.
- **The tablet page is ES5 on an Android 4.2 WebView** (see `design_handoff_tablet_ui/README.md`):
  no CSS grid, no transitions, dirty-write helpers, the 10 Hz render throttle.
- **Other sessions are editing this repo.** `server.py` is touched by the WiFi fix and the Appy
  link. Keep new logic in new files (`life.py`, `test_life.py`) and keep `server.py` changes thin
  glue.
- **Pure and tested offline**, like `gestures.py` and `FollowController`: `life.py` takes an
  injected clock and random source and never touches the arm.

## Approaches considered

1. **DUMMY owns his own life (chosen).** A pure `life.py` holds mood, memory, modes and the choice
   of reaction. Events go in (Tudor's place, what was said, what Appy did, the clock). Behaviours come
   out and run through the existing gesture runner. Appy only reports facts and relays orders with
   an intent. DUMMY stays alive with Appy off (he loses only where Tudor is). It can be tested offline.
   Most of the code is in new files.
2. **Appy is the brain.** Appy's LLM decides DUMMY's feelings and sends gestures. Less code here and
   cleverer exchanges, but DUMMY is lifeless whenever Appy is down. Idle motion needs a fast local
   loop that an LLM can't provide, and the mood would live in another project, untested here.
   Rejected.
3. **Idle life in the firmware.** Smooth and needs no server, but blind and moodless, and it fights
   the server for the joints. Rejected as the core. Maybe a later add-on.

Appy's LLM still writes Appy's own comebacks. DUMMY picks his own reaction from the intent Appy sends.

## The design

Three parts, each usable alone, built in this order. Part A needs nothing from Appy. Parts B and
C build on `feat/appy-link`.

### Part A: life, mood, modes

**`life.py`** (new, pure). A `Life` object with:

- `feed(event, now)`: things that happened. Spoken praise / scold / hello / thanks / reactions,
  any command (attention), a pick done or failed, manual control, Tudor's place, Appy's intents.
- `step(now) -> behaviour | None`: called from the control loop at a low rate (a few Hz). Returns
  at most one behaviour to start: a gesture name with size/tempo modifiers, a pose change (perk up,
  settle down, look toward a spot), or nothing.
- `snapshot()`: the mood and the "why" list, for the page and for Appy's reports.
- `load(dict)` / `dump() -> dict`: persistence.

**Modes** (a setting next to the existing personality settings):

| Mode | Resting state | Unprompted motion |
|---|---|---|
| Off | as today | none. Reactions to commands keep today's behaviour |
| Dozing (default) | at the rest pose on the desk, **engaged** (not limp) | perks up (rest -> a "perch" pose, straight up first) for an event, reacts, then settles back to rest after a quiet spell |
| Always awake | holds the perch pose | idle micro-motion now and then, reacts at once, never settles |

"Dummy, relax" still goes limp in every mode. Life never un-limps the arm itself, and never turns
Live on. (Appy's `/appy/wake` is the way to wake him from limp.) When Tudor goes **out**, Dozing
settles to rest. Always awake stays perched, low energy.

**Mood** (numbers in `life.py`. Defaults are the builder's call and are tuned on the bench):

- **score** (praise vs scold, with Tudor): -1..+1. "Good boy" +, "bad boy" -, thanks a little +.
  Decays toward 0 with a half-life of hours (default 8 h), so one scolding doesn't sour a week.
  Saved.
- **energy**: from the time of day (low late at night and early morning, peak late morning; the
  "bedtime" hours are settings), lifted a little by recent interaction.
- **attention need**: grows while Tudor is in the room and nobody has spoken to DUMMY. It resets on
  any interaction. High need plus high energy means he tries for attention (a glance, a little
  wave). High need plus low energy means sleepy (a slow droop, settle down).
- **grudge** (toward Appy): rises with Appy's teasing and decays with a half-life of about 2 h.
  Saved. Never touches the score with Tudor.

**How mood shows:**

- Size and tempo multipliers on every gesture: a high score and high energy mean bigger, quicker and
  bouncier; a low score or low energy mean smaller, slower and a little shy.
- Which reaction is chosen: weighted choice among variants. A low score makes the hello a small,
  slow wave with the head a bit down. A high score makes it a wave plus a little nod.
- Earcons follow the mood: the synthesized tones in `hearing.SOUNDS` get a pitch and tempo factor
  (happier = a little higher and quicker, sleepy = lower and slower).

**Variety:** each reaction maps to 2-4 variants (existing gestures plus new ones). Each variant's
offsets and timings get ±10-15% jitter, the same variant never runs twice in a row, and the jitter
always stays inside `plan()`'s checks.

**Idle micro-motion** (Always awake only, and Dozing only while perched): small "breathing" (a
slow few-degree wrist pitch), a glance (a small base yaw and back), a roll fidget. They're rare by
default (a "liveliness" setting sets the average gap, default about every 1-3 min, randomized).
None at all in quiet hours or in Appy's focus mode.

**Memory across days** (`life_state.json`, gitignored, written atomically): score and grudge with
their timestamps, the date of the last first-of-day greeting, the last ~20 mood events (what, when,
the effect). Yesterday's low score carries over through the slow decay, so he starts a bit shy until
Tudor is nice to him.

**New gestures in `gestures.py`** (same keyframe form, same `plan()` checks):

- `breathe`, `glance`, `fidget`: idle, tiny.
- `perk`: the excited little bounce after perking up.
- `yawn` / `droop_sleepy`: the slow settle-down flourish before going to rest.
- `turn_back`, `mock`: Part C (they need Appy's direction).
- The Appy link already adds `stretch` (the wake-up stretch).

**Poses:** `perch`, the awake pose life holds and gestures run from, is the start pose unless a
`perch` is saved (Calibrate, like Set rest here). Perk up = rise straight up off the desk (the reverse
of `park()`), then go to perch. Settle down = `park()`, but it stays engaged.

**When life may start a move** (all must hold; otherwise the behaviour is dropped, not queued):

- mode not Off, personality on, Live on, no limp arm joint (`gesture_check()`);
- no pick, no follow, no voice task running, the arm not moving;
- no manual control in the last 30 s (any page message that isn't in `FOLLOW_SAFE`-like read-only
  traffic);
- no hand within his reach (the hand check below);
- a page is open (`S.clients` not empty), the same rule as voice commands.

**Hand check:** while life is in a mode other than Off, a low-rate hand check runs on DUMMY's own
camera (the existing `HandTracker`/MediaPipe, a few Hz). A hand inside his reach freezes all
unprompted motion: he watches quietly. If the check can't run (no camera, no mediapipe, the camera
pose unhealthy), life makes no unprompted moves at all, and the page says why.

Life's moves run as `S.voice_task` gestures, so anything Tudor does cancels them at once, exactly as
it cancels a spoken gesture today.

**UI** (`voice_panel.js`, Personality page, ES5): a mode switch (Off / Dozing / Awake), a liveliness
slider, quiet-hours start/end, three small mood bars (score, energy, grudge) plus the attention
state, and the last few mood events ("praised 10:42 (+)", "ignored 2 h (sleepy)", "Appy teased
11:05 (grudge+)").

### Part B: presence and looking at Tudor

**Where Tudor is** comes from Appy: `POST /appy/presence {place, first_today, away_s}` (new, added
next to the other routes in `add_appy_routes`; part of this work). Places are Appy's: `desk`,
`workbench`, `doorway`, `corner`, `out`, `unknown`. On Appy's side it needs a small `on_place(place)`
callback in `presence/places.py` `Places._set` and a POST from Appy's robots package. That's Appy-side
work, owned by the Appy session. With no presence (Appy off, or more than about 2 min since the
last one) the place is `unknown` and life simply has no place-based behaviours.

**Spots** (saved directions, `config.json` `spots`, base yaw in joint degrees plus an optional
head-up pitch): `desk` (Tudor's chair at the coding desk), `appy` (where Appy lives, to DUMMY's
right), `bench` (where Tudor sits at the workbench). Set from the Personality page: jog DUMMY to
face it, press "Save desk / Appy / bench direction" (like Set rest here).

**Looking toward a spot** is an absolute base move (slow, at gesture speed, from perch), then the
gesture runs from there and he stays facing it until the next behaviour or settling. It goes through
the same limit check as `plan()`. This is new: today's gestures are offsets from wherever he is.

**Reactions to places** (the defaults. Variants and mood apply):

| Event | Reaction |
|---|---|
| Tudor arrives (doorway, first of the day) | perk up, look toward the doorway side, big wave, `perk` bounce; bigger if the score is high |
| Tudor arrives (later in the day, away a long time) | perk up, wave, a happy little bounce |
| Tudor settles at the coding desk | look toward `desk`, a small wave; then idle or settle |
| Tudor sits at the workbench | perk up, look toward `bench`, excited: `perk` bounce or a short dance (energy decides) |
| Tudor goes to the corner | glance after him, nothing else |
| Tudor goes out | a small sad droop or nothing (score decides), then settle (Dozing) |

**Gaze at the bench** targets the `bench` spot.

**At the bench, Appy's focus mode decides how lively he is** (Tudor):
- Appy in **focus**: DUMMY is calm too. No bench excitement, no idle motion, no comebacks. He
  watches.
- Appy in **banter** (or Appy not running): he greets Tudor on Appy's "sat at the workbench" event,
  which usually comes before Tudor's hands reach his area. If a hand is already in reach, the greeting
  waits up to about 10 s for it to leave, then it's dropped.
- **Either way, a hand within reach stops him.** A hand that appears mid-move stops him where he is,
  like STOP. Once no hand has been in reach for a few seconds, he eases back to perch. While Tudor
  works with his hands near him, he stays still and watches, even in Always awake. Following Tudor around the bench from the camera image is a later refinement, not
part of this work.

### Part C: Appy

Built on the Appy link (`feat/appy-link`): plain HTTP, Appy never in `S.clients`.

**Orders with intent.** `POST /appy/say` gains an optional `intent`:

- `tudor_asked`: Appy passing on Tudor's request. Done willingly. Mood is as if Tudor said it.
- `appy_own`: Appy's own idea ("fetch, golden retriever"). A real task still gets done, but with
  attitude around it, chosen by the grudge: a tilt toward Appy before, a slow start, or a head shake
  at Appy after. A pure gesture order from Appy may be refused with a shake or answered with a mock.
- `appy_tease`: an insult with no task ("he's just a golden retriever"). Grudge +, and DUMMY answers:
  `turn_back` (swing away from the `appy` spot, head a little high, hold, come back), a `shake`
  aimed at Appy, or `mock` (face Appy, rapid short gripper pulses like a yapping mouth).
- `appy_praise`: rare. Grudge -, a surprised, pleased little bounce toward Appy.

**Hooks the Appy link already provides** (`feat/appy-link`):
- `ev["intent"]` and `ev["source"] == "appy"` in the event `voice_act` receives. The intent defaults to
  `tudor_asked` and is capped at 40 characters.
- `server.APPY_ON_UNMATCHED`: an async hook `(text, intent, match) -> (result, ok) | None`. `/appy/say`
  calls it when no command matched and the intent isn't `tudor_asked`. Life sets it at boot so a pure
  tease reaches `Life`.
- `{"kind": "live", "on"}` events on every Live change.
- `/appy/*` answers only on localhost.

More from the link's review, which Parts B and C must respect:
- While Appy is talking (`POST /appy/talking`) and for 3 s after, `voice_event` drops what DUMMY's
  ear hears, except a stop (`APPY.echo()`). Life is fed from `voice_act`, after that filter, so it
  never reacts to Appy's own voice. Anything life reads from the ear directly must check
  `APPY.echo()` too.
- A job cut short by STOP or Live off is reported `ok: false` (`Link.interrupted`). A `report` about
  an interrupted job must not read as a success.
- `JOB_LINE` matches only the relax lines. Life's log lines are not job outcomes and need no
  matching prefix.
- In dry run, `/appy/say` answers `ok: false`.

Appy's build today sends only `tudor_asked`. `appy_own`, `appy_tease` and `appy_praise` are reserved
for Appy to start sending later. DUMMY's side handles all four from the start.

`/appy/presence` and intents also feed `Life`, so one place in the code decides what DUMMY feels.

**Reports.** After any life reaction involving Appy (and after an Appy job that carried attitude), a
`report` event goes into the Appy feed via `appy_link.Link.push("report", did=..., why=..., at="appy"
|"tudor", mood={score, energy, grudge})`, e.g. `did="turned his back on you", why="you called him a
golden retriever"`. Appy may say a line about it.

**The bicker brake:**

- At most one DUMMY reaction per Appy tease, and at most one Appy-directed reaction per 60 s
  (default).
- Appy never sends a new tease in reply to a `report`. This is a rule for the Appy side; it goes
  in the Appy design.
- No attitude and no comebacks while Appy's mode is `focus` (`Link.mode`). Relayed real tasks still
  run, plainly.

## Decided calls (the designer's, open to correction)

- Life settings sit with the existing personality settings (`voice.json`, the Personality page).
  The changing mood state lives in its own `life_state.json`.
- Dozing is engaged at rest, not limp. Life never turns Live on and never un-limps.
- The 30 s manual-control hush, the 60 s Appy-reaction cooldown, the half-lives (8 h score, 2 h
  grudge) and the 1-3 min idle gap are starting values.
- Gaze at the bench uses the saved `bench` spot. Tracking Tudor from the image comes later.
- Bigger mood effects show through size, tempo, variant choice and earcon pitch, never through
  refusing Tudor.

- **Branch base and order.** Part A ships on its own, from master. Parts B and C start once
  `feat/appy-link` has merged, and build on it.
- **Who builds Appy's side.** The Appy session (the robots design in `~/dev/appy-robots`) builds
  tagging the intents, the presence POST, reacting to `report`, and the "no tease in reply to a
  report" rule. DUMMY's side of B and C is done when it passes against a fake Appy in tests, plus one
  end-to-end bench run with the real Appy.
- **Where praise and scolding reach the mood.** Life listens to what DUMMY's own ear heard, even
  when banter mode forwards it to Appy, and also to what Appy relays with `intent: tudor_asked`. The
  two are deduped with `Link.duplicate` (the same line heard by both ears counts once). So "good boy"
  lifts the score in banter mode without needing Appy to relay it, and without triggering the dance
  twice.
- **Quiet hours and bedtime are one setting** ("quiet hours", start and end, on the Personality
  page). During them energy is low and he makes no idle motion, no attention-seeking and no comebacks.
  Place reactions still run, small and slow.
- **Appy's focus mode means the same calm:** no idle motion, no attention-seeking, no comebacks or
  attitude. Place reactions still run, small. Relayed tasks run plainly.

## Left to the builder

- Exact mood numbers, curves, decay maths and variant weights.
- The keyframes of the new gestures, and the "perch" pose default.
- How often `step()` runs, and how life's behaviours are queued against voice reactions (voice wins).
- The hand-check rate and how "within reach" is measured (the tool-to-hand distance on the table,
  or the hand inside the reach circle).
- The tests: `test_life.py` pure with a fake clock and seeded random; server-level tests in the
  style of `test_gestures.py` (life never moves with Live off, a limp joint, a pick, follow, a hand
  in reach, manual control in the hush window; STOP cancels; dozing settles to rest; Appy's tease
  path and cooldown).
- The docs: an ARCHITECTURE.md "Life" section and README lines, TEST_INSTRUCTIONS steps.

## Open

Nothing.
