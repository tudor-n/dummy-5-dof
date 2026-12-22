# Testing branch `fix/vision-registration`

Read the **Gotchas** section before you start. Several of these changes make the system
*refuse to do things it used to do wrong*, which looks like a regression if you are not
expecting it.

Revert at any time with `git checkout master` - nothing here touches `master`.

---

## 0. Before touching hardware (2 minutes)

```
cd D:\RobotArmControl
git checkout fix/vision-registration
py -3.14 test_geometry.py
```

Expect `21/21 passed`. Must be run from the repo root - the tests load `vision.json` and
`camera_matrix.npy` from the working directory.

If `python` is not found, use `py -3.14`. Bare `python` hits the Windows App Execution
Alias on this machine and fails with a Microsoft Store message.

Then a dry run with no hardware at all:

```
py -3.14 server.py --sim --no-camera --http 8099
```

Open <http://localhost:8099>, confirm the Move and Calibrate tabs still work and the arm
drawing follows the drag handles. Ctrl-C when done. This isolates "did the kinematics
changes break the UI" from anything camera-related.

---

## 1. What is already calibrated  **(read this first)**

Earlier versions of this file told you to measure the base gain and then the pitch joints.
Both are done. All four joints now carry a measured zero and gain:

| joint | zero | gain |
|---|---|---|
| base | 97.56 | 0.7635 |
| shoulder | 66.74 | 0.7109 |
| elbow | 81.98 | 0.7577 |
| wrist pitch | 236.72 | 0.6307 |

Tip accuracy, by leave-one-out cross-validation on the real marker touches: **median 11.3 mm,
worst 17.3 mm**, against 29.2 / 52.0 mm uncalibrated. Valid at table height over 228-353 mm of
reach - the 135 mm hover is extrapolation.

The marker model is hand-measured in Cartesian coordinates and involves the arm nowhere.
`tool.along` is fitted at 26.4 mm; `tool.perp` and `tool.lateral` are still zero and unmeasured.

Full detail, including which hypotheses were ruled out and why, is in `docs/ROADMAP.md`.
Measured values and their provenance are in `docs/CALIBRATION.md`.

### What to do next

In order of value:

1. **Finish tuning grasp depth.** `z_grasp_offset` in `vision.json` is at -7.6, giving a grasp
   about 2.45 mm below the table plane. It is genuinely in control for the first time - two
   separate clamps used to pin it at zero - so change it a couple of mm at a time and it will do
   what you expect.
2. **Re-touch the markers properly** to improve the pitch fit from ~11 mm toward ~6 mm. Two
   touches per marker at wrist pitches **25-30 degrees apart**, with the **roll kept constant**,
   and ideally a third with the tip resting on a box of known height. Format them as
   `marker_poses` in `servo_cal.json` and run `fit_servo_calibration.py`.
3. **Measure the off-axis tool offsets** if picks drift to one side in a way that changes with
   wrist roll. The planar fit is blind to these by construction.


## 2. Camera, no arm

```
py -3.14 server.py --sim --camera 0
```

Open the **Camera** tab. Get all four markers in frame.

**Read the status line. This is the main event.** It now shows two reprojection figures:

```
worst 1.2px  mean 0.8px  (solve 0.7px)
```

- `solve` = the raw per-frame solvePnP fit
- `worst` / `mean` = the error of the averaged pose actually driving the arm

| What you see | Meaning |
|---|---|
| `solve` small, `worst` small | **Fixed.** The averaging was corrupting a good solve, exactly as diagnosed |
| `solve` small, `worst` still large | The SO(3) averaging did not fully resolve it - send me the numbers |
| Both large (>4 px) | The pose was never the only problem. Marker coordinates or intrinsics are wrong; go do step 1 and step 4 |
| No pose at all, log says "rejected" | See Gotcha 1 below - this is the big one |

Then, without moving the arm:

1. **Grid.** Should lie on the real table, `Y0` down the robot's centre line, `X` increasing
   away from you. **It must not be mirrored.** That was the headline symptom.
2. **Yellow lines** from each marker to where its stored coordinates say it should be -
   these should be nearly zero length.
3. **Camera position.** The status line now reports the recovered camera position in arm
   coordinates. Sanity-check it against where the camera physically hangs. It should read
   roughly "robot's right, high up" - negative Y, Z of several hundred mm. A wildly wrong
   number here means the pose is wrong even if reprojection looks fine.
4. **Click each marker centre.** The reported X/Y should match that marker's stored
   coordinates within a few mm. **This is the real test** - it closes the whole camera →
   table → arm-coordinate loop without anything moving.

If step 4 passes at all four markers, the registration is fixed. If it passes at some and
not others, note *which* and by how much - the pattern is diagnostic.

---

## 3. Arm, carefully

```
py -3.14 server.py --port COM5 --camera 0
```

The arm boots limp. Nothing moves until **Live** is on. **STOP** or **Esc** cancels a pick
and brakes the gripper - know where it is before you turn Live on.

1. Live on, jog around the workspace, watch the cyan tip cross against the real gripper.
   It should track reasonably well at table height. Note *how* any error behaves: a constant
   offset points at the tool model, drift with reach points at the joint gains, and sideways
   error that changes with wrist roll points at the unmeasured off-axis tool offsets.
2. **Roll the wrist and watch the cross.** It will not move, because `tool.perp` and
   `tool.lateral` are still zero. Measure how far the *real* fingertip moves - half that
   distance is your off-axis offset, and it is the number step 4 needs.
