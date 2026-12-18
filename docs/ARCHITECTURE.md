# Software architecture

Three processes' worth of responsibility, two of them in one Python process.

```
┌─ browser ────────────────────────────────────────────────┐
│  index.html        Move + Calibrate tabs, canvas views   │
│  cam_panel.js      Camera tab, STOP, log  (injected)     │
│  voice_panel.js    Voice tab              (injected)     │
└───────────┬──────────────────────────────────────────────┘
            │ WebSocket /ws  (JSON)      MJPEG /video
┌───────────▼──────────────────────────────────────────────┐
│ server.py                                                │
│   kinematics      fk / fk_planar / ik / ik_auto          │
│   control_loop    50 Hz interpolate -> serial            │
│   pick_seq        hover, descend, close, lift, hold      │
│   vision (thread) ─────────► vision.py                   │
│   follow (thread) ─────────► finger.py                   │
│   voice (threads) ─────────► hearing.py    ◄── mic       │
│   gestures        ─────────► gestures.py   nod/wave/...  │
│   life            ─────────► life.py       mood, idle    │
└───────────┬──────────────────────────────────────────────┘
            │ USB serial or WiFi (TCP, dummy.local:3333), "J a0..a5"
┌───────────▼──────────────────────────────────────────────┐
│ ESP32  src/main.c    PWM only, no model of the arm       │
└──────────────────────────────────────────────────────────┘
```

## server.py

One file, deliberately. Everything that knows about the arm's geometry lives here.

**Kinematics.** A 3-link planar chain (`L1`, `L2`, `L3` above a base height `L0`) plus a
base yaw, so the arm is solved in the (radius, height) plane and then rotated. `fk()`
returns the chain `[base, shoulder, elbow, wrist, L3 tip, tool point]` plus the tool
pitch; the **last** point is the tool centre point and is what every caller should use.
`ik()` solves for the tool point. Because the tool offset depends on base yaw and the yaw
depends on the solution, `ik()` resolves it by fixed-point iteration - skipped entirely
when no tool offset is configured, in which case it is the original closed-form solve.

`ik_auto()` is the forgiving variant: if a target is unreachable it shrinks it toward the
base (up to ~66%) and sweeps the tool pitch looking for anything achievable. `move_tip()`
is the single entry point that solves, logs what it actually got versus what was asked,
and with `strict=True` refuses to move at all rather than silently going somewhere else.
The pick sequence uses `strict` for the descent, because a descent that quietly lands
somewhere else is how you crash a gripper into a table.

**Control loop.** 50 Hz. Interpolates `S.cur` toward `S.tgt` under a speed limit, writes
`J a0..a5`, broadcasts `state` every 2 ticks and vision status every 10. It also feeds
`V.tip_cur` / `V.tip_tgt` / `V.jaw_deg` so the camera overlay can draw where the arm
thinks its tool is.

**Joint convention.** `servo = zero + sign * joint_angle`, per joint, from `config.json`.
Several joints have inverted bounds (`min > max`), which is legitimate - it means the
servo counts backwards relative to the joint - so `clamp()` and `ik()` sort the pair
before using it. `joint_angles()` returns only the four arm joints; wrist roll is read
separately by `roll_angle()` because it affects the tool offset but not the link chain.

**Picking.** `start_pick` → `pick_seq`: open the gripper, set wrist roll from the object's
jaw-closing angle, hover, descend straight down, close, lift straight back to hover, and **stay there
holding it**, the gripper braked. `S.held` records what it holds and where it came from;
the state broadcast carries it. It runs as a cancellable asyncio task (`S.pick_task`); STOP
cancels it and brakes the gripper. `start_pick` refuses outright when the camera pose is
unhealthy, and while something is already held. From the hold:

**Straight down, straight up.** The descent, the lift and a put-down follow `vertical_path()`:
an exact IK waypoint every 10 mm on the vertical line through the object, solved before anything
moves, so a pick that can't finish never starts. It's solved from the bottom: the grasp at the
pitch nearest `pick_pitch` (blank: as near straight down as reaches), then each height above at
the pitch nearest the one below, never jumping more than 6°. One pitch can't do it: at hover
height the wrist reaches only pitches 30-40° shallower than at the table, and the control loop
interpolates joints, so the old two-point move swung the tool through an arc up to 14 mm off
the line, into the object. `run_path()` moves on to the next waypoint without stopping, the
joints stepping linearly at the speed slider's pace between them and easing only into the last
one, so the arm doesn't slow into every waypoint and lurch every 10 mm. A pick goes down and
up at the slider's speed; a put-down goes the last 40 mm above the table at 25 °/s. At the bottom it waits `pick_settle` (0.5 s) before
closing: `arrive()` only knows the commanded position, and the servos trail it, more so loaded,
so without the wait the jaws could close while the arm was still coming down.

**Did it really pick it up?** With Detect on and a named object, the pick brakes the jaws after the
lift and watches three fresh detection rounds (`verify_grasp()`). If the object is still seen within
40 mm of where it was in most of them, the pick missed: it logs PICK MISSED, holds nothing, and tries
again from where the camera sees it now, `pick_retries` times (default 1), before giving up. A clear
spot only means the camera no longer sees it there: the arm can hide a missed object from the
camera, so "PICK check" is a good sign, not proof. A click pick (no name) or Detect off skips the check.