3. Click a point, **Go to hover**. The arm should arrive above where you clicked. Height is
   the weakest axis, since every calibration touch was taken on the table.
4. Then try a pick, starting near the centre of the workspace. It ends **holding the object at
   hover over the same spot**; Put down and Bring here take it from there (§8c).

---

## 4. The remaining measurements

**Off-axis tool offsets.** `tool.perp` and `tool.lateral` are zero and unmeasured, and the
planar fit cannot see them - it uses only radius and height, both in the arm's plane. Procedure
in `docs/CALIBRATION.md` step 3: pitch -90, roll zero, jog the fingertip onto a mark, compare
with the reported tool point, then roll 180 degrees and repeat to separate the off-axis part.

**A better pitch fit.** The current one cross-validates at ~11 mm from eight touches taken at
table height. Two touches per marker at wrist pitches **25-30 degrees apart**, roll held
**constant**, plus a third with the tip on a box of known height, should get it near 6 mm. Put
them in `servo_cal.json` as `marker_poses` and run `fit_servo_calibration.py` - it will refuse
the fit and tell you why if the poses are too alike.

**Note** `tool.along` is already fitted at 26.4 mm, lumped out of the effective link length. A
touch cannot separate "the forearm is longer" from "the tool sticks out further", so if you
measure the tool physically, expect to adjust both.

---

## 5. Finger follow (branch `feat/finger-follow`)

With **Follow finger** on, the arm hovers over the spot your index finger points at and follows
it around the table. Only a *pointing* hand moves it: index finger straight, the other fingers
curled. An open hand, a fist or a hand holding something is ignored.

### 5a. Install and offline checks (no hardware)

MediaPipe is optional, like ultralytics. Install it, but check it hasn't swapped out your
OpenCV, because the ArUco pose needs the `opencv-contrib` build:

```
py -3.14 -c "import cv2; print(cv2.__version__, hasattr(cv2, 'aruco'))"
py -3.14 -m pip install mediapipe
py -3.14 -c "import cv2; print(cv2.__version__, hasattr(cv2, 'aruco'))"
```

Both lines must print the **same version** and `True`. If they don't, pip replaced OpenCV: run
`py -3.14 -m pip install --force-reinstall opencv-contrib-python`, then reinstall mediapipe with
`--no-deps`.

```
py -3.14 test_finger.py
py -3.14 test_geometry.py
```

Both should pass. Then:

```
py -3.14 server.py --sim --no-camera --http 8099
```

On the Camera tab, tap **Follow finger**. It should **refuse** and stay off, with a log line
saying why (no camera, so no pose). That's correct.

The first time follow switches on for real, it downloads its hand model (a few MB) into
`weights/`, so that first time needs internet. If the machine is offline, copy
`hand_landmarker.task` into `weights/` by hand (the download address is in `finger.py`).

### 5b. On the arm

Keep a hand near STOP the whole time. **Esc** works too.

1. Start the server with the arm and camera as in section 3. Check the pose chip says
   **POSE OK**. Turn **Live** on and set the speed to **20** (the lowest).
2. On the Camera tab, tap **Follow finger** (or press **F** on a keyboard; F turns follow on only from the Camera tab, but off from anywhere). The button turns
   white and the line under it says `FOLLOW: show a pointing finger`. Nothing moves yet.
   - If it stays off, open the log: it's refused when Live is off, the pose isn't healthy, a
     pick is running or MediaPipe isn't installed.
3. Point at the middle of the table, with your fingertip just above the surface (a centimetre
   or two: that's the height the aim assumes, see 5c). Within a moment the button turns **amber** (arming), then **green** (tracking), and
   the arm rises to its hover height (110 mm) and moves over a spot **just ahead** of your
   fingertip (30 mm, so it doesn't hide your finger from the camera).
   - On the video you should see your hand's outline, a ring on the fingertip and a cross where
     the arm is aiming.
4. Move your hand **slowly** left and right. The arm should follow smoothly, without buzzing
   when your hand is still. Once that works, try speed **60**.
5. Point **past the far edge** of what the arm can reach. It should go as far as it can in that
   direction and stop. The status line says it's at the reach limit.
6. Point at a spot, then **curl your finger**. The arm should stay where you were pointing, not
   jump to where the curl moved your fingertip. The button turns amber (holding). Point again
   and it carries on.
7. Pull your hand **out of view**. The arm should hold still.
   - While it holds, tap **Low**, **Hover** and **High** under Follow finger. The arm should sink
     or rise in place to 70, 110 and 160 mm, and the tapped button turns white. The status line
     shows the height.
   - **Hold** High: the arm keeps rising (about 4 cm a second) until you let go or it can't go
     any higher over that spot; the status line then says `highest here`. Hold Low: it sinks
     until `lowest here` (20 mm above the table at most spots). Letting go stops it within half
     a second.
   - Height buttons do **not** switch follow off.
8. Check that follow switches **off** (button goes back to plain) each time you:
   - press **STOP**;
   - press **Esc**;
   - drag a handle on the Move tab;
   - tap a jog button;
   - turn **Live** off.

   After each one, switch follow back on for the next.

### 5c. If the aim is off

The camera can't tell how high your finger is, so it assumes it's 15 mm above the table. If you
hold it higher, the arm aims a bit **farther from the camera** than you meant. That's expected.

If the arm is **consistently** off along the line towards or away from the camera, change
**Finger height above table** in Camera → Setup → Finger follow:
- the arm lands too far from the camera: raise it;
- the arm lands too close to the camera: lower it.

Sideways error doesn't come from this, so look at the pose and calibration for that.

The other settings on that page:

| Setting | Default | What it does |
|---|---|---|
| Hover height above table | 110 mm | How high the arm hovers. Kept between 20 and 400, and the arm may reach less. The Low / Hover / High buttons change it too |
| Aim ahead of the fingertip | 30 mm | How far in front of your fingertip it aims |
| Deadband | 3 mm | Hand movement smaller than this is ignored. Raise it if the arm buzzes |
| Follow tool pitch | blank | The wrist angle follow prefers. Blank = the angle it had when follow started. It tilts away from this only as far as it must to reach where you point |

Worth noting if something goes wrong: the status line text, the button colour, and whether the
hand outline on the video was there at the time.

---

## 6. Voice (branch `feat/voice`)

The Voice tab: say **"Dummy, come here"** (finger follow on), **"Dummy, start pose"**,
**"Dummy, relax"** (fold to the rest pose, then go limp) or **"Dummy, stop"**. Commands for these
steps are for the Linux laptop (`~/dev/RobotArmControl`), where voice records through PipeWire.

### 6a. Install and offline checks (no hardware)

```
cd ~/dev/RobotArmControl
.venv/bin/pip install -r requirements.txt     # adds faster-whisper and cuBLAS 12: about 1 GB, once
.venv/bin/python test_voice.py
```

Expect `26/26 passed`. Then a dry run with no arm and no camera:

```
.venv/bin/python server.py --sim --no-camera --http 8099
```

Open <http://localhost:8099> and go to the **Voice** tab.

1. Tap **Push to talk**. The chip says **LOADING** and the line at the bottom says
   `downloading small.en (first time only)` (about 0.5 GB, so the first time needs internet),
   then **READY**, with `small.en on the GPU`. If it says CPU, it works, but slower (about 0.7 s
   per phrase instead of 0.07): check `nvidia-smi` works and that `nvidia-cublas-cu12` installed.
2. Talk normally: the level bar should jump. Hold **Hold to talk** (or **V** on the keyboard) and
   say "start pose". The Heard list shows `"Start pose."` and `START POSE → refused: Live is off`.
   That's correct: with Live off a move is refused, not saved for later.
3. Turn **Live** on (it's simulated here) and say it again: `going to the start pose`.
4. Tap ▶ on a line to hear what the mic actually heard.

### 6b. Calibrate (2 minutes, once per room / mic)

Voice tab → **Calibrate**:
1. **Mic check**: talk from where you stand at the arm. Green ("Good") is 20 dB or more above the
   room. If it says too quiet, pick another mic (**Choose microphone**) or bring it closer. The
   default is whatever input is selected in the system sound settings (on this laptop, the webcam's
   mic).
2. **Quiet room**: press Start, stay quiet for 8 s, and if you can, jog the arm meanwhile so servo
   noise is part of the measurement. Expect `0 false starts`.
3. **Your voice**: press Start and say each phrase when it shows. Two takes each, 8 in all. If a take
   fails it says why. Where Whisper hears you a little differently it learns that, and Settings
   lists what it learned (each with ✕ to forget it).

Then tap **Use wake word**.

### 6c. On the arm

Keep a hand near STOP the whole time. Start the server with the arm and camera as in section 3
(or open the desktop app), check **POSE OK**, turn **Live** on and set the speed to **20**.

1. Voice tab: **Wake word**. The chip says **LISTENING**, and the tab's label gets a green dot,
   which shows on every tab.
2. Say **"Dummy, start pose"**. Expect a short rising beep, the arm going to the start pose, and a
   green line in Heard.
3. Say **"Dummy, come here"**: follow switches on (Camera tab, the Follow finger button). Point,
   and the arm follows as in section 5. Then say **"Dummy, stop"**: follow switches off and the arm
   holds.
4. Say **"Dummy, relax"**. The arm **parks on the desk first (§8b), then goes limp**. The first time,
   keep a hand under the arm anyway.
   - Say it again, and while it's folding press **STOP** (or drag a handle). It should stop folding
     and stay **engaged**, and the log says `relax cancelled`.
5. Say just **"Dummy"**, wait a second, then **"start pose"**. After the name it beeps and the chip
   says **SAY IT** for 5 s, so the command doesn't need the name again.
6. Talk normally near it for a minute: a phone call, reading something aloud, "the dummy variable
   is wrong". Nothing should move. The Heard list shows each thing as `no "Dummy" first: ignored` or
   `not a command`.
7. **Dry run** on: commands show `dry run, not acted on` and nothing moves, except **"Dummy, stop"**,
   which always works. Turn dry run off again.
8. Close every UI page and say "Dummy, start pose": nothing moves, because commands need a page
   open somewhere (the presence check). "Dummy, stop" still works.
9. Say "Dummy, relax", and while it folds tap **Follow finger**. The fold stops and the arm stays
   engaged (the log says `relax cancelled`).

### 6d. If it mishears, or acts slowly

- Press ▶ on the line in Heard: that's exactly what Whisper got. A muffled or clipped recording
  means the mic or its placement; a clear recording that was misread means calibration (6b, step 3)
  should learn it.
- Background noise causing `HEARING` with nobody talking: rerun **Quiet room**, or raise **Speech
  threshold** in Settings.
- Too slow: lower **Pause before acting** (it waits that long after you stop talking). 0.4 s is
  about the lowest that doesn't cut people off mid-sentence.

| Setting | Default | What it does |
|---|---|---|
| Speech threshold | 0.5 | How sure the speech detector must be that someone is talking. Quiet room sets it |
| Pause before acting | 0.5 s | The quiet that ends what you said |
| Listen after the name | 5 s | After a bare "Dummy", how long it waits for the command |
| Speech model | Small | Medium and Turbo are slower and rarely better for short commands |
| Sounds | on | Beeps on the laptop: heard the name / done / refused |
| Dry run | off | Hear and show, never move (a spoken "stop" still works) |

Worth noting if something goes wrong: the Heard line (text and result), whether ▶ sounds right,
and the chip's state at the time.

---

## 7. Personality (branch `feat/personality`)

DUMMY nods when he hears just "Dummy", shakes his head (the base swings) at "are you dumb?", and
dances at "good boy". Offline first:

```
.venv/bin/python test_gestures.py      # 32/32 (with feat/voice-commands)
.venv/bin/python test_voice.py         # 62/62 (with feat/voice-commands)
```

### 7a. With the Try buttons first

Keep a hand near STOP. Live on, speed **20** (gestures use their own speed, 120 °/s, so they're
lively anyway). Press **Start pose**.

1. Voice tab → **Personality** → **Try: Nod**. The gripper dips, comes up, dips, and returns exactly
   to where it was. The line next to the buttons says `nodded`.
2. **Shake**: the whole arm swings left and right, smaller each time, and stops where it began.
3. **Dance**: sway with the head bobbing, a roll wiggle, the gripper opening and closing twice, a
   double nod, home. Watch the gripper at the end: it must be **still** (braked), not creeping.
   - If the jaws drift more than you like over a few dances, switch **Gripper clap** off.
4. Press **Dance** again and hit **STOP** halfway. It freezes where it is, the gripper stops, and
   it doesn't carry on.
5. **Rest pose**, then **Nod**: refused (`no room to nod here (the table)`), because the rest pose
   parks the tool on the desk. Nothing fits there; **Start pose** gets him up again.
6. **Relax all**, then **Nod**: refused (`the arm is relaxed`). **Start pose** brings it back.

### 7b. By voice

Wake word on, as in §6.

1. Say **"Dummy"**: a nod (and the chime), then it listens for 5 s as before.
2. **"Dummy, are you dumb?"**: "uh-uh" and a head shake.
3. **"Dummy, good boy"**: a little tune and the dance.
4. **"Dummy, are you awake?"**: a nod.
5. **"Dummy, you're not dumb"**: nothing (a negation never matches).
6. Turn **Follow finger** on, point, and say **"Dummy, good boy"**. It dances, comes back over your
   finger and keeps following.
7. **Dry run** on: the Heard list says `dry run, not acted on` (or `would nod`) and nothing moves.

---

## 8. Holding, hand-over, rest, and every command by voice (branch `feat/voice-commands`)

Three changes: a pick now **holds the object at hover** instead of dropping it somewhere, with a
hand-over and a put-down to finish; the **rest pose parks the tool on the desk**, so relaxing there
drops nothing; and about **fifty voice commands** plus four emotes.

### 8a. Offline (no hardware)

```
.venv/bin/python test_geometry.py      # 117/117
.venv/bin/python test_gestures.py      # 32/32
.venv/bin/python test_voice.py         # 62/62
.venv/bin/python test_finger.py        # 41/41
```

### 8b. The rest pose, on the bench

The old rest pose had the tool ~290 mm above the desk on this arm, so a relax there dropped the
gripper. The new one has the tool point ~3 mm above the desk, 240 mm out, pitched steeply down. The
real jaws probably sit a little higher than that (the pick's grasp offset says the model runs low),
so expect a gap of a centimetre or so. Keep a hand near STOP, speed **60**.

1. Live on, **Start pose**, then **Rest pose**. The arm rises if it was low, goes over a spot 240 mm
   out, and comes **straight down slowly** (20 °/s whatever the speed slider says) until the
   gripper is just above the desk. The log says `Rest pose: parked on the desk`.
   - Press **Rest pose** again from somewhere low and to the side: it must go **up first**, never
     sweep across the desk.
   - Press **STOP** during the descent: it stops where it is.
2. **Measure the gap** between the jaws and the desk. Then press **Relax all** with a hand ready,
   and watch what moves: how far the gripper drops, and whether the elbow sags or the tool slides.
3. If anything moves more than a centimetre or two: Live on, **Start pose**, then jog the arm (Move
   tab) to the pose it settled in, with the gripper resting on the desk. Then press Calibrate →
   Advanced → **Set rest here**, and repeat 1–2. The log line has the new joint angles.
4. **"Dummy, relax"** parks the same way, and only then goes limp. **Relax all** stays immediate
   anywhere else: Rest pose first is the gentle way.
5. Relaxed at the rest pose, press **Wake all**. The servos engage where the arm is (no jump), then
   it lifts off the desk and travels to the **start pose** at the speed slider's pace, gripper
   still.

### 8c. Pick, hold, hand-over, put down

1. Detect a pen and press **Pick** (Camera tab). It picks it up, lifts to hover over the same spot
   and **stays there**. The Target box now shows **Put down** and **Bring here**, and the line under
   it says `Holding pen`. Watch the gripper: braked, the object not slipping. If it slips, note it
   (the gear train is what holds it between moves).
2. **Bring here**: it carries the pen toward you, up, and a little to your right (Camera → Setup →
   Pick settings → Hand-over X/Y/Z/pitch), squeezing on the way, and stops. Hold the gripper's
   **Open** button to take it. If the spot is awkward, change the hand-over fields.
3. Pick again, tap another spot on the video, press **Hover**: it carries the pen there. **Put down**
   lowers it to the table, **opens for a full second**, and rises to hover, leaving the pen behind.
   Try it once at speed **20** too: it used to put the pen down and never open.
4. While holding, press **Pick**: refused (`already holding pen`).

### 8d. Voice commands

Wake word on, Live on, Start pose. The Voice tab's **Commands** page lists everything; say
**"Dummy, what can I say?"** to open it.

1. **Steps**: "Dummy, up", "Dummy, left", "Dummy, toward me", "Dummy, away". Each moves 20 mm.
   **Check the directions from where you stand**: left must go to *your* left. After one, say
   "up", "again" or "undo" **without the name** within 5 s: it takes them. "Relax" said in that
   window without the name is ignored.
2. "Dummy, up a bit" (10 mm), "Dummy, left 3 cm", "Dummy, down a lot" (50 mm). Near the top of the
   reach, "Dummy, up a lot" is refused with a head shake and doesn't move.
3. "Dummy, turn left": the base turns to **your** left. "Dummy, roll left": the top of the gripper
   tips to **your** left. "Dummy, straighten" brings the wrist back. If either goes the wrong way,
   it's a one-line sign flip in `server.py` (`v_turn` / `v_roll`); tell me.
4. "Dummy, tilt down a bit": the tool tips down, the tip stays put. At the start pose "tilt up" is
   refused (the shoulder is at its limit there).
5. "Dummy, close", then "Dummy, open": a timed pulse each, then braked. Say "Dummy, close" and press
   STOP halfway: it brakes at once.
6. "Dummy, faster" / "slow down" / "full speed" / "normal speed": the speed buttons follow.
7. "Dummy, pick up the pen". It finds it, **hovers over it**, chimes, and the chip says
   **SAY YES**. Say **"yes"** (no name needed): it picks. Try again and say "no", or say nothing for
   8 s: it stays over the pen and never descends. Then switch Voice → Settings → **Confirm picks**
   off: "Dummy, pick up the pen" picks at once.
8. "Dummy, bring it to me", "Dummy, put it back", "Dummy, bring me the pen".
9. "Dummy, find the cup": a nod and where, or a shake. "Dummy, is the pose OK?", "Dummy, what do
   you see?", "Dummy, where are you?": answers in Heard.
10. "Dummy, slower" and "Dummy, closer" do nothing and say what to say instead ("slow down",
    "toward me"). "Dummy, let go" opens the gripper.
11. "Dummy, be quiet" stops the beeps; "Dummy, sounds on" brings them back. "Dummy, stop listening"
    turns voice off.

### 8e. The new emotes

Voice → Personality → **Try**: Wave, Bow, Huh?, Sad. Each starts and ends where the arm was. By
voice: "Dummy, hello" (a wave), "Dummy, thank you" (a slow bow), "Dummy, bad boy" (a slow droop that
looks away), "Dummy, do a trick", and "Dummy, banana" (a short phrase that isn't a command): a
puzzled head tilt and a rising "hm?".

### 8f. WiFi instead of the USB cable

1. With the laptop's USB in and DUMMY closed: `./flash.sh`, then
   `python wifi_setup.py "Your network"`. Expect `Paired.`, `The arm is at 192.168.x.y.` and then
   `dummy.local answers and accepts this computer.` A 5 GHz-only network can't be joined (the
   ESP32 is 2.4 GHz).
2. `python wifi_setup.py` with no name shows the state (`paired`, and whether this computer has a
   key); `--forget` puts it back to USB-only.
3. Unplug the laptop's USB, power the ESP32 from a phone charger, servo PSU on.
   `python server.py --wifi`: expect `Arm reports pose: ...`, then Live on and jog. Motion should
   be as smooth as on USB; stutter means bursts on the radio, worth reporting.
4. Start it with no arm on USB and no `--wifi` (or open the desktop app): it should find
   `dummy.local` by itself.
5. Link loss: switch the router off, or take the laptop out of range, while Live is on. Within
   ~4 s the UI shows **link lost**, Live goes off and the log says `Arm link lost (...)`. Do it
   once while jogging and once with the arm sitting still: an idle link is checked every second,
   so it must not keep showing connected. The arm holds its last pose meanwhile (the ESP32
   is still powered), so do this with the gripper braked. Router back: it reconnects by itself,
   Live off.
6. Restart the ESP32 (unplug the charger) while the server runs: same as 5, and it comes back.
7. The login. Move `~/.config/dummy/arm_key` away and start `python server.py --wifi`: the log says
   this computer isn't paired, and the arm doesn't move. Put it back: it connects within 2 s.
8. Revoking. With the server connected over WiFi, plug in USB and run `python wifi_setup.py --pair`.
   The WiFi session ends within a second; the server reconnects
   with the new key by itself. Copy the *old* key file to another computer, or keep a copy and
   restore it: the arm refuses it (`the arm refused this computer's key`).

### 8g. His own life (branch `feat/dummy-life`)

Offline first: `test_life.py` and `test_life_server.py` both end in `N/N passed`. For the bench
you need a page open, Live on, and the arm engaged (no camera: his own moves never use it)
and on the start pose or the rest pose. Voice > Personality shows his mood, and under it why he's
still (`why still: ...`) or when his next move is due.

1. **Awake.** Set the mode to Awake. Leave the controls alone for 30 s. Expect him to get up to
   the perch if he was at rest, and to make a small idle move (a breath, a glance, a fidget)
   within about 3 minutes (set "Idle moves" to 30 s to see it sooner). Set the mode to Off mid-move:
   he stops where he is. That is how you work on him or with him: life off (nothing watches for your
   hands while it is on).
2. **Dozing.** Set the mode to Dozing and put him on the perch (Start pose), then leave
   everything alone for 2 minutes. Expect a slow yawn, then he folds down onto the desk
   slowly. Push a joint by hand: it resists (engaged, not limp). Say "Dummy, good boy": he gets up
   first, then dances. Say it again once he's up: he dances without rising. Now jog him somewhere
   (or say "Dummy, left") and leave him 3 minutes: he stays where you put him (no settle). Say
   "Dummy, yes": he nods, and 2 minutes later he yawns and settles from there.
3. **Relax.** Say "Dummy, relax". He goes limp, and over the next 5 minutes nothing moves, in every mode.
4. **Close the page.** Close every browser tab with the server running: nothing moves, even in
   Awake. Reopen it: he carries on as soon as the other gates allow it (the 30 s hush only applies if you touched the controls in the last 30 s).
5. **Touch a slider.** Jog a joint (or press STOP). For the next 30 s nothing of his own moves, and
   the page says `you touched the controls`. Turning Live on does the same.
6. **Late at night.** Set quiet hours to include now (the two hour steppers). No idle moves at
   all, and the reactions are slower and smaller than by day. He still gets up and settles. Set
   both steppers to the same hour: that means no quiet hours at all, not quiet all day.
7. **Restart the server.** Praise him a few times so the happy bar is up, restart `server.py`, open
   the page: the score is the same (it's in `life_state.json`).
8. **Speed.** Every time he gets up, settles or eases back, it's slow (20 degrees a second, not the
   speed slider). A gesture never goes faster than the 180 degrees a second at the top of the
   Gesture speed slider.
9. **Perch.** Jog him to a pose you like, press **Save perch here**. Rest, then wake him: he rises
   to that pose. With the tool lower than the way down to rest, Save perch is refused with
   a warning in the log.
10. **Told to rest.** In Awake, press **Rest pose** (or say "Dummy, rest pose"). He folds down and
    stays down, for minutes. Say anything to him ("Dummy, slower"), or switch the mode: he gets up
    again. "Dummy, undo" after he got up says `nothing to undo`.
11. **Cancelling a spoken rise.** In Dozing at rest, say "Dummy, good boy" and, while he is
    crossing over to the perch, close the page (or switch voice off, or say "Dummy, open"). He stops
    where he is and stays there; nothing carries on at slider speed. Say "Dummy, up" mid-rise
    instead: he goes up from where he really is, not from the perch.
12. **Stopped part way up.** In Dozing at rest, say "Dummy, good boy" and press STOP while he is
    still coming straight up off the desk. Then say "Dummy, hello": he goes on straight up (slowly)
    and then waves. Before, he refused with "no room (the table)" and stayed down there.
13. **No camera needed.** In Awake, turn the camera away from the arm (to the whiteboard), or stop it
    (`--no-camera`), and put a hand on the table next to him: he goes on with his idle moves, and a
    move of his own under way runs to its end. The page never says anything about the camera, the
    markers or a hand in `why still`, and the pose badge flipping between healthy and unreliable
    changes nothing for him (the calibration is for picks only).
14. **Page controls during his own move.** While he glances or fidgets, drag the roll slider (or
    press Open/Close, or a jaws or Try button): his move stops at once, the roll stays where you
    put it, and he keeps still for 30 s (`you touched the controls`).
15. **Bedtime at rest.** In Dozing, once he has settled on the desk, have Appy put him to bed (or
    say "Dummy, relax"): he goes limp where he is, without lifting off the desk first.
16. **Appy's wake and the perch.** With a perch saved, have Appy wake him from limp at rest: he
    goes to the perch (not the start pose) and stretches. Watch that move from the desk: it is a
    joint move at the slider's speed, as to the start pose before.

**Watch him and Appy interact (chatty test mode).** Turn on **Chatty test** at the top of
Voice -> Personality. The idle line turns amber and reads `CHATTY TEST: 20-40 s`. Set the mode
to Awake (Dozing settles him on the desk after 2 min alone, and at rest he makes no idle moves),
Live on. Talk to Appy and watch: his own moves come every 20 to 40 s, and Appy's commands cut
them short at once. Check the gates are the same as in step 1 onwards: touching the controls hushes
him for 30 s, life off stops him, and quiet hours still win over chatty. Turn it off when you're done (it is saved in
voice.json and stays on across restarts).

### 8h. Places, spots, and Appy (branch `feat/dummy-life-bc`)

Offline first: `test_life.py`, `test_gestures.py`, `test_life_server.py` and `test_appy_link.py` each end in
`N/N passed`. For the bench you need a page open, Live on, the arm engaged on the perch, Appy running (banter) and DUMMY's
mode Awake (DUMMY's camera is not needed). Turn on **Chatty test** only if you want idle moves meanwhile.

1. **Save the spots, from the perch.** Voice > Personality shows "Save:" then Perch / Desk / Appy / Bench / Door.
   A tap saves the arm's pose as that spot (it never moves him there). For each spot in turn: put him on the
   perch, jog only the base (and pitch) to face the direction, tap its button. The button lights and the log
   says `Spot "<name>" saved here`. It works with the camera off or turned away; with a joint relaxed the save
   is refused. Hold a lit button for a second: `Spot "<name>" cleared`, button off.
2. **The appy spot.** Say "Dummy, wave" from Appy (`appy_own`) a few times and watch him face the Appy spot
   and come back to the perch afterwards, wherever the camera points.
3. **Places.** With Appy's camera on, walk: arrive at the door the first time that day (he looks at the door,
   waves and perks, bigger when he likes you); come back later after 30 minutes or more away (he waves and
   perks toward where you are now: the desk spot at the desk, the bench spot at the workbench, the door only
   when you are at the door); sit at the desk (small wave), stand at the workbench (a perk, or a dance when he's
   lively), stand in the corner (a glance), leave (a sad droop, only when he likes you). Standing still for
   minutes must not repeat anything (Appy's heartbeat). Before each move he looks toward the spot at 60 °/s from
   the perch; with a spot unsaved he reacts from the perch. Afterwards his next idle move eases him back to the
   perch. A place event that comes with a reason to keep still (holding something, the controls just used,
   busy) is dropped at once.
4. **Stopped during a look.** During a look or a mock, set the mode to Off (or press STOP): he stops where he is,
   and Appy gets a `report` with `ok: false`, `interrupted: true`, "..., but was stopped partway". A hand in view
   changes nothing: nothing watches for hands while life is on.
5. **Tease and praise.** Only Appy moves the grudge: each `appy_tease` raises it (+0.2), each `appy_praise`
   lowers it (-0.15), and it halves every 2 hours. Your "good boy" and "bad boy" move only your score, never the
   grudge. At a low grudge (the grudge bar near empty), have Appy tease him: he shakes his head, mocks, or turns
   his back at the Appy spot. Praise from Appy: a small pleased bounce. To raise the grudge, have Appy tease him
   several times (a minute apart, or the extra ones only raise the grudge), or from this computer:
   `curl -s localhost:8080/appy/say -H 'Content-Type: application/json' -d '{"text":"what a golden retriever","intent":"appy_tease"}'`.
   The higher the grudge, the more often he turns his back (turn_back, with no look first) or mocks rather than
   shakes. One reaction per minute at most: a second tease within 60 s changes his mood but nothing else.
6. **An Appy order at low and high grudge.** Low: `appy_own` "wave": a head tilt at Appy, then the wave. Middle
   grudge: the wave, slower, then a shake at Appy. High grudge: a refusal (shake or mock); Appy's `done` is
   `ok: false`, "refused: ...", and the report has `refused: true`. A relayed Tudor request ("Dummy, wave")
   is always plain.
7. **Calm.** Set Appy to focus, or set quiet hours to include now: no comebacks, no attitude; an `appy_own` order
   plays plainly. Place reactions (the first arrival of the day, a return after 30 minutes or more away, desk,
   corner, out) are 60 % size in both. At the workbench the two
   differ: in quiet hours he still perks or dances, at 60 %; in Appy's focus he only looks toward the bench
   and makes no gesture (that is not a bug). Either way, at his next idle move's time (about `idle_every`) he
   eases back from the spot to the perch. Appy's plain talk about him (`appy_about`) gives a head tilt
   at most once a minute, outside calm only.
8. **The brake and dry run.** Tease twice within a minute: one comeback. Turn voice **Dry run** on: Appy's words
   change the mood bars but nothing moves, and Appy's orders answer `ok: false`. Walk from the desk to the bench:
   no place reaction either (the page still shows where you are). With life off, `appy_own` orders
   are refused (with the camera off they go as usual); "Dummy, wave" from Tudor still waves.
9. **One good boy.** Say "good boy" in banter so both ears hear it (DUMMY's own and Appy's relay, which can come
   many seconds later): one dance, and the happy bar rises once. Say it twice, a few seconds apart: it rises twice.
10. **The report line Appy says.** Appy says a short line from each `report` (`did`, `why`): "He turned his back
    on you because you teased him." A cut-short move reads "..., but was stopped partway".
11. **A pose a person placed stays set.** Jog him somewhere off the perch with the page (or say "Dummy, left"),
    then: walk to another place, have Appy tease, praise or talk about him, and send an `appy_own` "Dummy, wave".
    He doesn't move for any of them: the mood bars still change, the order answers `ok: false` "he's been put
    somewhere by hand". Say "Dummy, nod" (yours) and he nods; afterwards he reacts again.
12. **Holding something.** After a pick (he holds the object), an `appy_own` "Dummy, dance" answers `ok: false`
    "holding something" and the gripper never opens; a tease changes only the mood. While a spoken pick waits
    for your yes, an `appy_own` order answers `ok: false` "waiting for yes" and the question stays open.
    With **Follow finger** on, an `appy_own` "Dummy, wave" answers `ok: false` "follow is on", even while your
    finger is out of view.
13. **Told to rest.** In Awake, say "Dummy, rest pose". Down at rest: walk from the desk to the bench, have Appy
    tease him, and send an `appy_own` "Dummy, wave". He stays down for all of them (the order answers `ok: false`
    "resting: you told him to rest"; the grudge bar still moves). Say "Dummy, slower": he gets up again.
14. **The Personality page.** Tudor's place shows as "Tudor: at the bench" (or "Tudor: unknown" with no Appy or
    no presence for 2 minutes). The spot row reads "Save:" before its buttons. The buttons do not overlap the
    Chatty test switch, the mood bars, the level meter or the note.
15. **What Appy reads.** `curl -s localhost:8080/appy/state` has `"talk_intents": ["appy_tease", "appy_praise",
    "appy_about"]`: the intents he takes as talk, never as orders.

### 8i. Smooth turning (branch `fix/smooth-motion`)

Offline: `.venv/bin/python test_motion.py`. On the arm, keep a hand near the servo supply's switch:

1. Before flashing, with the new server: turn the base about 40° and back at speed 60, then a few
   3° moves. Then close DUMMY, run `bash flash.sh` and repeat. The end of each move should be clean,
   with no row of small jerks, and the start gentle.
2. Repeat at speeds 20 and 180. At 180 the arm now starts and stops over about 0.75 s.
3. Press STOP in the middle of a fast turn: it must stop as abruptly as before.
4. Follow your finger, drag the base in the top view, do one pick, and say "no" (the head shake).
   Gestures swing somewhat wider than before, because the firmware lags less.
5. Check one or two click-to-point spots. Joints used to stop up to 0.3° short; now they arrive.

If gestures shake the table, raise `SMOOTH_S` in `src/motion.h` (0.12 is softer) and flash again.
If starts and stops still rock the arm, lower `RAMP_DPS2` in `server.py` (no flashing needed).
If it trembles while holding still, this isn't the cause: look at the servo supply, the wiring and
the base servo's gears.

---

## Gotchas

### 1. The pose can now be refused outright instead of being silently wrong

This is the change most likely to surprise you. Previously any `solvePnP` result was
averaged in and used. Now a solve is rejected if it puts the camera below the table or if
raw reprojection exceeds **4 px**, and the log says why.

**So if your marker coordinates or intrinsics are bad, you may now get *no* pose where
before you got a confidently wrong one.** That is the intended behaviour, but it will feel
like a step backwards.

To diagnose rather than be blocked, temporarily raise the threshold in `vision.py`:

```python
MAX_SOLVE_REPROJ_PX = 4.0    # raise to 20.0 to see what the solve is actually producing
```

With it raised, read the `solve` figure. That number tells you how badly the marker model
and the intrinsics disagree with reality. Put it back afterwards.

### 2. Picking is refused when pose health is bad

`MAX_POSE_REPROJ_PX = 3.0` in `vision.py`. Clicking and **Go to hover** only warn, because
probing a suspect pose is how you debug it - but the descending, gripper-closing pick
sequence refuses. If you deliberately want to pick through a bad pose, raise that constant;
do not silence the warning.

### 3. MJPG is now forced, and that can change your resolution

Both `vision.py` and `calibrate_camera.py` now set `CAP_PROP_FOURCC` to MJPG before
requesting a size. This fixes cameras that quietly negotiate a different mode than the one
calibrated - but if your camera does not do MJPG at 1920x1080, **you may get a different
resolution than you had before, which invalidates your current intrinsics.**

Check the log line `Camera running at WxH` on startup. If it is not what you used to get,
re-run `calibrate_camera.py` at the new resolution.

### 4. The tip overlay is better but not perfect

The cross is the **tool point**, and `tool.along` is now fitted, so it should sit near the grasp
point rather than at the base of the gripper. Expect roughly 11 mm of error at table height and
more above it, since every calibration touch was taken on the table.

`tool.perp` and `tool.lateral` are still zero. If the cross is consistently off to one side, and
that side changes when you roll the wrist, those are the cause - and the planar fit cannot see
them.


### 5. The trims are now fair game, within reason

`z_grasp_offset` went from -34 to -7.6 once the tool length was modelled, which is it returning
to its intended job of trimming a few millimetres. Adjusting it by a millimetre or two is now the
right move rather than a workaround.

`x_trim` and `y_trim` are still zero and should stay that way. If picks are systematically off in
X or Y, that is a model error with a cause worth finding, not a few mm of residual.


### 6. `camera_calib.json` exists now, and records a RECONSTRUCTED resolution

It holds the provenance of the existing intrinsics, not the intrinsics themselves - those are
still `camera_matrix.npy` and `dist_coeffs.npy`. The 1920x1080 in it was inferred rather than
recorded: the principal point only sits near centre for that mode, and detections logged in
`debug-8a3ee4.log` reach x=1631, which rules out anything smaller.

`rms` is null because the old calibration script discarded it. That is not worth worrying about -
watch the `intrinsics_check` figure instead, which measures the same thing better. Under 2 mm
means the intrinsics are fine for this workspace.


### 7. `fk()` now returns six points, not five

The chain is `[base, shoulder, elbow, wrist, L3 tip, tool point]` and **the tool point is
last**. Anything of yours that reads `pts_tgt[4]` is now reading the L3 tip rather than the
tool point. `index.html` was updated to use the last element; with zero tool offsets the two
coincide, so nothing changes until you set offsets. Once you do, the top-view drag handle
moves the *tool point*.

### 8. Marker recordings changed shape

`touched` entries are now `[x, y, z, tool_pitch, roll_servo]`. Your existing 3-element
entries still load fine, but the pitch/roll consistency warning can only see newly recorded
ones. Also note **Apply writes `vision.json` immediately** - it is not a preview.

### 9. Port already in use

If `--http 8080` fails to bind, an old `server.py` is still running. On Windows:

```
Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -like '*server.py*' }
```

---

## If something looks wrong

Worth capturing before changing anything:

1. The status line verbatim - both reprojection figures, the camera position, and the
   `off-by-mm` per-marker offsets.
2. Whether the overlay grid lies on the real table and is not mirrored.
3. Click accuracy at each marker: clicked coordinates against the stored ones.
4. Any `rejected`, `UNHEALTHY` or clamp lines from the log.
5. For a pick that misses: where the cross sat, where the gripper actually went, and whether the
   miss was in reach, height or sideways. Those three point at different joints.