| Action | Does |
|---|---|
| hand-over (`handover`; the Camera tab's Bring here; "bring it to me") | carries it to `handover_x/y/z/pitch` in `vision.json` (310, 30, 240, −15: toward the operator, up, a little to their right) and waits; the Open button or "let go" releases it |
| put down (`put_down`; Put down; "put it down") | lowers it straight down to the pick's own grasp height (`max(z_floor, table + z_grasp_offset)`), opens for 1 s, brakes, rises to hover |
| put back (`put_down` + `back`; "put it back") | the same, carried first to above the spot it was picked from |
| carry (the Camera tab's Hover while holding) | to above the tapped spot |

**The carry rule.** A move made while holding drives the gripper closed on the way, as the
lift always did, and brakes on arrival (`carry()`); between moves the gear train holds the
jaws. The 360° servo therefore never drives for longer than one move, which a hold that
can last minutes needs. Every target is checked first: `aim()` finds the pitch nearest the
preferred one that puts the tool exactly on the point (`reachable_target(exact_only=True)`),
and a point no pitch reaches is refused without moving. One gripping sequence runs at a time
(`start_seq`). Opening the gripper (a grip value above 95), a put-down, Relax grip or Relax
all clears `S.held`.

**Gripper commands in these sequences are set at once** (`grip_now()`, target and current, as the
brake always was), not ramped under the speed slider like a joint. The number is a speed, not a
position: ramped, a timed pulse spent its time getting there. A put-down's 1 s open came right
after the squeeze, and at speed 20 it ended before the command was even back past 90, so the
gripper never opened. This covers the pick's open and close, the carry squeeze, put down, and the
spoken open / close. The tablet's hold-to-move grip buttons and the gesture claps keep their ramps.

**Rest pose.** Limp, the arm falls wherever gravity takes it, so the rest pose
(`config.json` `rest`, joint angles) parks the tool on the desk: 240 mm out, tool pitched
−80°, upper arm leaning forward. It was found from the calibrated kinematics: the elbow and
the heavy wrist end as low as the joint limits allow, every joint at least 6° from its
limit, nothing but the tool near the desk. (The old values, written for the default
calibration, clamped to a pose with the tool ~290 mm up, and the old handler also ignored
the servo gain, which `rest_servos()` now includes.) Getting there is the delicate part,
since a joint-space move to a pose on the desk could sweep the tool across it. `park()`:
1. rises straight up first if the tool is lower than the spot above the rest pose;
2. goes to 60 mm above the rest spot;
3. comes straight down through an exact IK waypoint every 10 mm (`rest_approach()`), at a
   fixed 20 °/s whatever the speed slider says (`S.slow`).

It runs as `S.voice_task`, so STOP, manual control or another command ends it where it is,
and `settle()` stops it the moment Live goes off. The Rest pose button and the spoken rest
pose, relax and good night all use it. **Relax all stays immediate** and goes limp
wherever the arm is; Rest pose then Relax all is the gentle way. Calibrate → Advanced →
**Set rest here** saves wherever the arm was jogged to as the new rest pose (`setrest`, a
calibration message), because a limp arm's settling can only really be judged on the bench.

**Wake all** (`relax` with mask 0) engages every servo where it was last told to be, then sends the
arm to the start pose under the speed limit, gripper braked. Engaging in place matters after a
relax at the rest pose: that is where the arm really is, so nothing jumps, and from there the
start pose lifts the tool straight off the desk before it swings back.

## vision.py

A `Vision` class imported by `server.py`, running two daemon threads. It was once a
separate process that talked to the server over WebSocket like a browser; folding it in
removed a whole category of synchronisation problems and let the operator UI move into
the browser.

**Capture thread.** Opens the camera (DSHOW on Windows, MJPG locked), undistorts with the
stored intrinsics, detects ArUco 4x4_50 markers, and solves the camera pose.

**Pose estimation** is the part that must not be casually modified:

- `SOLVEPNP_SQPNP`, not `ITERATIVE`. Four near-coplanar points are the textbook case where
  ITERATIVE descends into the wrong local minimum. SQPNP is globally optimal.
- Solves are **rejected**, not averaged in, when they put the camera below the table (the
  mirrored branch of the coplanar ambiguity) or exceed a raw reprojection threshold.
- Rotations are averaged with `avg_rotation()`, which averages rotation *matrices* and
  projects back onto SO(3). **Rodrigues vectors must never be averaged componentwise**:
  `R(a, t) == R(-a, 2pi - t)`, so every rotation has two vector forms, and near
  `|rvec| = pi` - exactly where a downward-looking camera over a +Z-up table sits - the
  axis sign flips between frames and the mean collapses toward identity. This produced a
  mirrored overlay and centimetres of error. `test_geometry.py` pins the behaviour.
- Two reprojection figures are tracked: the **raw** per-frame solve and the error of the
  **averaged** pose in use. When they disagree, the averaging is at fault; when both are
  large, the marker coordinates or the intrinsics are.

**Geometry.** `pixel_to_table()` casts a ray from the camera centre through an undistorted
pixel onto the fitted table plane and returns arm-frame X/Y. This single function underlies
clicking, object detection and the jaw-angle estimate, so an error in the pose or the plane
shows up everywhere at once.

`pixel_to_table_h()` is a second, independent route to the same answer: a homography fitted
directly from the four marker correspondences, using neither the camera matrix nor the solved
pose. `intrinsics_check()` compares the two across the marker area. Since both share the
marker model, that error cancels and the residual implicates the intrinsics - about 3.4 mm of
disagreement per 1% of focal error.

**The homography is a cross-check, not an alternative.** Four points give 8 equations for its
8 unknowns, so it fits them perfectly no matter how wrong the marker model is, and carries no
residual to warn anyone with. PnP has 6 unknowns for the same 8 equations, and those 2 spare
degrees of freedom are the only reason a wrong marker model surfaced as reprojection error at
all. Replacing PnP with a homography would have silently absorbed a 95 mm shape error. The
homography also has no camera position to cast a ray from, so it cannot handle a point above
the table.

**Detection thread.** Lazily loads YOLO-World with editable text prompts: `detect_model`, by default
`yolov8m-worldv2.pt` (downloaded into `weights/` the first time; the old `yolov8s-world.pt` is the
fallback when it can't be had). On the bench frame the medium v2 found both pairs of pliers for
"yellow pliers" where the small v1 found one, and costs 12 ms a frame on the GPU. NMS runs across classes
(one object is one box, not a "pen" and a "pencil"), and `merge_parts()` folds a box lying mostly
inside a bigger one into it: YOLO-World boxes the jaws, the handles and the whole of one pair of
pliers separately, and each used to be a pickable target with its own centre. Each detection is then
marked with why it can't be picked, if it can't: `weak` (under `detect_conf`, 0.25; kept only for
checking a pick, not drawn), `arm` (the arm's projected link chain runs through the middle of the
box: the default prompts include "metal tool"), or `reach` (`can_pick()` in server.py finds no
straight way down onto it). Those are drawn grey and never become the target.

**The target.** `Tracks` follows objects from round to round: a detection joins the nearest track
within 30 mm or starts one, and a track unseen for 5 rounds is dropped. A track's position is the
median of its last 7, its jaw angle their axis mean (`mean_axis()`: doubled angles, so 179° and 1°
average to 0°, not 90°), its name the one it got most often. Once a pickable track has been seen 3
rounds running it is locked as the target, and it stays the target while it lives and stays
pickable, however the confidences move: before, only the top box was followed, so two objects
trading the top place reset it every round and a spoken pick waiting for three steady frames
timed out. `best_target()` returns the lock; the Pick button waits for one. Each box is then
outlined by MobileSAM (`weights/mobile_sam.pt`, ~40 MB, downloaded the first time Detect runs;
`detect_segment` in vision.json turns it off) and `_footprint()` lays the outline onto the table,
where the camera's foreshortening no longer distorts distances and angles. The grasp point is the
outline's area centroid when that is solidly on the object, otherwise the nearest part at least 60%
as thick as the thickest: an open pair of pliers has its centroid in the gap between the handles.
The jaws close across the object's long axis *around that point*, and the object's width across it
there is reported. Something round there gets no jaw angle, and the wrist roll is left alone. When
MobileSAM can't be had, `_axis()` falls back to the old way: Otsu inside the box plus `fitLine`,
which only works for a dark object on a light table (it found garbage angles on the black mat).

**Calibration data** lives in `vision.json`: arm-measured marker positions, the raw
`touched` recordings (with the wrist pitch and roll each was taken at), pick settings, and
the wrist-roll zero and sign. Saving rewrites only the sections `Vision` knows; anything else in the file
(the hand-measured `cartesian` block, a setting from another branch) is written back as it was.

## Finger follow

With **Follow finger** on, the tool hovers over the spot your index finger points at and
follows it across the table. It's for quick positioning, not precision. Most of the design is
about the arm never doing anything you didn't mean.

**finger.py knows nothing about the arm.** It has two halves, and only reports table coordinates.

- `HandTracker` is a daemon thread that runs only while follow is on. It reads `vision.frame`
  (already undistorted), runs MediaPipe's hand landmarker on a 640-px copy, and decides whether
  a hand is *pointing*: index straight, the other three curled, thumb ignored. That test uses
  MediaPipe's 3D *world* landmarks, which are metric and don't depend on the view, so the
  oblique overhead camera doesn't bend the answer. Only a pointing hand counts, so an open palm,
  a fist or a hand holding a tool never drives the arm. The fingertip pixel then goes through
  `vision.pixel_to_table()` like every other table coordinate. The tracker never raises into its
  caller: failures are logged and the observation goes `ok=False`. MediaPipe and its model file
  (`weights/hand_landmarker.task`, downloaded on first use) are optional, like ultralytics.
- `FollowController` is a pure state machine (`idle → arming → tracking → holding`) stepped by
  the control loop. It's pure so it can be tested offline, frame by frame. It does the things
  that make a hand-driven arm bearable. A **0.15 s engage debounce** means a hand passing through
  doesn't move anything. A **One Euro filter** is smooth when the hand is slow and responsive
  when it's fast. **Jump rejection** holds back a frame more than 80 mm from the filtered
  position until a second one agrees, so one bad detection can't fling the arm. A **deadband**
  stops hand tremor from buzzing the servos. The **release rewind** handles curling the finger:
  that drags the fingertip, so when the gesture ends the target goes back to where it was about
  0.15 s earlier. You meant where you were pointing, not where the curl ended. The target is
  also **led** ~30 mm ahead of the fingertip along the finger, so the arm doesn't park on top of
  the fingertip and hide it from the camera.

**reachable_target() lives in server.py**, because arm geometry lives there. When you point
somewhere, it first looks for a tool pitch that hits the point exactly, starting from the
preferred one (the pitch at the moment follow engages, or `follow_pitch` if that's set) and
moving outward a degree at a time, so the wrist turns no more than it has to. The wrist's travel
is narrow enough that, at hover height, only about ten degrees of pitch reach any given spot.
A pitch held fixed for the session would reach only a band of the table and park the tool
centimetres from where you point. Only when no pitch reaches the point does it slide the target
along the same azimuth, at fixed height, to the nearest point the arm can reach (scanned in 5 mm
rings, then bisected). The azimuth is clamped to the base's range. It deliberately isn't
`ik_auto()`: that one shrinks the target toward the base and lets the height wander, which is
fine for a one-off GO but wrong when you asked for "as far as you can in that direction". The
control loop writes only the four arm joints, at most every 50 ms, and the existing
speed-limited interpolator does the moving.

**The target height is fixed.** One camera has no depth: the fingertip pixel says which ray the
finger is on, not how high it is. So the target Z is `table_z + follow_hover` (kept
within 20-400 mm) and is never derived from the finger. You set the height yourself with the
Low / Hover / High buttons under Follow finger: a tap loads a preset (70 / 110 / 160 mm), and
holding Low or High moves it 40 mm/s from wherever it is, as far as the arm reaches. Each step
of a hold checks that the arm can still hit the held spot exactly at the new height (any pitch
in the window, `reachable_target(..., exact_only=True)`, a few ms), and stops at the last height
that works instead of letting the arm be pulled sideways; the status line then says "highest
here" or "lowest here". Far out the top comes well under 400 (about 235 mm at 380 mm out). A hold is resent every 100 ms, like
creep, and the server stops it 0.4 s after the last one, so a lost release cannot run away. A
new height rewrites the held target, so the arm rises or sinks in place even with no finger in
view. That limitation buys a safety property for free:
the arm hovers *over* the work, and can never follow a finger down into the hand.

**The parallax caveat.** To turn the ray into a table point, the tracker intersects it with a
plane `follow_finger_z` mm above the table (default 15 mm, a finger held just over the surface).
A finger held higher than that lands the target farther from the camera, by about
`Δh × (horizontal distance to camera) / (camera height)`. With the camera 600 mm up and the hand
400 mm from it horizontally, a finger 30 mm higher than assumed moves the target about 20 mm.
That's fine for rough positioning. If the aim is consistently off toward or away from the
camera, tune `follow_finger_z` rather than anything in the pose.

Estimating the hand's height from its apparent size was tried and doesn't work with this
camera. Fitting MediaPipe's 3D hand model to the image landmarks (solvePnP: all 21, the palm
only, and palm plus index), and plain palm width, length or area, all gave errors of ±70 mm or
worse with the fingertip resting on the table, against about ±10 mm needed. It is steady (2-5 mm
jitter while still) but biased: a turned hand looks smaller, which reads as farther away, and
the fitted hand scale varied 1.04-1.28 between calibrations. Real height following needs a
depth camera.

**Interlocks.** Follow is the arm acting on its own, so it gives way to anything you do.
Switching it on is refused unless Live is on, the pose is healthy, no pick is running and
MediaPipe is available. Every message turns it off except a short allowlist that cannot fight
it (speed, gripper, wrist roll, settings, detect, and Live or unlock being switched *off*). So
STOP or Esc, HOME, REST, a drag, a jog, GO, a pick, Relax, creep and every calibration control
end it. It's an allowlist because a list of the dangerous ones goes stale silently: Relax was
missing from the first one, and the next finger move would have woken a limp servo under the
operator's hand. Live going off, losing the serial port and the last browser disconnecting also
end it. An unhealthy pose while tracking only pauses it, because a pose glitch is usually brief.
While paused the controller is reset every tick, so nothing seen through the bad pose survives
it, and the finger has to arm again afterwards. Losing the hand holds the arm where it is; it never goes looking. The
gripper and wrist roll are never touched. All of this lives in the server, and the UI only
reflects `state.follow`, so two tablets can't disagree about whether follow is on.

## Voice

The Voice tab lets you say **"Dummy, come here"** (finger follow on), **"Dummy, start pose"**,
**"Dummy, relax"** (park on the desk, then go limp), **"Dummy, stop"** and about fifty more: small
moves, the gripper, picking, the camera, questions and emotes (the catalogue is below, and on the
tab's Commands page). It listens in one of two modes, chosen on the tab: **wake word**, where only speech that starts with "Dummy" counts,
or **push to talk**, where holding the button (or V on a keyboard) is the only way in and the name
is optional. Push to talk also works in wake-word mode, as a bypass for testing.

**hearing.py knows nothing about the arm**, like finger.py. It reports what it heard and a command
id; the server decides what that means.

- Audio comes from the mic in 32 ms frames: through `parec` on Linux (PipeWire / PulseAudio does
  the resampling, and no PortAudio is needed), through `sounddevice` elsewhere. **Silero VAD**
  scores each frame for speech. It's the ONNX model faster-whisper ships, run with onnxruntime,
  because an energy threshold can't tell a voice from servo whine.
- `Segmenter`, a pure state machine, cuts the scores into utterances. Speech starts after two
  frames over the threshold, ends after `end_silence` below it (with Silero's 0.15 hysteresis),
  and keeps 0.4 s from before the start so the first syllable isn't lost. Push to talk overrides
  all of it: everything between press and release, plus a 0.3 s tail, is one utterance.
- **faster-whisper** (`small.en` by default) transcribes each utterance with "Dummy" as a hotword.
  On the GPU that takes about 60-80 ms; on the CPU about 0.7 s. CTranslate2 is built against
  CUDA 12 while torch here brings CUDA 13, so `hearing.py` loads cuBLAS 12 from the
  `nvidia-cublas-cu12` wheel by full path before the model loads, and falls back to the CPU if
  that fails. Whisper's own no-speech probability above 0.5 discards the text: on noise, the
  hotword otherwise invites a hallucinated "Dummy".
- `Matcher`, pure, turns the text into a command. The wake word must be one of the first three
  words, spelled exactly (or as a learned alias), and **never** fuzzy-matched: a fuzzy match would
  make "Mummy, come here" or "my tummy" a trigger for everyone. What follows it is tried in order
  (`Matcher.parse`):
  1. **an exact phrase**, as said or with the filler words dropped, wins outright;
  2. **an object slot**: "pick up / grab / fetch / get the X", "bring me / give me / hand me the X",
     "find / look for / where is / do you see the X", with up to three words of object. "It",
     "that" and "this" mean whatever Detect sees now;
  3. **a command with an amount** (`parse_amount`): a number as digits or words, an optional mm / cm /
     degrees, or "a bit" / "a lot", accepted only for the step commands;
  4. **the fuzzy match**: character similarity at least 0.8 and 0.1 clear of the runner-up command,
     after filler words are dropped. "Hey Dummy, please come here" works; "Dummy, can you start the
     pose estimation again?" doesn't.

  A not / never / n't rules every path out. Two phrases read too much like another command to ever
  act: "slower" (like "lower") and "closer" (like "close"). They come back as unknown with a hint
  saying what to say instead. A phrase whose filler-free form would read like another command
  counts only as said in full: "let go" opens the gripper, but its filler-free "let" is too close to
  "left" to match on its own. `test_voice.py` checks that every phrase maps to its own command and
  that no two commands' phrases come within the threshold, apart from a short list of pairs that
  sound different and are fine said as they are.

**The wake word isn't a separate model.** Every utterance the VAD finds is transcribed, and it counts
only if it starts with the name and the rest is a command. A dedicated spotter (openWakeWord,
Porcupine) would need a custom model trained or an account, and a two-syllable word like "dummy" is
where those are weakest. Whisper needs nothing trained, the word can be changed in `voice.json`, and
the tab can show exactly what was heard and why it did or didn't count. The cost is running Whisper on
all speech near the mic, which on the GPU is negligible. A bare "Dummy" opens a 5 s window in which
the command needs no name, for people who pause after it.

**Calibration** is on the tab, three steps, about two minutes:
1. *Mic check*: shows the voice-over-room margin. Under 12 dB is too quiet to be reliable.
2. *Quiet room*: 8 s of silence (servos running, ideally). It sets the speech threshold just above
   the loudest 1% of what the VAD scored there, never below 0.5.
3. *Your voice*: each command twice. When Whisper consistently writes your "Dummy" as something else,
   it learns that spelling as a wake alias, and likewise for a command phrase. `learn()` is cautious:
   an alias must look a little like the word it stands for, must not look like another command, and
   the Settings page lists everything learned with a button to forget it.

**Doing a command (server.py).** Voice is one more client of `handle()` (`VOICE`), so Live, the pose
check, pick refusal and follow's allowlist apply to it exactly as to a button. On top of that:
- **Motion is refused while Live is off**, rather than queued, since a target set now would make
  the arm jump when Live goes on.
- **Commands are refused when no page is open**, the same presence check follow uses: whoever
  talks can see the STOP button. **"Stop" is exempt**, from this and from dry run: it never moves
  anything.
- **"Relax" folds to the rest pose first** (`voice_relax`), waits until the arm arrives, and only then
  sends `relax 63`, so the arm never drops from mid-air. These cancel it: STOP, another spoken
  command, follow switching on, voice going off or into dry run, and the same manual messages that
  end follow. Even uncancelled, it checks again right before going limp: Live still on, follow off,
  and the arm at exactly the rest pose it was sent to. Anything else (a USB reconnect resets the
  target and turns Live off) leaves the arm engaged. `test_voice.py` runs these cases against the real
  control loop.
- **Nothing acts late.** Every utterance carries the `Hearing.gen` it started in. STOP, a mode change
  and a calibration starting or ending bump it, so speech still being transcribed when you press
  STOP is dropped, and so is a command that reaches the server after it.
- **Dry run** hears and shows everything and acts on nothing except "stop". The questions (where
  are you, is the pose OK, what do you see) and the voice settings still answer.

**The commands** (`hearing.COMMANDS`, `server.VOICE_DO`). The operator stands in front of the arm,
facing it, so their left is the robot's right (−Y) and "toward me" is +X.

| Group | Say | Does |
|---|---|---|
| Moves (need Live; refused while an arm joint is limp) | up, down, left, right, toward me, away | the tool 20 mm that way (a bit 10, a lot 50, a number capped at 50). It lands on that point exactly, at the pitch nearest the current one, or doesn't move and shakes its head. While following, up and down change the hover height and follow stays on |
| | turn left / right | the base 15° (at most 45) |
| | tilt up / down, point down | the tool pitch ±15° about the same tip point, or straight down |
| | roll left / right, straighten | the wrist 30° (at most 90), top of the tool to your left / right; or back to roll zero |
| | open, close (let go, release, drop it; grip, squeeze) | a timed pulse, 1.0 s / 1.5 s (a bit 0.4, a lot 2.5), then the brake. A voice task, so STOP brakes it too; it doesn't end follow |
| | rest pose, wake up | `park()`; Wake all then Start pose |
| | undo, again | back to before the last spoken step (the last 10 are kept); the last step once more |
| Pick | pick up the pen, bring me the pen, pick it up | finds it (sets the detect prompt, waits up to 8 s for 3 frames of it), then picks it, and with bring hands it over |
| | bring it to me, put it down, put it back | hand-over, put down, put back (see Picking) |
| Speed, follow, camera | slow down, faster, full speed, normal speed | the speed buttons, one step or straight to 180 / 60 |
| | hover low / high, normal height | the Follow height presets |
| | find the pen, stop looking | Detect on with that prompt, then a nod (and where) or a shake; Detect off |
| | is the pose OK?, what do you see?, where are you? | answers in the Heard list, with a nod or a shake for the yes / no ones |
| Voice | yes, no; what can I say; stop listening; be quiet, sounds on | answer a pick waiting for yes; open the Commands page; voice off; sounds off / on |

**A spoken pick asks first.** With `pick_confirm` on (the default; Voice → Settings → Confirm picks),
the pick hovers over what it found so you can see its choice, plays a rising chime, and the chip
reads SAY YES with a countdown. "Yes" within 8 s runs `start_pick` there. "No", silence, STOP or any
other command cancels it (`voice_ask()`, a future the yes or no resolves). With it off, it picks at
once, like the Pick button. Either way every refusal of `start_pick` still applies. A command that
finishes later, like find or a pick, sends its Heard entry again with the outcome.

**The no-name window.** A bare "Dummy" opens 5 s in which the command needs no name, as before.
After a successful step the server opens the same window with `Hearing.keep_awake()`, but it then
takes only steps, again, undo, the speed words and stop. So "Dummy, up … up … left … again" needs
the name once, while "relax" said in passing still needs it. While a pick waits, only yes, no and
stop are taken without the name.

**Not by voice, on purpose**: Live (on or off), calibration and setup (set zero, flip, limits,
links, Set rest here, markers, roll zero / flip, unlock, raw servos, camera settings, pose lock),
go-to-click and pick-click (the tap on the video is right there), dictated coordinates, continuous
motion ("keep going": a voice STOP lands 0.3–1 s late), and "pick that" while pointing (it would
descend where the hand is). No spoken replies either: like the film's Dummy, he answers with beeps
and gestures.

The Voice tab's own messages (`voice_set`, `voice_ptt`, `voice_train`, `voice_mics`) are in
`FOLLOW_SAFE`: changing a voice setting doesn't end follow. A push-to-talk hold is resent every
100 ms, and the server releases it 0.4 s after the last one. Short beeps on the laptop say "heard
the name", "done" and "refused"; the mic ignores the audio while one plays. The last 20 utterances
stay in memory for the tab's play buttons, and nothing is written to disk.

## Personality

DUMMY answers with his gripper as a head:

| You say | He does |
|---|---|
| "Dummy" (alone) | **nods**, then listens for the command |
| "Dummy, are you dumb?" (stupid, an idiot, broken, useless; "you're dumb") | **shakes his head**: the base swings ±10° |
| "Dummy, good boy" (good job, well done, good robot), or "dance" | a **happy dance**: base sway with the head bobbing against it, a roll wiggle, a gripper clap, a double nod |
| "Dummy, are you awake?" (ready, listening, there, can you hear me, are you happy, how are you) | **nods** |
| "Dummy, hello" (hi, bye, good morning, see you) | a **wave**: head up, the wrist rolls side to side |
| "Dummy, thank you" (thanks, take a bow) | a **bow**: one deep, slow nod that holds |
| "Dummy, bad boy" (bad robot, naughty, shame on you) | a **sad droop**: sinks slowly, looks away, comes back |
| "Dummy, …" and a short phrase that isn't a command | a **puzzled head tilt**, with a rising "hm?" instead of the "no" beep |
| "Dummy, do a trick" (show off, surprise me) | one of nod, shake, wave, bow, dance |

Each reaction has its own sound on the laptop, and the Voice tab's Personality page has Try buttons
for all seven gestures, size and speed sliders, and a switch for the clap. The bow and the droop move
at half and a third of the gesture speed (`gestures.TEMPO`), so they look solemn. The head tilt never
comes for a long sentence (more than four words after the name: that's talk, not a command), nor in
the no-name window. Extra phrases can go in `voice.json` under
`reactions`. A not / never / n't the phrase doesn't have rules a match out, so "you're not dumb" gets
nothing.

**gestures.py is choreography only, and pure.** A gesture is keyframes of joint-degree offsets from
the pose the arm is in when it starts. That's why it works from anywhere and ends where it began.
`plan()` turns the offsets into servo targets with the same sign / gain convention as
`joint_angles()`. It finds which way of the wrist tips the tool *down* from the arm's own forward
kinematics instead of assuming a sign. Then it checks every keyframe:
- inside the joint limits;
- the tool tip at least 60 mm above the table (`V.table_z`);
- never more than 40 mm below where it started.

If a keyframe fails, the whole gesture shrinks in steps to 40%, and below that it's skipped with the
reason. Near the table there's nothing at all, so at the rest pose (parked on the desk) no gesture
fits: a start pose or a wake up gets him up first.

**server.py runs it.** `voice_gesture()` checks first:
- Live is on;
- no pick is running;
- no limp arm joint. `S.limp` mirrors the firmware: it boots limp, `R` sets it, and moving a channel
  wakes it. A nod after a relax would otherwise wag the wrist on a limp arm.
- the arm isn't still moving. It plans from the target, so the rest of an unfinished move would
  otherwise run at gesture speed along a path nobody checked. Taking over from another gesture is
  the exception.
- for a spoken reaction, no relax fold is running. Reactions never interrupt one.

Then it plans, and only if the plan works does it cancel whatever is running. A reaction that has no
room therefore leaves the current gesture to finish and come home.

Roll and gripper hold nothing up, and a start pose after a relax never moves them, so a gesture wakes
those two itself, but only the ones it moves. The gripper is braked before it's woken, so a 360°
servo relaxed mid-drive can't wake up driving.

The gesture runs as `S.voice_task`, so STOP, manual control, another spoken command, follow switching
on, voice going off and losing the serial link all cancel it, exactly as they cancel a spoken relax.
It also stops by itself the moment Live is off, so nothing of it is left to happen when Live comes
back:
- **STOP holds where the arm is.**
- **Another gesture hands over the first one's start pose**, so both end there.
- **Speed:** while `S.gesture` is set, the control loop steps linearly at the gesture's own speed
  (120 °/s by default, not the speed slider, which is left alone), so keyframes land on time.
- **Follow** keeps tracking but doesn't write during a gesture, then carries on with whatever is
  pending.
- **The gripper clap** is open and close pulses of the same length, and every keyframe of a gesture
  that claps sets the gripper (back to the 90 brake unless it's clapping). `run_gesture`'s `finally`
  brakes it however the gesture ends, the same dead-man rule as `pick_seq`. A 360° servo isn't
  exactly symmetric, so the jaws can drift a little per dance; the clap can be switched off.

A bare "Dummy" nods, and a short miss tilts his head, only when no voice task is running, so neither
interrupts a relax fold or another gesture. A step refused at the reach limit, a find that saw
nothing and a "no" answer shake his head through the same path, and only when a gesture can run.

## Life

On top of the personality, DUMMY has a life: he moves on his own now and then, and he has a mood
that lasts. It has three modes (Voice tab > Personality, or `life_mode` in `voice.json`):

| Mode | Resting state | What he does on his own |
|---|---|---|
| Off | as before | nothing. Reactions to what you say are the plain gestures from the table above |
| Dozing (the default) | on the desk at the rest pose, **engaged** (the joints resist a push), not limp | gets up when something happens, reacts, makes small idle moves while he's up, and after 2 minutes of nobody touching him yawns and folds back down to rest: from the perch, or from a pose he got to himself, never from one you put him in |
| Awake | holds the perch pose in the air | gets up to the perch by himself, makes small idle moves now and then, never settles; told to rest, he stays down until you next talk to him, he reacts, or the mode changes (nothing of Appy's or of a place gets him up meanwhile) |

"Dummy, relax" still goes limp in every mode. Life never turns Live on and never wakes a relaxed
arm joint. Mood changes how he does a thing (size, tempo, which variant, the pitch of his beeps),
never whether: a real task is never refused because he's sulking.

**life.py is the mind, and pure.** It has no server, no asyncio and no serial. Time only comes in
through an injected `clock` and `wall`, and randomness through an injected `random.Random`, so
`test_life.py` runs it offline and repeatably.
- `Mood` is four numbers: **score** (-1 to 1; praise, thanks and hello lift it, a scolding drops
  it; it halves every 8 hours), **energy** (from the hour of the day: low in quiet hours, best
  late morning, a little extra just after you've talked to him), **attention** (grows while nobody
  touches him, full after 30 minutes) and **grudge** (held against Appy after a tease, halves
  every 2 hours). It also keeps the last 20 events for the page, and `dump()` / `load()` for
  `life_state.json`.
- `Ctx` is what the server tells `Life` each time: the mode, whether every gate passed
  (`can_move`), the pose (`rest`, `perch`, `other` or `limp`), the quiet hours (`from == to` means
  none), `idle_every`, `placed`: a person put the arm where it is, and `hand`: the closed gate is a hand in view.
- Two latches keep him obedient. **Told to rest:** `Life.told_to_rest()` (the server calls it for
  the Rest pose button and "Dummy, rest pose", both `rest_seq()`) stops Awake getting up from rest
  until the next `touch()`, `react()` or a mode change seen in `step()`. Meanwhile, down at rest
  (`Life.resting()`), a place event is dropped, Appy's dig, praise or mention only reaches the mood, and
  Appy's own order is refused: Tudor's rest wins, at the cost of fewer reactions while he rests. **Placed:** Dozing settles
  only from the perch or from a pose life produced. The server's `S.life_placed` is set by anything
  that moves the arm for a person (a page message that hushes life, STOP, a spoken command with the
  `c` flag, follow) and cleared when life next changes his pose (a rise, settle or ease-back, or a
  spoken reaction's rise) or he is spoken to with a reaction. His idle gestures end where they began,
  so they leave it alone.
- `Behaviour` is what comes back: a `gesture`, a `rise`, a `settle` or a `back` (the server's own ease-back to the perch after a hand stopped him), with jittered keyframes
  (`gestures.vary`), a size and a tempo shaped by the mood, and a `why` for the log and the page.
- `Life.react()` picks a variant of a reaction (a hello is a wave, sometimes a wave and a nod; a
  low score gives a smaller, slower one; never the same variant twice running when there's a
  choice). `Life.step()` is called every 10th control-loop tick and returns the next unprompted
  move or nothing. An idle move that comes due while a gate is shut is dropped, never queued.
- The idle moves are the gestures `breathe` (a slow few-degree wrist pitch), `glance`, `fidget`,
  and for a lonely, lively or sleepy DUMMY a `wave` or a `yawn`; `perk` is a little bounce for
  good news. They run about every `idle_every` seconds (default 120, randomised x0.5 to x1.5),
  and not at all in quiet hours (default 23:00 to 08:00). The **chatty test mode** (voice.json
  `chatty`, the Personality page's Chatty test switch) draws that gap from 20 to 40 s instead
  (`CHATTY_IDLE_S`), to watch him and Appy without long waits. It is the only thing it changes:
  every gate below, the 30 s hush, the 20 deg/s pose changes, the settle after 2 min and the
  reactions are the same, and quiet hours still win. Part A has no other timers that pace his
  reactions to Appy (teases, praise and presence are Parts B and C).

**server.py decides whether he may.** `life_gates()` runs these in order and the first one that
fails is the reason (`why`) the page shows:
1. personality on, Live on, no pick running, no relaxed arm joint (`gesture_check()`);
2. a page is open (with none, nothing moves);
3. follow is off;
4. no pick is waiting for a yes;
5. he isn't holding something;
6. no other voice task is running;
7. the arm is still: no jog in progress and every joint at its target;
8. nobody used the controls for 30 s (`LIFE_HUSH_S`). A move from a page, STOP (spoken or on the
   page) and turning Live on all start this hush. So do the page's roll, gripper, jaws and gesture
   Try buttons (`LIFE_TOUCH`): follow lets those through, but for life they are a hand on the
   controls, and they also stop a move of his own first (it sets whole poses, so it would undo them);
9. the hand check can see, and sees no hand (and none for the last 3 s);
10. the camera is on the arm: its newest frame shows at least one of his markers (`markers_seen()`).
   Turned away (to Appy's whiteboard, say) it would see no hand near the arm however close one
   was, so none of his markers in view holds him still too ("the camera can't see the markers
   around him"), and stops a move of his own under way, like a hand does. Only where the camera
   looks counts here: how well the calibration fits the markers (`V.pose_health()`, the badge) is
   for picks and the CV, and never holds his own moves (18 Dec: a mean reprojection flapping at
   its 3.0px limit stopped his waves with every marker in view).

His own move runs as `S.voice_task`, so STOP, manual control, another command, follow, voice off,
a lost link and the last page closing all cancel it, and it freezes where it is rather than
finishing. Voice wins over his own moves: a spoken command or reaction takes over from a rise,
settle or ease-back, planned from where the arm is then.

**`voice_cancel()` holds the arm.** When the task it cancels is a move of his own (`life_owns()`)
or a spoken reaction's rise off the desk (`S.rise_task`, from `life_rise_and`), it first sets the
target to where the arm is (`hold_here()`), synchronously at the caller, and then cancels. A
cancelled rise's `finally` resets `S.slow`, so without the hold the rest of the crossing would run
at the slider's speed, with nobody's page open. It lives in `voice_cancel()` so every caller is safe
by default, including new ones on other branches: **a merge of `fix/wifi-link-lost` must keep the
hold in its new `link_lost()` path**, which it does as long as that path calls `voice_cancel()`
(and doesn't cancel `S.voice_task` directly). A spoken rise is still not "his own": a hand in view
doesn't stop it, only the things that cancel any spoken command.

**The hand check shares `HT` with follow.** While life is on and there's a camera, the same hand
tracker follow uses runs at a low rate (5 Hz) so he can see a hand on the table; follow runs it at
full rate when it's on. It stops again (unless follow is running) when life is off, or when he
couldn't move anyway: no page open, Live off or an arm joint relaxed, so MediaPipe isn't run for
nothing. Started again, it has no look yet, so the blind gate holds him until its first one. Every tick
records `S.hand_at` when it sees a hand, whatever else is holding him still. A hand in view
stops a move of his own where it is; so does the check going blind (no camera, an error, or its
newest look more than 1 s old), because if he can't check he doesn't move. Once the hand has been
gone 3 s he eases back to the perch, if the hand stopped him halfway somewhere, at 20 °/s.

**Rise, settle and the perch.** The **perch** is the awake pose life holds and gestures from: the
start pose, unless you saved another with Voice > Personality > **Save perch here** (`setperch`,
stored in `config.json` as `perch`). It's refused while an arm joint is relaxed, and if the tool is lower than the top of the way
down to rest, because `rise()` crosses from there to the perch. `rise()` is the reverse of
`park()`: straight up through `rest_approach()`'s waypoints, then over to the perch. `settle` is
a slow yawn and then `park(slow_all=True)`, so the whole way down is slow and he ends engaged.
Every unprompted pose change (rise, settle, ease-back) runs at `REST_DESCENT_DPS` (20 °/s), not the
speed slider. Gestures run at the gesture speed, capped at 180 °/s whatever his mood says
(`GESTURE_SPEED_MAX`). A spoken reaction while he's at rest rises first and then reacts, as one
cancellable task (`life_rise_and`), and only if the reaction would fit at the perch. Whenever his
pose changes this way (a rise, settle or ease-back, or a spoken reaction's rise), `S.voice_undo` is
cleared, so "Dummy, undo" can't jump from the perch or the desk to a pose from before it.

**Places (Part B).** Appy says where Tudor is (`POST /appy/presence`: `desk`, `workbench`, `doorway`,
`corner`, `out`, `unknown`; older than 120 s is `unknown`, and the page shows it as "Tudor: at the bench"). Only
a change of place, or an arrival (`first_today`, or a numeric `away_s`), makes `Life.presence()` keep an event:
Appy's 60 s heartbeat with the same place reacts to nothing. `life_tick` turns the event into a "seq" when the gates
allow it. It waits out only a hand in view (`Ctx.hand`), up to `PLACE_WAIT_S` = 10 s for the hand to go plus
`HAND_HOLD_S` = 3.5 s (the hand gate stays shut 3 s after the hand has gone, so a hand leaving 9 s in still lets him
greet); in dry run it is dropped (`Life.drop_place()`: nothing Appy causes moves him); any other closed gate
(busy, holding something, the controls just used, blind...) drops it at once. A pose a person placed off the perch
(`placed` and pose `other`) gets no place reaction at all: that pose stays set. A greeting saves `greeted` at once,
so a restart the same day doesn't greet again. The first arrival of the day is a
wave and a perk (and a nod when he's in a good mood) from the door spot; back after 30 minutes or more away, the
same toward where Tudor is now; at the desk a small wave, at the bench a perk (a dance when his energy is high),
at the corner a glance, going out a sad droop (only with a positive score). A corner or "out" while he is at rest
gives nothing (a droop needs him up). In quiet hours and in Appy's focus (calm) every place reaction above runs at `CALM_SIZE` = 0.6 of its size (arrival,
long away, desk, corner, out), with one exception: **at the bench in Appy's focus he makes no gesture**, he only
looks toward the bench spot (in quiet hours the bench reaction still runs, at 0.6).

**Spots.** A spot is a direction he looks toward: a base angle and a pitch, saved in `config.json` under `spots`
(`desk`, `appy`, `bench`, `door`). The Personality page's buttons send `setspot` (tap) and `clearspot` (hold 0.7 s);
the page status `vs["life"]` carries `place` and `spots` (the names saved). `setspot` is refused while a joint is
relaxed, with no camera, and when the camera can't see his markers at that pose: facing a spot where he can't
see his markers would trip the "camera lost the markers" stop and he'd hold there, so save each spot from the
perch with the markers in view (the `appy` spot above all). A look moves at `LOOK_DPS` = 60 °/s at most (or the
gesture speed if slower) from the perch, 20 °/s (`REST_DESCENT_DPS`) from anywhere else, and is skipped if its
path would come near the table (`look_clear`). A spot not saved, or one outside the joint limits, skips the look
and he reacts from where he is. `turn_back` doesn't look first: it swings from the perch, away from the
`appy` spot. After he faced a spot his next idle move is a "back" (the `back` behaviour): he eases to the perch,
in Appy's focus and in quiet hours too (easing back isn't seeking attention, and Awake has no settle to do it).

**Appy's intents.** `Life.appy(intent, ctx)` and `react(..., intent)` serve `POST /appy/say`'s `intent`.
`tudor_asked` is Tudor's relayed request and unchanged. `appy_own` (Appy's own idea) is answered by the grudge:
below 0.3 a head tilt at Appy and then the gesture, from 0.3 a slower gesture and then a shake of the head, from 0.6
a refusal (a shake or a mock) that ends Appy's job `ok: false` ("refused: <did>"). `appy_tease` is answered with a
turn_back, a shake or a mock (the grudge weights turn_back and mock), `appy_praise` with a pleased bounce, and
`appy_about` (plain talk about him) with a head tilt at Appy, which has its own `APPY_ABOUT_GAP_S` gap and never blocks
a comeback. Any other intent is talk, never an order (`APPY_TALK_INTENTS`; a misspelt one is ignored, fail-closed).
The mood hears teases and praise always, dry run or not; in dry run nothing moves and Appy gets `ok: false`.
**What he picked, and why** (the Voice tab's **Appy** page): `Life.appy_log` keeps his last `APPY_LOG_N` = 8
reactions to Appy (memory only): Appy's line, what he did or that he didn't answer, why (the gate or gap that held
him, focus or quiet hours; for an answer, the options he picked from with their weights, the grudge's share, and for
round 2+ the chance that kept the exchange going against the roll), and the grudge before and after. Under the grudge
bar (marks at 0.3 and 0.6, the attitude steps for `appy_own`), the page shows the newest six. The server adds its own
notes the same way (`note_appy`: an `appy_own` refused at `appy_own_gate`, dry run), and a line he only noted says
why in its result too ("noted (grudge now 0.45), didn't answer: a hand is in view").
**The bicker brake:** one Appy-directed reaction per `APPY_REACT_GAP_S` = 60 s. In quiet hours, in Appy's focus
and in calm he makes no comebacks and shows no attitude: an `appy_own` order is played plainly. "Good boy" heard
by both ears (DUMMY's own and Appy's relay, which comes after a model turn, or first) feeds the mood and moves him
once: `life_feeds()` pairs each hearing with at most one of the other ear's within `FED_PAIR_S` = 30 s, so "good
boy" said twice still counts twice.
**Every move Appy causes is hand-gated:** an `appy_own` answer (plain or with attitude) and a tease, praise or
about reaction never start with a hand in view or within 3 s of one, and a hand stops them, as for his own moves.
With life off or crashed, no camera or a blind hand check, Appy's own gesture orders are refused ("his own idea"
needs the check; with life crashed a tease, praise or mention is only noted too), and so they are with follow on,
down at rest after Tudor told him to rest (`Life.resting()`), while he holds something (a dance or a mock would open the gripper on it), while a pick
waits for Tudor's yes (checked before that "no", so Appy's order never answers the question), and on a pose a person
placed off the perch (`appy_own_gate`). A tease, praise or about reaction goes through `life_gates()` (holding and
the yes question close it too) and `Life.appy()` gives none on a placed pose: the mood still hears it. An `appy_own`
order feeds the mood only as attention (`command`), never as Tudor's praise, hello or thanks; Tudor's relayed
requests are unchanged.

**Reports.** At the end of every sequence aimed at Appy (`life_seq`, in one place: a tease, praise or about
reaction, and an `appy_own` answer with attitude; `at` is always `appy`) the server pushes a `report` event to
Appy: `{did, why, at, mood, ok, interrupted}`, plus `refused: true` on a refusal that played out. Place reactions,
idle moves and plain `appy_own` orders send none. A move cut short
(a hand, STOP) reads "<did>, but was stopped partway" with `ok: false, interrupted: true`. Exactly one report however
it ends: a task cancelled before it first ran (a STOP in the same loop turn) never reaches `life_seq`, so the task's
done-callback (`life_task`) sends it then (`Behaviour.reported` keeps it to one). See docs/APPY.md.

**The mood is saved** in `life_state.json` (not in git) after each reaction, written
atomically and reloaded at startup, so a restart keeps the score. Anything missing or bad in it
falls back to a default. If `life.py` can't load, `LIFE` is `None` and the personality works as
before.

**Settings** (`voice.json`, the Personality page): `life_mode` (`off`, `dozing`, `awake`),
`idle_every` (30 to 600 s), `quiet_from` and `quiet_to` (hours 0 to 23), `chatty` (true or false, off by default). A hand-edited value
that isn't a number in range is read as its default (`life_setting()`), and without hearing
(`HEAR` is `None`) life is off. The page also shows his mood bars
(happy, energy, needs attention), the last events, in plain words why he's still right now or
when his next move is due, where Tudor is (`vs["life"]["place"]`), and the Perch / Desk / Appy / Bench / Door buttons (a
saved spot's button is lit; `vs["life"]["spots"]` lists them).

`test_life.py` checks `life.py` on its own (decay, persistence, variants, the settle timer, nothing
unprompted when the server says no). `test_life_server.py` runs the server's side against the real
control loop: the gates, the hush, the hand check, rise and settle, voice winning, and STOP.

## Frames and the chain of trust

Each layer is only as good as the one under it, which is why CALIBRATION.md has a strict order:

```
camera intrinsics     camera_matrix.npy      from a checkerboard
      ▼
link lengths + joint zeros                   config.json
      ▼
tool centre point                            config.json "tool"
      ▼
marker positions      measured BY THE ARM, so they inherit everything above
      ▼
table plane           fitted from marker Z values
      ▼
camera pose           solvePnP: markers in arm frame vs. their pixels
      ▼
every table coordinate the system produces
```

Marker positions being arm-measured is a deliberate choice: it puts the camera into the
arm's own space, so systematic FK errors partly cancel instead of adding. The cost is that
nothing is ever checked against an external ruler, so an FK error is invisible. See
ROADMAP.md.

## Browser UI

`index.html` is the original console - Move and Calibrate tabs, a side view and a top
view on canvases, drag handles that drive IK, and a calibration wizard for joint zeros,
signs and limits. It knows nothing about the camera.

`cam_panel.js` is a self-contained IIFE that the server injects before `</body>` when
serving `/`. It adds the Camera tab, a STOP button, and a log panel visible from every
tab. Keeping it separate means the camera UI can be rewritten without touching the
original console. `voice_panel.js` is injected after it the same way and adds the Voice tab.

## Testing

`test_geometry.py` runs offline - no camera, no arm, no serial port. It builds a synthetic
camera over the real marker layout from `vision.json`, so the whole solve → average →
raycast chain is checked against known ground truth, including reproducing the coplanar
pose ambiguity through IPPE and asserting the gates reject the wrong branch. The kinematics
half round-trips IK → FK with a rolled, offset tool across the roll range.

```bash
python test_geometry.py        # or: pytest test_geometry.py
```

`test_finger.py` feeds synthetic hand landmarks to the pointing test (pointing, open palm, fist,
V sign, bent index) and drives `FollowController` frame by frame through engage, hold, rewind,
jump rejection, deadband and re-engage. `test_geometry.py` covers `reachable_target()` and checks
that the raised-plane raycast recovers a known point above the table.

`test_voice.py` feeds transcripts to the matcher (wake word, chatter, look-alike words, push to
talk, learned aliases), made-up speech probabilities to the segmenter (pre-roll, blips, hysteresis,
push to talk) and takes to the calibration's `learn()`. With `DUMMY_VOICE_CLIPS=<folder>` it also runs
real WAVs through the whole chain. A wrong action fails it outright, and misses may be up to 5%.
It also guards the whole catalogue (every phrase maps to its own command, no two commands read
alike), the amounts and object slots, and runs the spoken commands against the real control loop:
steps that move exactly that far in the operator's frame or are refused without moving, the
gripper pulse that always ends braked, a pick that never descends without a yes, and the no-name
window that takes only steps. `test_geometry.py` runs the pick, hand-over and put-down sequences
against a fake `move_tip` (the gripper squeezes while carrying, brakes whenever it stops, never
opens over a spot it can't reach), and checks the rest pose (on the desk, clear of the limits) and
`park()`'s straight-down approach.
`DUMMY_VOICE_WAV=<folder>` makes the server play WAVs instead of the mic, for testing the tab with
no one talking.

`test_gestures.py` checks `gestures.plan()` on its own: the nod dips first, keyframes stay inside the
limits and away from the table, gestures shrink near a limit and refuse near the table, the gripper is
braked between claps, and every gesture ends where it began. It also runs the server's gestures
against the real control loop, sampling the tool every tick:
- they come back to the start pose and never get near the table;
- they're refused with Live off, a limp arm, a pick running, or personality off;
- STOP holds, and a dance cut off mid-clap leaves the gripper braked;
- the real `follow_tick` pauses during a gesture and carries on after.

`test_markers.py` and `calibrate_camera.py` are interactive hardware tools, not tests.
