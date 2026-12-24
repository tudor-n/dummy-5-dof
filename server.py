#!/usr/bin/env python3
"""Arm brain: inverse kinematics + web UI + serial link to the ESP32 + camera vision.
   pip install aiohttp pyserial opencv-contrib-python numpy ultralytics
   python server.py --port COM5            real arm + camera 0 (Linux: the first non-built-in USB camera)
   python server.py --sim                  no arm (camera still works, handy for checking vision)
   python server.py --wifi                 the arm on WiFi as dummy.local (set up once with wifi_setup.py);
                                           with neither --port nor --wifi, USB is tried first, then WiFi
   python server.py --port COM5 --camera 1 / --no-camera
   Voice tab (hearing.py): pip install faster-whisper nvidia-cublas-cu12
"""
import argparse, asyncio, collections, copy, json, math, os, random, re, socket, sys, threading, time, typing
from pathlib import Path
from aiohttp import web, WSMsgType
import gestures
import appy_link
try: import life                                    # his mood and his own moves; without it he behaves as before
except Exception as e: life = None; print("Life disabled:", e)
from armlink import WIFI_HOST, WIFI_PORT, open_link, wifi_url   # the arm on WiFi, logged in
try:
    import serial, serial.tools.list_ports
except ImportError:
    serial = None

HERE = Path(__file__).parent
STARTED = time.monotonic()   # when this process started: /appy/state uptime_s
CFG_PATH = HERE / "config.json"
START_POSE = [90.0, 16.0, 10.0, 72.0, 90.0, 100.0]  # must match firmware power-on pose
# ...but its gripper value is no pose: on the 360 gripper 100 means "open slowly", which drives the jaws
# into their stop and stalls there. The start pose and Live on put the gripper on its 90 brake instead.
DEFAULT_CFG = {
    # millimetres - MEASURE THESE (or edit in the Calibrate tab)
    "links": {"L0": 80.0,    # table -> shoulder axis height
              "L1": 105.0,   # shoulder axis -> elbow axis
              "L2": 100.0,   # elbow axis -> wrist-pitch axis
              "L3": 150.0},  # wrist-pitch axis -> gripper tip
    # joint_angle = sign * (servo - zero) * gain
    # gain is degrees of ACTUAL rotation per degree commanded. It is 1.0 only if the servo
    # really sweeps its full nominal range over the pulse window the firmware uses, which a
    # hobby servo generally does not: src/main.c drives counts 150-500 at 50 Hz, i.e.
    # 732-2441 us, while an MG996R is nominally 500-2500 us for 180 deg. Any shortfall makes
    # every commanded angle larger than the angle achieved, and forward kinematics - which
    # only ever sees the command - then reports a pose the arm is not in.
    # rest pose, in JOINT angles (deg): parked on the desk, so going limp there drops nothing. Upper
    # arm leaning forward, forearm about level, the tool steeply down onto the desk 240 mm out (found
    # for the measured arm in config.json; tune it on the bench with Calibrate > Set rest here)
    "rest": {"base": 0, "shoulder": 55.3, "elbow": 6.4, "wrist": 108.3},
    "joints": [
        {"name": "base", "gain": 1.0,        "zero": 90, "sign": 1, "min": 5,  "max": 175},
        {"name": "shoulder", "gain": 1.0,    "zero": 90, "sign": 1, "min": 15, "max": 165},
        {"name": "elbow", "gain": 1.0,       "zero": 90, "sign": 1, "min": 10, "max": 170},
        {"name": "wrist pitch", "gain": 1.0, "zero": 90, "sign": 1, "min": 10, "max": 170},
        {"name": "wrist roll", "gain": 1.0,  "zero": 90, "sign": 1, "min": 0,  "max": 180},
        {"name": "gripper", "gain": 1.0,     "zero": 90, "sign": 1, "min": 20, "max": 100},
    ],
    # Tool centre point, measured from the END of L3 (mm). The grasp point of a real
    # gripper is not on the wrist-roll axis, so leaving these at zero makes the arm
    # report a tip it does not have - and because wrist roll spins the tool about its
    # own axis, the error changes with roll. Measure them once (see docs/HARDWARE.md).
    "tool": {"along": 0.0,      # further along the tool axis, beyond L3
             "perp": 0.0,       # perpendicular to the tool axis, in the arm's plane at roll zero
             "lateral": 0.0},   # out of the arm's plane at roll zero
}
DEFAULT_TOOL = DEFAULT_CFG["tool"]

# Hard stop on commanded tip height. z = 0 is the base plane, and the table surface sits a
# few mm ABOVE it (table_z is about 5.15 here), so grasping an object lying on the table
# needs a tip target slightly below zero. A clamp at 0 therefore makes grasping impossible
# while looking like it is working - it silently defeats both z_grasp_offset and z_floor.
# This is a backstop against absurd commands only; the real limits are z_floor for picks
# and the joint limits for everything.
Z_MIN_MM = -40.0

def load_cfg():
    cfg = copy.deepcopy(DEFAULT_CFG)
    if CFG_PATH.exists():
        try: cfg.update(json.loads(CFG_PATH.read_text()))
        except Exception as e: print("config.json unreadable, using defaults:", e)
    # update() is shallow, so a config.json carrying only some tool keys would drop the rest
    cfg["tool"] = {**DEFAULT_TOOL, **(cfg.get("tool") or {})}
    return cfg

def save_cfg(): CFG_PATH.write_text(json.dumps(S.cfg, indent=2))

# ---------------- kinematics ----------------

def joint_angles(servo, cfg):
    """Actual joint angles in degrees, from the servo values that were commanded.

    The gain is what separates the two: a servo that only turns 0.75 deg per commanded deg
    leaves the arm less folded than the command implies, and FK computes the wrong pose from
    a perfectly good command. Default 1.0 reproduces the original behaviour exactly.
    """
    J = cfg["joints"]
    return [J[i]["sign"] * (servo[i] - J[i]["zero"]) * J[i].get("gain", 1.0) for i in range(4)]

def roll_angle(servo, cfg):
    """Wrist-roll joint angle in degrees. Joint 4, which joint_angles deliberately omits.

    ik() returns only the four arm joints, so tolerate a short list by reporting zero
    roll rather than raising - a chain without a roll value simply has no tool rotation.
    """
    if len(servo) <= 4:
        return 0.0
    J = cfg["joints"][4]
    return J["sign"] * (servo[4] - J["zero"]) * J.get("gain", 1.0)

def has_tool(cfg):
    T = cfg.get("tool") or DEFAULT_TOOL
    return any(T.get(k, 0.0) for k in ("along", "perp", "lateral"))

def tool_offset(yaw, p, roll, cfg):
    """Displacement from the end of L3 to the tool centre point, in base-frame mm.

    Tool triad: a runs along the tool axis (the wrist-pitch direction), n is perpendicular
    to it inside the arm's radial plane, b is out of that plane. Wrist roll spins the tool
    about a, so the perp/lateral pair rotates within the (n, b) basis - which is why a
    grasp point that is off the roll axis moves when the wrist rolls. All angles in radians.
    """
    T = cfg.get("tool") or DEFAULT_TOOL
    along, perp, lat = T.get("along", 0.0), T.get("perp", 0.0), T.get("lateral", 0.0)
    if not (along or perp or lat):
        return (0.0, 0.0, 0.0)
    cy, sy = math.cos(yaw), math.sin(yaw)
    cp, sp = math.cos(p), math.sin(p)
    cr, sr = math.cos(roll), math.sin(roll)
    a = (cp * cy, cp * sy, sp)          # along the tool axis
    n = (-sp * cy, -sp * sy, cp)        # perpendicular to it, in the arm's plane
    b = (-sy, cy, 0.0)                  # out of the arm's plane
    kn = perp * cr - lat * sr
    kb = perp * sr + lat * cr
    return tuple(along * a[i] + kn * n[i] + kb * b[i] for i in range(3))

def _chain(servo, cfg):
    """Planar link chain, tool pitch and the 3D tool point. Shared by fk and fk_planar."""
    L = cfg["links"]
    yaw, al, be, ga = [math.radians(a) for a in joint_angles(servo, cfg)]
    roll = math.radians(roll_angle(servo, cfg))
    a1 = math.pi / 2 - al; a2 = a1 - be; p = a2 - ga
    sh = (0.0, L["L0"])
    el = (sh[0] + L["L1"] * math.cos(a1), sh[1] + L["L1"] * math.sin(a1))
    wr = (el[0] + L["L2"] * math.cos(a2), el[1] + L["L2"] * math.sin(a2))
    tip = (wr[0] + L["L3"] * math.cos(p), wr[1] + L["L3"] * math.sin(p))
    ox, oy, oz = tool_offset(yaw, p, roll, cfg)
    tcp = (tip[0] * math.cos(yaw) + ox, tip[0] * math.sin(yaw) + oy, tip[1] + oz)
    return yaw, p, [(0.0, 0.0), sh, el, wr, tip], tcp

def fk(servo, cfg):
    """Returns ([base, shoulder, elbow, wrist, L3 tip, TOOL POINT], tool pitch).
    The last point is the TCP, which is what every caller should aim at; with no tool
    offset configured it coincides with the L3 tip and this matches the old behaviour."""
    yaw, p, planar, tcp = _chain(servo, cfg)
    pts = [[r * math.cos(yaw), r * math.sin(yaw), z] for r, z in planar]
    pts.append([tcp[0], tcp[1], tcp[2]])
    return pts, (math.degrees(p) + 180) % 360 - 180

def fk_planar(servo, cfg):
    """Side-view chain in (radius, height). Last point is the TCP's radius and height.

    The radial coordinate is SIGNED, like the rest of the chain: a folded-back pose puts the
    tip behind the base and its radius goes negative. hypot() would report that as positive
    and put a kink in the side view, so the TCP is projected onto the arm's radial direction
    instead.
    """
    yaw, p, planar, tcp = _chain(servo, cfg)
    out = [list(q) for q in planar]
    out.append([tcp[0] * math.cos(yaw) + tcp[1] * math.sin(yaw), tcp[2]])
    return out

def ik(x, y, z, pitch, cfg, roll_servo=None):
    """Solve the arm so the TOOL CENTRE POINT lands on (x, y, z) at the given tool pitch.

    The tool offset depends on base yaw, and yaw depends on the solution, so the offset is
    resolved by fixed-point iteration - a few passes suffice because the offset is small
    next to the reach. roll_servo is the wrist-roll servo value the arm will be at (the
    offset rotates with it); None means roll zero. With no tool offset configured the
    iteration is skipped and this is exactly the original closed-form solve.
    """
    L = cfg["links"]; L0, L1, L2, L3 = L["L0"], L["L1"], L["L2"], L["L3"]
    p = math.radians(pitch)
    J4 = cfg["joints"][4]
    roll = math.radians(J4["sign"] * ((J4["zero"] if roll_servo is None else roll_servo) - J4["zero"])
                        * J4.get("gain", 1.0))   # the same angle roll_angle() gives fk()
    tx, ty, tz = x, y, z
    for _ in range(4 if has_tool(cfg) else 0):
        yaw_i = math.atan2(ty, tx) if math.hypot(tx, ty) > 1e-6 else 0.0
        ox, oy, oz = tool_offset(yaw_i, p, roll, cfg)
        tx, ty, tz = x - ox, y - oy, z - oz
    r = math.hypot(tx, ty)
    yaw = math.atan2(ty, tx) if r > 1e-6 else 0.0
    wr = r - L3 * math.cos(p); wz = tz - L0 - L3 * math.sin(p)
    d = math.hypot(wr, wz); reach = False
    hi = (L1 + L2) * 0.9995; lo = abs(L1 - L2) + 1e-3
    if d > hi: wr, wz, reach = wr * hi / d, wz * hi / d, True
    elif d < lo:
        reach = True
        if d < 1e-6: wr, wz = lo, 0.0
        else: wr, wz = wr * lo / d, wz * lo / d
    c = (wr * wr + wz * wz - L1 * L1 - L2 * L2) / (2 * L1 * L2)
    be = math.acos(max(-1.0, min(1.0, c)))
    a1 = math.atan2(wz, wr) + math.atan2(L2 * math.sin(be), L1 + L2 * math.cos(be))
    a2 = a1 - be
    ga = a2 - p
    ang = [math.degrees(yaw), 90 - math.degrees(a1), math.degrees(be), (math.degrees(ga) + 180) % 360 - 180]
    servo, limited = [], False
    for i in range(4):
        J = cfg["joints"][i]
        g = J.get("gain", 1.0) or 1.0        # a zero gain would be unusable, treat it as 1
        s = J["zero"] + J["sign"] * ang[i] / g
        # Sort limits before clamping to handle inverted bounds (min > max)
        _lo, _hi = min(J["min"], J["max"]), max(J["min"], J["max"])
        c2 = max(_lo, min(_hi, s))
        limited |= abs(c2 - s) > 1e-6
        servo.append(c2)
    return servo, reach, limited

def joint_ranges(cfg):
    J = cfg["joints"]; R = []
    for i in range(4):
        g = J[i].get("gain", 1.0)
        a = (J[i]["min"] - J[i]["zero"]) * J[i]["sign"] * g
        b = (J[i]["max"] - J[i]["zero"]) * J[i]["sign"] * g
        R.append((min(a, b), max(a, b)))
    return R

def ik_auto(x, y, z, p0, cfg, roll_servo=None):
    """Tries the exact target first. If that is impossible it SHRINKS the target toward the base (up to ~66%)
    and/or changes the tool pitch. The second return value is True when the target was changed."""
    L0 = cfg["links"]["L0"]
    for i in range(0, 24):
        k = 1.0 - 0.03 * i
        xx, yy, zz = x * k, y * k, L0 + (z - L0) * k
        step = 1 if i == 0 else 4
        for dp in range(0, 226, step):
            for sg in ((1, -1) if dp else (1,)):
                p = p0 + sg * dp
                if p > 180 or p < -180: continue
                servo, reach, lim = ik(xx, yy, zz, p, cfg, roll_servo)
                if not reach and not lim: return servo, i > 0, False
    servo, reach, lim = ik(x, y, z, p0, cfg, roll_servo)
    return servo, True, lim

FOLLOW_PITCHES = (-120.0, 30.0)   # tool pitch window reachable_target may use: down to tilted-up, never flipped

def reachable_target(x, y, z, pitch, cfg, roll_servo=None, exact_only=False):
    """The point nearest (x, y, z) that the tool can hit EXACTLY, and the pitch to hit it at.
    Returns (x, y, z, pitch, clamped) or None. exact_only skips the search for a nearer point
    and returns None instead, a few ms rather than tens.

    Built for finger follow. Hitting the point matters more than holding the wrist angle: on
    this arm the wrist's travel is narrow enough that one fixed pitch reaches only a band of
    the table (at 115 mm up, about 10 degrees of pitch reach any given spot), so a fixed pitch
    would park the tool tens of mm from where the finger points while calling it the reach
    limit. So the pitch is searched first, nearest to the preferred one so the wrist moves no
    more than it must, and the point itself only moves when no pitch at all can reach it.

    ik_auto is still the wrong tool: it shrinks the target toward the base and lets the height
    wander, where follow needs the height fixed and "as far as you can along that direction".

    A point no pitch reaches goes to the nearest radius on the same azimuth (where the base
    allows it) that some pitch reaches. Radii are scanned in 5 mm rings out from the target
    before the boundary is bisected, because joint limits can cut the feasible radii into
    more than one interval and a plain bisection would assume there is only one.
    """
    lo, hi = joint_ranges(cfg)[0]
    behind = x < 0.0
    x = max(0.0, x)                          # never behind the base, as move_tip
    r0 = math.hypot(x, y)
    az = math.atan2(y, x) if r0 > 1e-6 else 0.0
    azc = math.radians(clamp(math.degrees(az), max(lo, -90.0), min(hi, 90.0)))
    roll = cfg["joints"][4]["zero"] if roll_servo is None else roll_servo   # ik's None is roll zero
    c, s = math.cos(azc), math.sin(azc)
    p0 = clamp(pitch, *FOLLOW_PITCHES)
    def exact(r, p):
        px, py = r * c, r * s
        servo, reach, lim = ik(px, py, z, p, cfg, roll_servo)
        if reach or lim: return False
        return math.dist(fk(list(servo) + [roll, 90.0], cfg)[0][-1], (px, py, z)) <= 2.0
    def pitches(step):                       # the window, nearest the preferred pitch first
        n = int((FOLLOW_PITCHES[1] - FOLLOW_PITCHES[0]) / step) + 1
        ps = [FOLLOW_PITCHES[0] + step * k for k in range(n)]
        return sorted(ps, key=lambda q: (abs(q - p0), q))
    def best_pitch(r, step=1.0):
        if exact(r, p0): return p0
        return next((q for q in pitches(step) if exact(r, q)), None)
    moved = behind or abs(azc - az) > 1e-9
    p = best_pitch(r0)
    if p is not None: return (r0 * c, r0 * s, z, p, True) if moved else (x, y, z, p, False)
    if exact_only: return None
    L = cfg["links"]; T = cfg.get("tool") or DEFAULT_TOOL
    rmax = L["L1"] + L["L2"] + L["L3"] + abs(T.get("along", 0.0)) + abs(T.get("perp", 0.0)) + 5.0
    coarse = pitches(3.0)                    # a coarse ring scan; the winner is refined below
    hit = None; rs = min(r0, rmax)           # rings from the target, or from the reach limit beyond it
    for k in range(1, int(rmax / 5.0) + 2):
        for q in (rs - 5.0 * k, rs + 5.0 * k):       # nearer the base first on a tie
            if not (1.0 <= q <= rmax): continue
            pq = next((pp for pp in coarse if exact(q, pp)), None)
            if pq is not None: hit = (q, pq); break
        if hit: break
    if hit is None: return None
    good, pg = hit; bad = r0                  # bisect toward the target, at the pitch that worked
    while abs(bad - good) > 0.3:
        mid = 0.5 * (good + bad)
        if exact(mid, pg): good = mid
        else: bad = mid
    pg = best_pitch(good) or pg               # and then the pitch nearest the preferred one there
    return good * c, good * s, z, pg, True

# ---------------- state ----------------
class S:
    cfg = load_cfg(); ser = None
    cur = list(START_POSE); tgt = list(START_POSE)
    live = False; speed = 60.0
    tool = {}; reach = False; limited = False
    clients = set(); port = None; link_err = None   # link_err: why the last reconnect failed
    debug_timing = False  # debug "No limits" (the Personality page; memory only, so off at every restart): no hush,
                          # no gaps between Appy reactions, quick idle moves, no quiet hours (life.Ctx.no_gaps)
    appy_rally = None     # his latest report answering Appy's talk: {seq, round, ended, t} (rally_round)
    live_off_why = None   # why Live last went off, for Appy's "live" event ("link_lost"), until appy_live_tick reads it
    hung_up = None        # (ser, why) from the reader thread: that link was found dead (check_link)
    last_write = 0.0      # when the link was last written to (link_heartbeat)
    arm_caps = set()      # what the firmware answered to CAPS at connect: {"tone"} = it has a speaker
    arm_boot = None       # (reason, seconds up, held) from BOOT at connect, firmware with "boot" in CAPS
    lost_at = 0.0         # when the link was last given up (link_lost)
    up_at = None          # time.monotonic() when the link last came up (main, reconnect_loop); None until then
    engaged = False; unlock = False; creep = None
    pick_task = None
    # finger follow: target is the (x, y, z) last written, pitch the preferred one for the session
    follow = False; follow_status = ''; follow_state = 'idle'; follow_target = None
    follow_clamped = False; follow_pitch = None; follow_last_write = 0.0; follow_pending = False
    follow_fail = None   # rounded target last proven unreachable, not retried until it moves
    follow_kind = ''   # the server's own condition inside a state: '', 'paused', 'reach', 'clamped'
    follow_nudge = None   # (dir, deadline) while Low / High is held; the client resends every 100 ms
    follow_hlimit = ''    # 'highest' / 'lowest' while a held Low / High has hit the end of the reach
    voice_task = None     # a spoken relax folding the arm to rest, or a gesture (gestures.py)
    limp = 0x3F           # channels with PWM cut, as the firmware has them: it boots limp, R sets it, a move wakes one
    gesture = None        # the running gesture's token: the control loop steps linearly at gesture_speed meanwhile
    path = False          # run_path() between waypoints: the joints step linearly too, not braking into each one
    gesture_home = None   # the pose it started from and returns to
    gesture_speed = 120.0
    life_move = False     # the running gesture was his own idea (life.py), not a command
    life_task = None      # the voice task that is his own move (life_owns()), so life going off stops only that
    life_why = ""         # why life isn't moving on his own now ('' = it may), for the page
    life_placed = False   # a person put the arm where it is (manual or spoken move): Dozing won't settle from there
    rise_task = None      # a spoken reaction getting up off the desk first (life_rise_and): voice_cancel() holds it
    life_fed = {}         # ("ear" or "relay", cmd) -> when that ear's hearings of cmd fed the mood, not yet paired (life_feeds)
    manual_at = 0.0       # the last page message that took the arm over (follow_breaks): life hushes after it
    gesture_last = ""     # what the last gesture did, for the Personality page
    voice_ptt = 0.0       # push-to-talk deadline while the Voice tab's button is held; the client resends every 100 ms
    slow = 0.0            # deg/s cap while park() comes down onto the desk (0 = the speed slider alone)
    voice_undo = collections.deque(maxlen=10)   # the poses before the last spoken steps, for "undo"
    voice_again = None    # (command, amount) of the last spoken step, for "again"
    voice_again_at = 0.0  # when it was done (time.monotonic)
    voice_undo_at = float("-inf")   # when a move only "undo" goes on from (point down, straighten) was done
    voice_ask = None      # {what, until, fut}: a spoken pick waiting for "yes"
    held = None           # {x, y, name}: what a pick is holding, and the spot it came from

V = None   # Vision instance (or None when the camera is off)
APPY = appy_link.Link()   # Appy, the desk assistant, driving the arm over /appy (see docs/APPY.md)
FC = HT = None   # finger.FollowController / HandTracker: made on the first follow-on, kept after

# Automatically sort hi/lo bounds to tolerate inverted calibration
def clamp(v, lo, hi):
    _lo, _hi = min(lo, hi), max(lo, hi)
    return max(_lo, min(_hi, v))

# ---------------- log (shown in the UI, also printed) ----------------
LOGQ = collections.deque(maxlen=300)   # replayed to a freshly opened browser
NEWLOGS = []                           # drained by control_loop and broadcast

def log(msg, lvl="info"):
    e = {"type": "log", "t": time.strftime("%H:%M:%S"), "lvl": lvl, "msg": msg}
    try: print(f"[{lvl}] {msg}")
    except UnicodeEncodeError: print(f"[{lvl}] {msg}".encode("ascii", "backslashreplace").decode())   # a console that can't show it
    LOGQ.append(e); NEWLOGS.append(e)
    APPY.job_log(lvl, msg)      # how an Appy job went (see appy_link.py)

def tool_from_tgt():
    pts, pitch = fk(S.tgt, S.cfg)
    x, y, z = pts[-1]
    return {"type": "tool", "x": x, "y": y, "z": z, "pitch": pitch, "roll": S.tgt[4], "grip": S.tgt[5]}

def tool_state():
    d = tool_from_tgt(); d.pop("type"); return d

def solve():
    t = S.tool
    servo, S.reach, S.limited = ik(t["x"], t["y"], t["z"], t["pitch"], S.cfg, S.tgt[4])
    S.tgt[:4] = servo

def move_tip(x, y, z, lock=False, pitch=None, who="tip", strict=False, verbose=True):
    """Solve a tip target and write it to S.tgt. Returns True when the arm will really be where you asked.
    strict=True: refuse (and do not move) when IK had to change the target or hit a joint limit."""
    zr = z
    x, z = max(0.0, x), max(Z_MIN_MM, z)
    p0 = fk(S.tgt, S.cfg)[1] if pitch is None else pitch
    roll = S.tgt[4]          # the tool offset rotates with wrist roll, so IK needs it
    servo, reach, lim = ik(x, y, z, p0, S.cfg, roll) if lock else ik_auto(x, y, z, p0, S.cfg, roll)
    old = S.tgt[:4]; S.tgt[:4] = servo
    got, gp = fk(S.tgt, S.cfg); gx, gy, gz = got[-1]
    err = max(abs(gx - x), abs(gy - y), abs(gz - z))
    bad = reach or lim or err > 2.0
    if strict and bad:
        S.tgt[:4] = old
    else:
        S.reach, S.limited = reach, lim
    if verbose:
        m = f"{who}: want ({x:.1f}, {y:.1f}, {z:.1f}) -> IK gives ({gx:.1f}, {gy:.1f}, {gz:.1f}), tool pitch {gp:.0f}"
        if zr < Z_MIN_MM: m += f" | z {zr:.1f} was below the {Z_MIN_MM:.0f} mm hard stop and was raised"
        if reach: m += " | TARGET CHANGED to reach it (moved toward the base / pitch changed)"
        if lim: m += " | JOINT LIMIT hit"
        if err > 2.0 and not reach and not lim: m += f" | miss {err:.1f} mm"
        log(m, "warn" if bad else "info")
    return not bad

async def wait_arrived(timeout=8.0, tol=0.8):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if max(abs(S.tgt[i] - S.cur[i]) for i in range(5)) < tol:
            await asyncio.sleep(0.3); return True
        await asyncio.sleep(0.05)
    log(f"arm did not settle within {timeout:.0f}s (is Live on? speed too low?)", "warn")
    return False

def tip_azimuth(servo=None):
    x, y, _ = fk(S.tgt if servo is None else servo, S.cfg)[0][-1]
    return math.degrees(math.atan2(y, x))

def jaw_rel(servo, roll, gain):
    """Roll servo -> jaw-closing direction relative to the arm's line, in table degrees (CCW from above)."""
    return roll["sign"] * (servo - roll["zero"]) * gain

def world_to_servo_roll(closing_deg, az_deg):
    """Jaw-closing direction in table coordinates -> roll servo value, using the calibrated zero and sign.

    The roll servo turns `gain` degrees per degree commanded (config.json, joint 4), so its
    limits usually span less than the 180 degrees of jaw orientation. A direction outside
    them gets the limit that comes closest, and a warning saying how far off that is.
    """
    R = V.roll; J = S.cfg["joints"][4]; g = J.get("gain", 1.0) or 1.0
    lo, hi = min(J["min"], J["max"]), max(J["min"], J["max"])
    rel = ((closing_deg - az_deg + 90.0) % 180.0) - 90.0
    cands = [R["zero"] + R["sign"] * (rel + k) / g for k in (0, 180, -180)]
    ok = [c for c in cands if lo <= c <= hi]
    if ok: return min(ok, key=lambda c: abs(c - R["zero"]))
    def miss(c): return abs(((jaw_rel(c, R, g) - rel + 90.0) % 180.0) - 90.0)
    best = min((lo, hi), key=miss)
    if miss(best) > 2.0: log(f"roll: jaws cannot turn to {closing_deg:.0f} deg here; the roll limit {best:.0f} is the closest, "
                             f"{miss(best):.0f} deg off", "warn")
    return best

def do_stop():
    if S.pick_task and not S.pick_task.done(): S.pick_task.cancel()
    voice_cancel()
    life_hush()         # STOP means be still: no moves of his own for a while, and no easing back
    if HEAR is not None: HEAR.cancel_pending()    # a command still being transcribed must not act after STOP
    S.creep = None; S.tgt = list(S.cur); S.tgt[5] = 90.0; S.cur[5] = 90.0
    APPY.interrupted("stopped before it finished")       # Appy's running jobs didn't finish
    log("STOP: holding position, gripper braked", "warn")

HANDOVER = (310.0, 30.0, 240.0, -15.0)   # handover_x/y/z/pitch when there is no camera (vision.json has them)

def start_seq(coro, what):
    """Start one of the gripping sequences (pick, hand-over, put down, carry) as S.pick_task: one at
    a time, STOP cancels it, and follow is switched off first. Returns whether it started."""
    if S.pick_task and not S.pick_task.done():
        coro.close(); log("A pick or hand-over is already running (press STOP to cancel it).", "warn"); return False
    follow_off(f"{what} started")
    S.pick_task = asyncio.create_task(coro)
    return True

def start_pick(x, y, closing, name="", bring=False):
    """Pick the object at (x, y). It ends holding it at hover over the same spot, or with bring
    at the hand-over point. Returns whether the pick started."""
    if V is None: log("Pick needs the camera/vision module.", "err"); return False
    ok, why = V.pose_health()
    if not ok:
        log(f"Pick refused: {why}. Driving the arm from an unreliable pose is how objects get "
            "missed by centimetres - fix the pose first.", "err")
        return False
    if S.held:
        log(f"Pick refused: already holding {S.held['name'] or 'something'}. Put it down or bring it over first.", "warn")
        return False
    return start_seq(pick_seq(x, y, closing, name, bring), "a pick")

def aim(x, y, z, pitch=None):
    """The tool pitch nearest `pitch` (default: the current one) that puts the tool exactly on
    (x, y, z), or None when no pitch does."""
    p = fk(S.tgt, S.cfg)[1] if pitch is None else pitch
    r = reachable_target(x, y, z, p, S.cfg, S.tgt[4], exact_only=True)
    return r[3] if r is not None and not r[4] else None

# A pick or a put-down goes straight down onto the table and straight back up. The wrist can't hold one
# pitch from hover to grasp (at 130 mm up the reachable pitches are 30-40 deg shallower than at the
# table), and the control loop interpolates JOINTS, so a two-point move swung the jaws through an arc
# up to 13 mm off the line, into the object. Waypoints every PICK_STEP_MM, each exact, keep the tool on
# the line. A pick drives through them at the slider's speed; a put-down goes the last PICK_SLOW_MM
# above the table at PICK_SLOW_DPS.
PICK_STEP_MM = 10.0
PICK_SLOW_MM = 40.0
PICK_SLOW_DPS = 25.0
PICK_PITCH_JUMP = 6.0       # most the pitch may change between two waypoints

def vertical_path(x, y, z_low, z_high, pitch=None, roll_servo=None):
    """Waypoints that take the tool straight up from (x, y, z_low) to (x, y, z_high): a list of
    (z, pitch, servo[4]), lowest first, every PICK_STEP_MM and at both ends, each one exact. Solved
    from the bottom: the grasp at the pitch nearest `pitch` (None: straight down, -90), then each
    height above at the pitch nearest the one below it. None when any height can't be reached
    exactly or the pitch would have to jump."""
    zs = [z_low + PICK_STEP_MM * k for k in range(int((z_high - z_low) / PICK_STEP_MM) + 1)]
    if z_high - zs[-1] > 0.5: zs.append(z_high)
    out, p = [], -90.0 if pitch is None else pitch
    for z in zs:
        r = reachable_target(x, y, z, p, S.cfg, roll_servo, exact_only=True)
        if r is None or r[4]: return None
        if out and abs(r[3] - p) > PICK_PITCH_JUMP: return None
        p = r[3]
        servo, reach, lim = ik(x, y, z, p, S.cfg, roll_servo)
        if reach or lim: return None
        out.append((z, p, [round(v, 2) for v in servo]))
    return out

async def arrive(tol=0.8, pause=0.3, timeout=None):
    """Wait until the commanded joints reach the target. False at once if Live goes off, or when it
    takes longer than the move should at the current speed (plus 4 s)."""
    if timeout is None:
        spd = min(S.speed, S.slow) if S.slow else S.speed
        timeout = 4.0 + max(abs(S.tgt[i] - S.cur[i]) for i in range(5)) / max(spd, 1.0)
    t0 = time.time()
    while time.time() - t0 < timeout:
        if not S.live: return False
        if max(abs(S.tgt[i] - S.cur[i]) for i in range(5)) < tol:
            if pause: await asyncio.sleep(pause)
            return True
        await asyncio.sleep(0.02)
    log(f"arm did not settle within {timeout:.0f}s (speed too low?)", "warn")
    return False

async def run_path(path, z_table, slow_end=True):
    """Drive through waypoints (vertical_path's, in the order given) without stopping between them:
    linearly at the speed limit, easing only into the last, so the arm moves smoothly rather than
    slowing into every waypoint. slow_end: at PICK_SLOW_DPS while within PICK_SLOW_MM of the table
    end. True once at the last."""
    try:
        for i, (z, _, servo) in enumerate(path):
            S.slow = PICK_SLOW_DPS if slow_end and z - z_table <= PICK_SLOW_MM else 0.0
            S.tgt[:4] = list(servo)
            last = i == len(path) - 1
            S.path = not last
            # moving on a little before a waypoint, so the arm never stops at one: at least the 2 deg
            # that used to be, and at least what two ticks cover at speed (arrive() polls about every tick)
            spd = min(S.speed, S.slow) if S.slow else S.speed
            # the last waypoint waits for the command to stop altogether (the loop eases in for ~0.35 s
            # after 0.8 deg, and snaps under 0.1), so a wait counted from here - pick_settle - starts with it still
            if not await arrive(tol=0.1 if last else max(2.0, spd * 0.04), pause=0.0): return False
        return True
    finally:
        S.slow = 0.0; S.path = False

def path_log(who, path, down):
    a, b = (path[-1], path[0]) if down else (path[0], path[-1])
    return (f"{who}: straight {'down' if down else 'up'} from z {a[0]:.0f} to {b[0]:.0f} through {len(path)} "
            f"waypoints, tool pitch {a[1]:.0f} -> {b[1]:.0f}")

async def grip_for(v, secs):
    """Drive the gripper at v for secs, then brake it (unless something else changed it meanwhile).
    Braked however it ends, cancelled included: a 360 servo left driving stalls in its stop."""
    grip_now(v)
    try: await asyncio.sleep(max(0.0, secs))
    finally:
        if S.tgt[5] == clamp(float(v), 0, 180): S.tgt[5] = S.cur[5] = 90.0

def grip_now(v):
    """Set the 360 gripper's command at once, target and current, as the brake always has. It is a
    speed, not a position: ramped under the speed slider like a joint, a timed pulse spends its time
    getting there, and an open right after a squeeze could end before the command was even back
    past 90. At speed 20 a put-down never opened at all."""
    S.tgt[5] = S.cur[5] = clamp(float(v), 0, 180)

def handover_point():
    s = V.s if V is not None else {}
    return tuple(float(s.get(k, d)) for k, d in zip(("handover_x", "handover_y", "handover_z", "handover_pitch"), HANDOVER))

async def carry(x, y, z, pitch, who):
    """Move what the gripper holds to (x, y, z), squeezing on the way as a pick does while it lifts,
    and braked on arrival: between moves the gear train holds it, so the 360 servo never drives for
    longer than one move. Returns False, without moving, when the tool can't get there exactly."""
    p = aim(x, y, z, pitch)
    if p is None or not move_tip(x, y, z, lock=True, pitch=p, who=who, strict=True): return False
    grip_now((V.s if V is not None else {}).get("grip_close", 50.0))
    try: await wait_arrived()
    finally: S.tgt[5] = S.cur[5] = 90.0
    return True

async def carry_to(servo, who):
    """carry() onto a waypoint already solved: squeezing on the way, braked on arrival."""
    S.tgt[:4] = list(servo); grip_now((V.s if V is not None else {}).get("grip_close", 50.0))
    x, y, z = fk(S.tgt, S.cfg)[0][-1]
    log(f"{who}: to ({x:.1f}, {y:.1f}, {z:.1f}), tool pitch {fk(S.tgt, S.cfg)[1]:.0f}")
    try: return await arrive()
    finally: S.tgt[5] = S.cur[5] = 90.0

async def carry_seq(x, y, z):
    """The Camera tab's Hover while holding: carry it over the tapped spot."""
    try:
        if not S.live: log("Carry refused: Live is OFF, the arm would not move.", "err"); return
        if not await carry(x, y, z, V.s["pick_pitch"], "carry"): log("Carry refused: the tool can't reach that spot exactly.", "err")
    except asyncio.CancelledError: log("carry cancelled", "warn"); raise
    except Exception as e: log(f"carry crashed: {e}", "err")

async def handover_seq():
    """Bring it to me: carry it to the hand-over point (toward the operator, up, and a little to their
    right) and hold it there for "let go" or the Open button."""
    try:
        if not S.live: log("Hand-over refused: Live is OFF, the arm would not move.", "err"); return
        if await carry(*handover_point(), "hand-over"): log("Here you go: say let go, or hold Open.", "ok")
        else: log("Hand-over refused: the tool can't reach the hand-over point exactly "
                  "(Camera > Setup > Pick settings).", "err")
    except asyncio.CancelledError: log("hand-over cancelled", "warn"); raise
    except Exception as e: log(f"hand-over crashed: {e}", "err")

async def place_seq(back=False):
    """Put it down: lower what is held to the pick's own grasp height, open, and come back up to hover.
    Right under the tool, or (back) carried first to where it was picked."""
    s = V.s; what = "put back" if back else "put down"
    try:
        if not S.live: log(f"{what.capitalize()} refused: Live is OFF, the arm would not move.", "err"); return
        if back:
            if not S.held: log("Put back refused: nothing was picked up to put back.", "warn"); return
            x, y = S.held["x"], S.held["y"]
        else: x, y, _ = fk(S.tgt, S.cfg)[0][-1]
        tz = V.table_z(x, y); hover = tz + s["hover"]; down = max(s["z_floor"], tz + s["z_grasp_offset"])
        path = vertical_path(x, y, down, hover, s["pick_pitch"], S.tgt[4])
        if path is None:
            log(f"{what.capitalize()} refused: the tool can't go straight down onto the table here. Put it back, or "
                "carry it somewhere else first.", "err")
            return
        if not await carry_to(path[-1][2], "put back" if back else what): return
        log(path_log(what, path, True))
        grip_now(s["grip_close"])                              # held on the way down too
        try: ok = await run_path(path[::-1], tz)
        finally: S.tgt[5] = S.cur[5] = 90.0
        if not ok: log(f"{what.capitalize()}: stopped on the way down", "warn"); return
        log("opening gripper"); await grip_for(s["grip_open"], float(s.get("grip_open_s", 1.5)))
        S.held = None; S.tgt[5] = S.cur[5] = 90.0
        await run_path(path, tz)
        log(f"{what.capitalize()}: done", "ok")
    except asyncio.CancelledError: log(f"{what} cancelled", "warn"); raise
    except Exception as e: log(f"{what} crashed: {e}", "err")
    finally: S.tgt[5] = S.cur[5] = 90.0

VERIFY_MM = 40.0       # a detection this close to where the object was means the pick left it there
VERIFY_ROUNDS = 3      # fresh detection rounds looked at after the lift
VERIFY_S = 4.0         # ...within this long

def can_pick(x, y):
    """Whether a pick could go straight down onto (x, y) with the current pick settings. Vision asks, from
    its detection thread, so a detection out of reach is shown as such and never becomes the target."""
    s = V.s; tz = V.table_z(x, y)
    return vertical_path(x, y, max(s["z_floor"], tz + s["z_grasp_offset"]), tz + s["hover"], s["pick_pitch"]) is not None

async def verify_grasp(x, y, name, since):
    """After the lift: "missed" when the camera still sees `name` where it was picked from in most of
    VERIFY_ROUNDS fresh detection rounds (taken after `since`), "held" when it mostly doesn't, None when
    it can't tell (Detect off, nothing named, no fresh rounds). "held" means only that the spot is clear:
    the arm can hide it from the camera, so a miss under the arm reads as held."""
    if V is None or not name or not V.detect_on: return None
    n = seen = 0; last = since; t0 = time.time()
    while n < VERIFY_ROUNDS and time.time() - t0 < VERIFY_S:
        if V.dets_t > last and V.detect_on:
            last = V.dets_t; n += 1
            # by place, not name: one object can come back as "pen" one round and "pencil" the next
            # not the arm: hovering over the spot, it (and what it holds) can be boxed right there
            if V.near(x, y, VERIFY_MM, skip=("arm",)) is not None: seen += 1
        await asyncio.sleep(0.03)
    if not n: return None
    return "missed" if seen * 2 > n else "held"

async def pick_seq(x, y, closing, name="", bring=False):
    s = V.s; drove = False
    try:
        if not S.live: log("Pick refused: Live is OFF, the arm would not move.", "err"); return
        tries = 1 + max(0, int(s.get("pick_retries", 1)))
        for attempt in range(1, tries + 1):
            tz = V.table_z(x, y)
            want_g = tz + s["z_grasp_offset"]; grasp = max(s["z_floor"], want_g); hover = tz + s["hover"]
            log(f"PICK start: object ({x:.1f}, {y:.1f}), table z {tz:.1f} -> hover z {hover:.0f}, grasp z {grasp:.1f}"
                + (f" (try {attempt} of {tries})" if attempt > 1 else ""))
            if grasp != want_g:
                log(f"grasp z would be {want_g:.1f} (table {tz:.1f} {s['z_grasp_offset']:+.1f}) but z_floor is "
                    f"{s['z_floor']:.1f}, so the tip goes to {grasp:.1f} instead. While this keeps firing, "
                    f"z_grasp_offset has NO EFFECT - z_floor is setting the grasp depth on its own, and "
                    f"adjusting z_grasp_offset will change nothing. Lower z_floor to hand control back.", "warn")
            roll = S.tgt[4]
            if closing is not None:
                az = math.degrees(math.atan2(y, x)); roll = world_to_servo_roll(closing, az)
                log(f"roll: jaws should close along {closing:.0f} deg (table), arm azimuth {az:.0f} deg -> roll servo {roll:.0f}")
            # the whole way down is solved before anything moves: a pick that can't finish doesn't start
            path = vertical_path(x, y, grasp, hover, s["pick_pitch"], roll)
            if path is None:
                log("PICK refused: the tool can't go straight down onto that spot from hover. Try moving the object "
                    "nearer the middle of the reach, or a lower hover or a different pick pitch.", "err"); return
            # The 360 gripper has no open position to hold: braked at 90 the jaws drifted part shut on the way
            # down and the picks missed. So open keeps driving, from here all the way down until the close.
            drove = True; grip_now(s["grip_open"]); opened = time.time()
            S.tgt[4] = roll; S.tgt[:4] = list(path[-1][2])
            log(f"hover: over ({x:.1f}, {y:.1f}) at z {hover:.0f}, tool pitch {path[-1][1]:.0f}")
            if not await arrive(): log("PICK stopped before it got over the object", "warn"); return
            # fully open before going down: at least grip_open_s since the open began
            await asyncio.sleep(max(0.0, float(s.get("grip_open_s", 1.5)) - (time.time() - opened)))
            log(path_log("descend", path, True))
            if not await run_path(path[::-1], tz, slow_end=False): log("PICK stopped on the way down", "warn"); return
            # arrive() knows where the arm was told to be, not where it is: the servos lag the command,
            # so give them pick_settle to really get down before the jaws close
            await asyncio.sleep(max(0.0, float(s.get("pick_settle", 0.5))))
            if not S.live: log("PICK stopped at the bottom", "warn"); return
            grip_now(s["grip_close"]); log("closing gripper"); await asyncio.sleep(float(s.get("grip_close_s", 1.5)))
            S.held = {"x": x, "y": y, "name": name}
            log(path_log("lift", path, False))
            if not await run_path(path, tz, slow_end=False): log("PICK stopped on the way up", "warn"); return
            S.tgt[5] = S.cur[5] = 90.0                 # braked while the camera looks: the gear train holds it
            verdict = await verify_grasp(x, y, name, time.time())
            if verdict != "missed":
                if verdict == "held": log(f"PICK check: the {name} is no longer on the table", "ok")
                break
            S.held = None
            d = V.near(x, y, VERIFY_MM, skip=("arm",))
            log(f"PICK MISSED: the {name} is still on the table" + (f", at ({d['x']:.1f}, {d['y']:.1f})" if d else ""), "err")
            if d is not None and d.get("why") == "weak":
                d = None; log("PICK: seen too faintly to aim another try at", "warn")
            if attempt == tries or d is None:
                log("PICK gave up: nothing is held. Check the jaw angle and the grasp height (Camera > Setup).", "err")
                return
            x, y, closing = d["x"], d["y"], d["closing"]
        if not bring: log("PICK finished: holding it above where it was (bring it to me, put it down, put it back)", "ok")
        elif await carry(*handover_point(), "hand-over"): log("PICK finished: here you go, say let go or hold Open", "ok")
        else: log("PICK finished, holding it above where it was: the hand-over point can't be reached exactly", "warn")
    except asyncio.CancelledError:
        log("pick cancelled", "warn"); raise
    except Exception as e:
        log(f"pick crashed: {e}", "err")
    finally:
        # The 360 gripper has no end position: left at grip_close it drives into its stop and
        # stalls until STOP (see HARDWARE.md, the dead-man's switch). However the pick ends,
        # brake it. Holding, the gear train keeps the jaws shut; a carry squeezes again.
        if drove: S.tgt[5] = S.cur[5] = 90.0

# ---------------- rest: park on the desk ----------------
# Limp, the arm falls wherever gravity takes it, so the rest pose has the tool already on the desk. Getting
# there is the delicate part: a straight joint-space move to a pose on the desk could sweep the tool across
# it, so park() goes over the spot first and comes straight down through IK waypoints, slowly.
REST_ABOVE_MM = 60.0       # park() comes straight down onto the rest pose from this high above it
REST_STEP_MM = 10.0        # ...through an exact IK waypoint every this many mm
REST_DESCENT_DPS = 20.0    # ...at this speed, whatever the speed slider says

def rest_servos():
    """The rest pose (config.json "rest", joint angles) as servo values for joints 0-3, and whether a
    joint limit clipped it. The inverse of joint_angles(), gain included."""
    R, J, servo, clipped = S.cfg["rest"], S.cfg["joints"], [], False
    for i, a in enumerate([R["base"], R["shoulder"], R["elbow"], R["wrist"]]):
        v = J[i]["zero"] + J[i]["sign"] * a / (J[i].get("gain", 1.0) or 1.0)
        c = clamp(v, J[i]["min"], J[i]["max"]); clipped |= abs(c - v) > 0.05; servo.append(round(c, 1))
    return servo, clipped

def rest_approach(rest):
    """Servo targets that bring the tool straight down onto `rest` (4 servo values), highest first: a
    waypoint every REST_STEP_MM from REST_ABOVE_MM above it, each solved exactly at the pitch nearest
    the rest pose's own (within 30 deg) that stays 3 deg clear of every joint limit. A height with no
    such pitch is skipped; [] means nothing above it is reachable."""
    J = S.cfg["joints"]
    pts, p0 = fk(list(rest) + [90.0, 90.0], S.cfg); x, y, z0 = pts[-1]
    def clear(s): return all(min(J[i]["min"], J[i]["max"]) + 3 <= s[i] <= max(J[i]["min"], J[i]["max"]) - 3 for i in range(4))
    out = []
    for k in range(int(REST_ABOVE_MM / REST_STEP_MM), 0, -1):
        z = z0 + k * REST_STEP_MM
        for q in sorted(range(-30, 31), key=abs):
            servo, reach, lim = ik(x, y, z, p0 + q, S.cfg, 90.0)
            if reach or lim or not clear(servo) or math.dist(fk(list(servo) + [90.0, 90.0], S.cfg)[0][-1], (x, y, z)) > 1.0: continue
            out.append([round(v, 2) for v in servo]); break
    return out

async def settle(timeout=15.0):
    """wait_arrived for a sequence that must never be left queued: False at once if Live goes off."""
    t0 = time.time()
    while time.time() - t0 < timeout:
        if not S.live: return False
        if max(abs(S.tgt[i] - S.cur[i]) for i in range(5)) < 0.8: await asyncio.sleep(0.3); return True
        await asyncio.sleep(0.05)
    log(f"arm did not settle within {timeout:.0f}s", "warn")
    return False

async def still(timeout=2.0):
    """Until the arm has stopped: every joint within 0.1 degree of its target (the control loop then
    leaves it be), and one more tick, so its last step went out. settle() calls < 0.8 degrees "there";
    going limp before this, the last easing steps would move a joint past the firmware's "moved: wake
    it" threshold, and it would engage again."""
    t0 = time.time()
    while time.time() - t0 < timeout:
        if not S.live: return False
        if max(abs(S.tgt[i] - S.cur[i]) for i in range(6)) <= 0.1: await asyncio.sleep(0.06); return True
        await asyncio.sleep(0.02)
    return False

AT_REST_DEG = 0.5          # park() from within this of the rest pose (target and arm) is already there

async def park(slow_all=False):
    """Fold to the rest pose: straight up first if the tool is lower than the spot above the rest pose,
    over to that spot, then straight down onto the desk at REST_DESCENT_DPS. True once it is there.
    slow_all (life's own settle): every leg at REST_DESCENT_DPS, not just the descent."""
    rest, clipped = rest_servos()
    await broadcast({"type": "restinfo", "servo": rest + [90.0, S.tgt[5]], "clipped": clipped})
    if clipped: log("Rest pose: a joint limit clips it, so it is not quite the pose that was set", "warn")
    if max(abs(S.tgt[i] - rest[i]) for i in range(4)) <= AT_REST_DEG and abs(S.tgt[4] - 90.0) <= AT_REST_DEG \
            and max(abs(S.cur[i] - S.tgt[i]) for i in range(5)) <= AT_REST_DEG:
        # Already down on it (Dozing settled him there): lifting off the desk only to come back down
        # is a move for nothing. A sub-degree nudge makes the target exactly the rest pose.
        S.tgt[:4] = list(rest); S.tgt[4] = 90.0
        S.tool = tool_from_tgt()
        return True
    path = rest_approach(rest)
    if not path: log("Rest pose: nothing above it is reachable, so it goes there directly (slowly)", "warn")
    try:
        if slow_all: S.slow = REST_DESCENT_DPS
        if path:
            top = fk(path[0] + [90.0, 90.0], S.cfg)[0][-1][2]
            x, y, z = fk(S.tgt, S.cfg)[0][-1]
            pu = aim(x, y, top) if z < top - 1.0 else None
            if pu is not None and move_tip(x, y, top, lock=True, pitch=pu, who="rest: up", strict=True, verbose=False):
                if not await settle(): return False
            S.tgt[:4] = path[0]; S.tgt[4] = 90.0
            if not await settle(): return False
        S.slow = REST_DESCENT_DPS
        for wp in path[1:] + [rest]:
            S.tgt[:4] = list(wp); S.tgt[4] = 90.0
            if not await settle(): return False
        S.tool = tool_from_tgt()
        return True
    finally:
        S.slow = 0.0

def perch_servos():
    """The pose life holds and gestures from (5 servo values): config.json "perch" if saved, else the start pose."""
    p = S.cfg.get("perch")
    return [float(v) for v in p] if isinstance(p, list) and len(p) == 5 else list(START_POSE[:5])

LOW_OVER_REST_MM = 15.0    # a tool this close (sideways) above the rest pose is on the way straight up from it

def low_over_rest():
    """The tool low over the rest pose: below the top of rest_approach()'s line and next to it, where a
    rise or a settle stopped part way (STOP) leaves him. rise() gets up from anywhere on that line."""
    rest, _ = rest_servos(); path = rest_approach(rest)
    if not path: return False
    top = fk(path[0] + [90.0, 90.0], S.cfg)[0][-1][2]
    x, y, z = fk(S.tgt, S.cfg)[0][-1]; rx, ry, _ = fk(list(rest) + [90.0, 90.0], S.cfg)[0][-1]
    return z < top - 1.0 and math.hypot(x - rx, y - ry) <= LOW_OVER_REST_MM

def hold_here():
    """Make the arm's target where it is now: whatever was left of a move is dropped, never queued."""
    S.tgt[:5] = list(S.cur[:5])

async def rise():
    """Get up off the desk to the perch: the reverse of park(). Straight up through rest_approach()'s
    waypoints (from wherever on that line the tool is, the lowest first), then over to the perch, all of it
    at REST_DESCENT_DPS: a move nobody asked for is never at the slider's speed. False the moment settle()
    is, with the arm held where it is: nothing is left queued."""
    rest, _ = rest_servos()
    z = fk(S.tgt, S.cfg)[0][-1][2]
    path = [wp for wp in reversed(rest_approach(rest)) if fk(wp + [90.0, 90.0], S.cfg)[0][-1][2] > z + 1.0]
    try:
        S.slow = REST_DESCENT_DPS
        for wp in path:
            S.tgt[:4] = list(wp); S.tgt[4] = 90.0
            if not await settle(): hold_here(); return False
        S.tgt[:5] = perch_servos()    # clear of the desk (or no way up was found): over to the perch, still slowly
        if not await settle(): hold_here(); return False
        S.tool = tool_from_tgt()
        return True
    finally:
        S.slow = 0.0

def perch_ok():
    """Whether the arm's target may be saved as the perch; logs why not. rise() crosses over to the perch
    from the top of the way down to rest, so the perch may not be lower than that."""
    if S.limp & 0x0F:
        log("Perch not set: an arm joint is relaxed, so its target is not where it is. Wake it and jog it there first.", "warn")
        return False
    rest, _ = rest_servos(); path = rest_approach(rest)
    top = fk((path[0] if path else rest) + [90.0, 90.0], S.cfg)[0][-1][2] + (0.0 if path else REST_ABOVE_MM)
    z = fk(S.tgt, S.cfg)[0][-1][2]
    if z < top:
        log(f"Perch not set: the tool is {z:.0f} mm up, under the {top:.0f} mm the rest pose is approached from", "warn")
        return False
    return True

async def ease_back():
    """Back to the perch from a look toward a spot (life's "back"), slowly. Low over the rest pose (a rise or a
    settle cut short) it goes back up the way rise() does; anywhere else, straight over."""
    rest, _ = rest_servos(); path = rest_approach(rest)
    if path and fk(S.tgt, S.cfg)[0][-1][2] < fk(path[0] + [90.0, 90.0], S.cfg)[0][-1][2] - 1.0: return await rise()
    try:
        S.slow = REST_DESCENT_DPS; S.tgt[:5] = perch_servos()
        if not await settle(): hold_here(); return False
        S.tool = tool_from_tgt()
        return True
    finally:
        S.slow = 0.0

SPOTS = ("desk", "appy", "bench", "door")   # config.json "spots": {name: {"base": joint deg, "pitch": joint deg | None}}
SPOT_WORDS = {"desk": "the desk", "appy": "Appy", "bench": "the bench", "door": "the door"}
LOOK_DPS = 60.0            # a look toward a spot moves no faster than this (or the gesture speed, if slower)

def spot_servos(name, away=False):
    """perch_servos() turned to face saved spot `name`: its base, and its wrist when a pitch was saved. away:
    the base mirrored about the perch's. None when it isn't saved (or is hand-edited into nonsense) or a
    servo would be outside its joint min/max."""
    spots = S.cfg.get("spots"); sp = spots.get(name) if isinstance(spots, dict) else None
    if not isinstance(sp, dict): return None
    s, J = perch_servos(), S.cfg["joints"]
    try:
        want = {0: float(sp["base"])}
        if sp.get("pitch") is not None: want[3] = float(sp["pitch"])
    except (KeyError, TypeError, ValueError): return None
    if away: want[0] = 2 * joint_angles(s, S.cfg)[0] - want[0]
    for i, a in want.items(): s[i] = round(J[i]["zero"] + J[i]["sign"] * a / (J[i].get("gain", 1.0) or 1.0), 2)
    for i in range(5):
        lo, hi = sorted((float(J[i]["min"]), float(J[i]["max"])))
        if not lo <= s[i] <= hi: return None      # (NaN fails this too)
    return s

def away_sign():
    """+1 / -1: the way turn_back swings from the perch, away from the appy spot (+1 with none saved)."""
    spots = S.cfg.get("spots")
    try: d = float(spots["appy"]["base"]) - joint_angles(perch_servos(), S.cfg)[0]
    except (KeyError, TypeError, ValueError): return 1.0
    return -1.0 if d > 0 else 1.0

def look_clear(dest):
    """The tool stays above a gesture's floor (the table + gestures.FLOOR_MM) all along the straight joint
    move from the target to dest, as plan() keeps every keyframe of a gesture."""
    a = list(S.tgt)
    for k in range(41):
        s = [a[i] + (dest[i] - a[i]) * k / 40 for i in range(5)] + [a[5]]
        x, y, z = fk(s, S.cfg)[0][-1]
        if z < (V.table_z(x, y) if V is not None else 5.0) + gestures.FLOOR_MM: return False
    return True

async def turn_to(dest):
    """An absolute move to dest (5 servo values) at LOOK_DPS at most (and no faster than a gesture); one that
    also moves the shoulder or elbow (from a pose off the perch) is a pose change, at REST_DESCENT_DPS. False
    the moment settle() is, with the arm held where it is: nothing is left queued."""
    try:
        look_only = max(abs(dest[i] - S.tgt[i]) for i in (1, 2)) <= 1.0
        S.slow = min(LOOK_DPS, HEAR.s["gesture_speed"] if HEAR is not None else 120.0) if look_only else REST_DESCENT_DPS
        S.tgt[:5] = list(dest)
        if not await settle(): hold_here(); return False
        S.tool = tool_from_tgt()
        return True
    except asyncio.CancelledError:
        # Cancelled from outside (another command, voice off, the last page): voice_cancel() holds only his own
        # moves, so held here; unless whoever cancelled has already given the arm a target of its own.
        if S.tgt[:5] == list(dest): hold_here()
        raise
    finally:
        S.slow = 0.0

async def look(name, away=False):
    """Face saved spot `name` (or away from it), slowly; False without moving when it doesn't resolve or the
    way there passes near the table."""
    dest = spot_servos(name, away)
    if dest is None or not look_clear(dest): return False
    return await turn_to(dest)

async def rest_seq():
    """The Rest pose button (and "Dummy, rest pose"): park and stay engaged."""
    try:
        if await park(): log("Rest pose: parked on the desk", "ok"); await broadcast(S.tool)
        else: log("Rest pose: stopped before it got there", "warn")
    except asyncio.CancelledError:
        log("Rest pose cancelled: the arm holds where it is", "warn"); raise

# ---------------- finger follow ----------------
# Messages that mean a person has taken the arm over. Checked once at the top of handle(), so a
# new manual control only has to be added here to be safe against a follow fighting it.
# Messages that may arrive while follow drives the arm. Everything else switches it off first:
# an allowlist, because a list of the dangerous ones goes stale silently. Relax, creep, flip or
# set-zero during follow would have the next finger move wake a limp servo under the operator's
# hand, or solve with a mirrored joint. unlock and live are safe only when switching OFF.
# The Voice tab's own messages never move the arm (a spoken command arrives as its own message), and a
# gesture pauses follow's writes and comes back to where it started.
FOLLOW_SAFE = frozenset(("follow", "follow_z", "speed", "client", "resync", "vset", "cam_auto", "detect", "cam_click",
                         "pose_lock", "grip", "roll", "jaws", "voice_set", "voice_ptt", "voice_train", "voice_mics",
                         "gesture", "debug"))
LIFE_TOUCH = frozenset(("grip", "roll", "jaws", "gesture"))   # in FOLLOW_SAFE, but a hand on the controls for life
FOLLOW_HOVER = (20.0, 400.0)   # mm above the table; a held Low / High also stops where the arm can't reach
# The height buttons under Follow finger: a tap loads one of these, holding Low / High moves
# the height down / up from wherever it is at FOLLOW_NUDGE_MMS, as far as the arm reaches.
FOLLOW_PRESETS = {"low": 70.0, "hover": 110.0, "high": 160.0}
FOLLOW_NUDGE_MMS = 40.0

def follow_breaks(t, m):
    if t == "live": return not m.get("on")        # Live off stops it; on is a no-op
    if t == "unlock": return bool(m.get("on"))    # the Camera tab sends unlock-off on every visit
    return t not in FOLLOW_SAFE

def follow_hover():
    return clamp(float(V.s.get("follow_hover", 110.0)), *FOLLOW_HOVER)

def follow_preset():
    h = follow_hover()
    return next((k for k, v in FOLLOW_PRESETS.items() if abs(v - h) < 0.5), "")

def set_follow_hover(mm, save=True):
    """Change the hover height. While following, the held target is rewritten at the new height
    on the next tick, so the arm rises or sinks in place even with no finger in view."""
    mm = clamp(float(mm), *FOLLOW_HOVER)
    if save: V.set_setting("follow_hover", mm)
    else: V.s["follow_hover"] = mm      # held: saved once, on release
    if S.follow: S.follow_pending = True

def follow_spot():
    """Where a height change is checked: the spot follow is holding, else under the tool now."""
    if S.follow and S.follow_target: return S.follow_target[0], S.follow_target[1]
    x, y, _ = fk(S.tgt, S.cfg)[0][-1]
    return x, y

def hover_reaches(h):
    x, y = follow_spot()
    p = S.follow_pitch if S.follow_pitch is not None else fk(S.tgt, S.cfg)[1]
    r = reachable_target(x, y, V.table_z(x, y) + h, p, S.cfg, S.tgt[4], exact_only=True)
    return r is not None and not r[4]

def follow_nudge_tick(now, dt):
    d, deadline = S.follow_nudge
    if now > deadline:                  # the resends stopped: released, or the tablet went away
        S.follow_nudge = None; S.follow_hlimit = ''; V.save()
        log(f"Follow height {follow_hover():.0f} mm", "info"); return
    h0 = follow_hover(); h = clamp(h0 + d * FOLLOW_NUDGE_MMS * dt, *FOLLOW_HOVER)
    # Stop at the last height the arm still hits exactly over this spot, rather than letting
    # reachable_target pull it sideways. A height already out of reach may still move, to get back in.
    if h != h0 and not hover_reaches(h) and hover_reaches(h0):
        S.follow_hlimit = "highest" if d > 0 else "lowest"; return
    S.follow_hlimit = "highest" if h >= FOLLOW_HOVER[1] else "lowest" if h <= FOLLOW_HOVER[0] else ""
    set_follow_hover(h, save=False)

def follow_on():
    """Switch follow on. Returns why it refused, or None."""
    global FC, HT
    if S.follow: return
    voice_cancel()      # a spoken relax folding the arm must not go limp under a follow
    S.life_placed = True                # wherever follow leaves the arm, a person put it there
    def no(why): log(f"Follow refused: {why}", "err"); return why
    if V is None: return no("vision is not running (no arm camera plugged in, camera files missing, --no-camera, or OpenCV not installed)")
    ok, why = V.pose_health()
    if not ok: return no(f"{why}. The arm would hover over the wrong spot - fix the pose first")
    if not S.live: return no("Live is OFF, the arm would not move")
    if S.pick_task and not S.pick_task.done(): return no("a pick is running (press STOP to cancel it)")
    try:
        # lazily: finger.py pulls in MediaPipe, which the rest of the server must not need
        from finger import FollowController, HandTracker, TRACK_HZ
        if FC is None: FC = FollowController()
        if HT is None: HT = HandTracker(V, log, HERE)
    except Exception as e:
        return no(f"finger tracking could not load ({type(e).__name__}: {e})")
    ok, why = HT.available()
    if not ok: return no(why)
    FC.reset(time.time()); HT.on_obs = FC.feed; HT.hz = TRACK_HZ
    try: HT.start()
    except Exception as e: return no(f"the hand tracker did not start ({e})")
    # Fixed for the session so the wrist does not wave around as the finger moves.
    fp = V.s.get("follow_pitch")
    S.follow_pitch = clamp(fk(S.tgt, S.cfg)[1] if fp is None else float(fp), *FOLLOW_PITCHES)
    S.follow, S.follow_state, S.follow_status = True, 'idle', 'show a pointing finger'
    S.follow_target, S.follow_clamped, S.follow_last_write, S.follow_pending = None, False, 0.0, False
    S.follow_kind, S.follow_fail = '', None
    log(f"Follow ON: point at the table. Tool pitch {S.follow_pitch:.0f}, hover "
        f"{follow_hover():.0f} mm above the table", "ok")

def follow_off(why, lvl="warn"):
    """The one way out of follow, for the toggle and every interlock. The arm keeps the
    last target it was given, so it settles and holds rather than snapping anywhere."""
    if not S.follow: return
    S.follow = False
    try:
        if HT is not None: HT.stop()
    except Exception as e: print("hand tracker stop:", e)
    if FC is not None: FC.reset()
    S.follow_state, S.follow_status, S.follow_target, S.follow_clamped = 'idle', '', None, False
    S.follow_pending, S.follow_kind = False, ''
    if V is not None: V.follow_overlay = None
    log(f"Follow OFF: {why}", lvl)

def follow_note(state, status, kind=""):
    """Set the follow state for the UI; log only on a transition, never per tick. Going in and
    out of the reach limit is not logged: a finger held at the edge would flap it."""
    loud = lambda k: k if k in ("paused", "reach") else ""
    if (state, loud(kind)) != (S.follow_state, loud(S.follow_kind)):
        log(f"follow: {status}", "warn" if kind in ("paused", "reach") else "info")
    S.follow_state, S.follow_status, S.follow_kind = state, status, kind

def follow_tick(now):
    """One control-loop tick of follow. Cheap unless a write is due: reachable_target only
    runs then, at most every 50 ms, and only for a changed (or still unwritten) target."""
    if HT.error: return follow_off(f"hand tracker failed: {HT.error}")
    if not S.live: return follow_off("Live is off" + (" (serial link lost)" if S.ser is None and S.port else ""))
    ok, _ = V.pose_health()
    if not ok:
        # Hold, don't write: the finger's table position comes from the very pose that is bad.
        # Reset every tick so nothing seen through it survives (not the filters, not the
        # rewind history); once the pose is back the finger has to arm again.
        FC.reset(now)
        follow_note('holding', 'paused: camera pose unhealthy', 'paused')
    else:
        FC.p.lead_mm = float(V.s.get("follow_lead", 30.0))
        FC.p.deadband_mm = float(V.s.get("follow_deadband", 3.0))
        out = FC.step(now)
        if out.changed: S.follow_pending = True
        if out.target is None: kind = ""
        elif S.follow_pending and S.follow_kind == "reach": kind = "reach"   # still waiting to be reachable
        else: kind = "clamped" if S.follow_clamped else ""
        # a gesture pauses the writes; the target stays pending and is written once it is over
        if out.target is not None and S.follow_pending and now - S.follow_last_write >= 0.05 and not S.gesture:
            x, y = out.target
            # never anything derived from the finger: a fixed hover, so the arm cannot come down into the hand
            z = V.table_z(x, y) + follow_hover()
            key = (round(x), round(y), round(z), round(S.tgt[4]))
            # Proving nothing reaches a point scans every pitch at every radius (~35 ms on the
            # event loop), so a point already proven unreachable is not tried again until it
            # moves. A held Low / High stops at a reachable height, so this is a backstop.
            r = None if key == S.follow_fail else reachable_target(x, y, z, S.follow_pitch, S.cfg, S.tgt[4])
            S.follow_last_write = now
            if r is None: kind, S.follow_fail = "reach", key
            else:
                rx, ry, rz, rp, S.follow_clamped = r
                servo, S.reach, S.limited = ik(rx, ry, rz, rp, S.cfg, S.tgt[4])
                S.tgt[:4] = servo          # never roll or gripper
                S.follow_target = (rx, ry, rz); S.follow_pending = False
                kind = "clamped" if S.follow_clamped else ""
        follow_note(out.state, "out of reach" if kind == "reach" else
                    out.status + (" (at the reach limit)" if kind == "clamped" else ""), kind)
    ob = HT.latest      # the overlay: only a recent observation, a stale hand would mislead
    try: fresh = ob is not None and now - ob.t < 0.5
    except Exception: fresh = False
    V.follow_overlay = {"lm": ob.lm_px, "tip": ob.tip_px, "pointing": ob.pointing,
                        "target": S.follow_target, "state": S.follow_state} if fresh else None

def record_marker(mid):
    if V is None: return
    if not S.live: log("Turn Live ON, jog the tip onto the marker centre, then record.", "err"); return
    if max(abs(S.tgt[i] - S.cur[i]) for i in range(5)) > 1.0: log("Arm is still moving - wait, then record.", "warn"); return
    pts, pitch = fk(S.cur, S.cfg); x, y, z = pts[-1]
    V.record_marker(mid, (x, y, z), pitch, S.cur[4])
    log(f"Marker {mid} recorded: tool point X={x:.1f} Y={y:.1f} Z={z:.1f} "
        f"(tool pitch {pitch:.0f}, roll servo {S.cur[4]:.0f})", "ok")
    if not has_tool(S.cfg):
        log("note: config.json has no tool offset, so this is the L3 centreline point, not the "
            "real grasp point. Touch every marker at the SAME wrist pitch and roll until the "
            "tool is measured, or the four Z values will not describe one plane.", "warn")

def push_limits():
    for i, j in enumerate(S.cfg["joints"]):
        lo, hi = (0, 180) if S.unlock else (j["min"], j["max"])

        # --- FORCE FULL RANGE FOR 360 GRIPPER ---
        if i == 5:
            lo, hi = 0.0, 180.0

        if not ser_write(f"L {i} {lo:.1f} {hi:.1f}\n".encode()): return

def lims(i):
    j = S.cfg["joints"][i]
    return (0.0, 180.0) if S.unlock else (float(j["min"]), float(j["max"]))

def serial_send(angles):
    ser_write(("J " + " ".join(f"{a:.1f}" for a in angles) + "\n").encode())

def ser_write(data):
    """Every write to the arm goes through here. False, with the link given up, when it fails:
    a dead link kept as S.ser shows as connected and is never reconnected."""
    if S.ser is None: return False
    try: S.ser.write(data)
    except Exception as e: link_lost(e); return False
    S.last_write = time.time(); return True

def arm_play(line):
    """A "T f ms ..." sound for the arm's speaker (hearing.Sounds calls this, from any thread).
    True when it went to the arm; False (no link, or firmware without a speaker) and the caller
    plays it on the laptop. Writes happen on the event loop only, so a failed one gives the link
    up there (link_lost), never on the voice thread. From another thread True means "handed to
    the loop": should the link drop before the loop writes it, that one sound is lost, not moved
    to the laptop (rare, and the next sound finds the link gone)."""
    if S.ser is None or "tone" not in S.arm_caps or LOOP is None: return False
    try: on_loop = asyncio.get_running_loop() is LOOP
    except RuntimeError: on_loop = False
    if on_loop: return ser_write(line)
    LOOP.call_soon_threadsafe(ser_write, line)
    return True

def link_lost(why):
    """The one way a link is given up: a failed write, or the reader seeing the arm hang up. The UI
    then shows it lost, and reconnect_loop takes over."""
    if S.ser is None: return
    log(f"Arm link lost ({why}). Live is OFF; reconnecting.", "warn")
    try: S.ser.close()
    except Exception: pass
    if S.live: S.live_off_why = "link_lost"     # Appy's "live" off event says so (appy_live_tick)
    S.ser = None; S.live = False; S.lost_at = time.time(); S.up_at = None
    follow_off("serial link lost")
    voice_cancel()      # a gesture or relax fold must not carry on, and move, once Live is back (his own move is held)

def link_down():
    """A real arm is configured (not --sim) and its link is gone: nothing a target is set for reaches it."""
    return S.ser is None and S.port is not None

HEARTBEAT_S = 1.0

def link_heartbeat():
    """Each tick: GET on a WiFi link nothing was written to for a second. An arm that died without
    a word (power cut, out of range) is otherwise found only by the next command, and shows as
    connected until then; the unanswered GET fails within TCP_USER_TIMEOUT (armlink.py). Over USB a
    pulled cable already fails the reader at once."""
    if S.ser is None or "://" not in (S.port or ""): return
    if time.time() - S.last_write >= HEARTBEAT_S: ser_write(b"GET\n")

def check_link():
    """On the event loop, each tick: act on a hang-up the reader thread saw. An idle arm is written
    nothing, so without this a WiFi link the arm dropped would show as connected for good."""
    hung = S.hung_up
    if hung and hung[0] is S.ser: link_lost(hung[1])

async def reconnect_loop():
    while True:
        await asyncio.sleep(2)
        if S.ser is None and S.port:
            try:
                ser, pose = await asyncio.get_running_loop().run_in_executor(None, connect_serial, S.port)
            except Exception as e:
                # Say why once, not every 2 s: an unplugged arm is normal, a refused key is not.
                if str(e) != S.link_err and ("key" in str(e) or "paired" in str(e) or "firmware" in str(e)):
                    log(f"Arm on WiFi: {e}", "warn")
                S.link_err = str(e)
                continue
            S.link_err = None
            if ser is None: continue        # opened, but the firmware never answered GET: try again
            S.ser = ser; S.up_at = time.monotonic(); push_limits()
            if S.ser is None: continue      # it dropped again at once
            if pose and len(pose) == 6:
                S.cur = pose; S.tgt = list(pose); S.live = False
                S.tool = tool_from_tgt(); await broadcast(S.tool)
            log("Serial reconnected. Live is OFF - turn it on again.", "warn")
            say_reboot(time.time() - S.lost_at)

def say_reboot(since_lost):
    """After a reconnect: the arm restarted while it was gone (the up time is shorter than the gap), so
    the link drop was the arm going down, not the WiFi. Say why, and whether its servos held."""
    b = S.arm_boot
    if not b or b[1] > since_lost + 5: return
    why, up, held = b
    what = {"brownout": "its supply dipped (brownout: check the ESP32's charger and the common ground)",
            "crash": "its firmware crashed", "watchdog": "its firmware hung (watchdog)",
            "poweron": "it lost power"}.get(why, f"it restarted ({why})")
    log(f"The arm restarted {up} s ago: {what}. " +
        ("Its servos held their pose through it." if held else "Its servos went limp."), "warn")

async def broadcast(msg):
    for ws in list(S.clients):
        try: await ws.send_json(msg)
        except Exception: S.clients.discard(ws)

def r1(v):
    """Round every float to 0.1 (mm or degrees): halves the JSON a slow browser has to parse,
    and makes an idle arm's states compare equal so poll clients can skip them."""
    if isinstance(v, float): return round(v, 1)
    if isinstance(v, (list, tuple)): return [r1(x) for x in v]
    if isinstance(v, dict): return {k: r1(x) for k, x in v.items()}
    return v

RAMP_DPS2 = 240.0      # how gently a joint gets up to speed and brakes, deg/s per second

def ramp(dist, vel, spd, dt):
    """The joints' next speeds (deg/s, signed) for a move that starts gently, cruises at spd and brakes
    to a stop right on the target. dist is what each joint has left, vel its speed now. The joint with
    the furthest to go sets the pace and the others keep their proportion, so all arrive together.
    A joint never coasts away from its target: told to stop or turn back, it starts again from 0."""
    far = max((abs(d) for d in dist), default=0.0)
    if far <= 0 or dt <= 0: return [0.0] * len(dist)
    a = RAMP_DPS2 * dt
    top = min(spd, (math.sqrt(a * a + 8 * RAMP_DPS2 * far) - a) / 2)    # the fastest it can still brake from
    out = []
    for d, v in zip(dist, vel):
        share = abs(d) / far
        now = abs(v) if v * d > 0 else 0.0
        out.append(math.copysign(min(top * share, now + a * share, abs(d) / dt), d))
    return out

async def control_loop():
    last = time.time(); last_sent = None; tick = 0; vel = [0.0] * 6
    while True:
        await asyncio.sleep(0.02)
        now = time.time(); dt = now - last; last = now
        check_link()
        appy_live_tick()        # after check_link: a lost link that turns Live off is news for Appy this tick
        appy_arm_tick()         # ... and so is the link itself going or coming back
        if S.follow_nudge and V is not None: follow_nudge_tick(now, dt)
        if S.voice_ptt and now > S.voice_ptt:     # push to talk whose release never arrived
            S.voice_ptt = 0.0
            if HEAR is not None: HEAR.ptt(False)
        if S.follow:
            try: follow_tick(now)
            except Exception as e: follow_off(f"follow crashed: {type(e).__name__}: {e}")
        if S.creep:
            i, d, dl = S.creep
            if now > dl: S.creep = None
            else:
                S.tgt[i] = clamp(S.tgt[i] + d * 4.0 * dt, 0, 180)
                S.tgt[i] = clamp(S.tgt[i], S.cur[i] - 3, S.cur[i] + 3)
        if S.live:
            max_dist = max(abs(S.tgt[i] - S.cur[i]) for i in range(6))
            if max_dist > 0.1:
              spd = S.gesture_speed if S.gesture else min(S.speed, S.slow) if S.slow else S.speed
              dists = [S.tgt[i] - S.cur[i] for i in range(6)]
              ramped = ramp(dists, vel, spd, dt)
              for i, dist in enumerate(dists):
                joint_speed_limit = (spd * dt) * (abs(dist) / max_dist)

                # Gripper (5) gets no ramp - strictly bound by speed slider. Nor does a
                # gesture: linear at its own speed, so its keyframes land on time. Nor a straight-line
                # path between waypoints: eased into each one, it slowed and lurched every 10 mm.
                if i == 5 or S.gesture or S.path:
                    step = clamp(dist, -joint_speed_limit, joint_speed_limit)
                else:
                    step = ramped[i] * dt
                vel[i] = step / dt if dt > 0 else 0.0      # so a ramp that follows a path carries on at its speed

                if abs(dist) < 0.1:
                    S.cur[i] = S.tgt[i]
                else:
                    S.cur[i] += step
            else: vel = [0.0] * 6
            if last_sent != S.cur:
                if last_sent is not None:   # the firmware wakes a limp channel as soon as it is moved
                    for i in range(6):
                        if abs(S.cur[i] - last_sent[i]) > 0.05: S.limp &= ~(1 << i)
                serial_send(S.cur)
                last_sent = list(S.cur)
        else: vel = [0.0] * 6
        link_heartbeat()
        if V is not None:   # feed the camera overlay with where the arm thinks its tip is
            pts = fk(S.cur, S.cfg)[0]; tip = pts[-1]; V.tip_cur = tip; V.tip_tgt = fk(S.tgt, S.cfg)[0][-1]; V.arm_pts = pts
            g = S.cfg["joints"][4].get("gain", 1.0) or 1.0
            V.jaw_deg = (math.degrees(math.atan2(tip[1], tip[0])) + jaw_rel(S.cur[4], V.roll, g)) % 180.0
        tick += 1
        if tick % 50 == 0: reap_polls()
        if tick % 10 == 0 and LIFE is not None: life_tick_safe(now)
        while NEWLOGS: await broadcast(NEWLOGS.pop(0))
        if tick % 2 == 0 and S.clients:
            await broadcast(r1({"type": "state", "cur": S.cur, "tgt": S.tgt,
                             "pts_cur": fk(S.cur, S.cfg)[0], "pts_tgt": fk(S.tgt, S.cfg)[0],
                             "pl_cur": fk_planar(S.cur, S.cfg), "pl_tgt": fk_planar(S.tgt, S.cfg),
                             "ang": joint_angles(S.tgt, S.cfg), "ranges": [[round(a), round(b)] for a, b in joint_ranges(S.cfg)], "tool": tool_state(),
                             "live": S.live, "speed": S.speed, "reach": S.reach, "limited": S.limited,
                             "hw": S.ser is not None, "engaged": S.engaged, "lost": S.ser is None and S.port is not None,
                             "held": S.held,
                             "follow": {"on": S.follow, "state": S.follow_state, "status": S.follow_status,
                                        "target": S.follow_target, "clamped": S.follow_clamped,
                                        "hover": follow_hover() if V is not None else None,
                                        "preset": follow_preset() if V is not None else "",
                                        "hlimit": S.follow_hlimit}}))
        if tick % 6 == 3 and S.clients and HEAR is not None:
            try: vs = voice_status()
            except Exception as e: vs = None; print("voice status:", e)   # never let voice stop the control loop
            if vs: await broadcast(vs)
        if tick % 10 == 0 and S.clients and V is not None:
            st = V.status(); st["busy"] = bool(S.pick_task and not S.pick_task.done())
            await broadcast(st)

async def handle(ws, m):
    t = m.get("type")
    if S.follow and follow_breaks(t, m):
        follow_off("STOP" if t == "stop" else "Live turned off" if t == "live" else f"manual control took over ({t})")
    if ws is not VOICE and S.voice_task and not S.voice_task.done() and follow_breaks(t, m):
        voice_cancel()      # a spoken relax is folding the arm: the same messages that end follow take over
    if ws is not VOICE and (follow_breaks(t, m) or t == "live"):
        life_hush()         # someone is at the controls (Live on too): no moves of his own for LIFE_HUSH_S
    elif ws is not VOICE and t in LIFE_TOUCH:
        # Safe during follow, but still someone at the controls: his own move stops first (it sets whole
        # poses, so it would undo a roll set mid-glance), then the hush. A spoken task carries on, as before.
        if life_owns(): voice_cancel()
        life_hush()
    if t == "target":
        S.tool = {k: float(m[k]) for k in ("x", "y", "z", "pitch")}
        S.tool["x"] = max(0.0, S.tool["x"])
        S.tgt[4] = clamp(float(m["roll"]), S.cfg["joints"][4]["min"], S.cfg["joints"][4]["max"])
        S.tgt[5] = clamp(float(m["grip"]), S.cfg["joints"][5]["min"], S.cfg["joints"][5]["max"])
        solve()
    elif t == "tip":
        move_tip(float(m["x"]), float(m["y"]), float(m["z"]), lock=bool(m.get("lock")),
                 pitch=m.get("pitch"), who="tip", verbose=bool(m.get("log")))

    elif t == "planar":
        # side-view tip drag: reach + height only. The base keeps its own angle, so a second finger
        # can turn it (top view) at the same time without the two drags fighting.
        base = S.tgt[0]; yaw = math.radians(joint_angles(S.tgt, S.cfg)[0]); r = max(0.0, float(m["r"]))
        move_tip(r * math.cos(yaw), r * math.sin(yaw), float(m["z"]), lock=bool(m.get("lock")), who="tip", verbose=False)
        S.tgt[0] = base

    elif t == "joints":
        # Only the named joints move; the others keep their exact servo value, so turning the base
        # (top-view drag sends yaw alone) cannot change reach or height. Inverse of joint_angles().
        J = S.cfg["joints"]; lim = False
        for i, k in enumerate(("yaw", "alpha", "beta", "gamma")):
            if k not in m: continue
            g = J[i].get("gain", 1.0) or 1.0
            v = J[i]["zero"] + J[i]["sign"] * float(m[k]) / g; c = clamp(v, J[i]["min"], J[i]["max"])
            lim |= abs(c - v) > 1e-6; S.tgt[i] = c
        S.limited = lim; S.reach = False

    elif t == "pitch":
        tip = tool_state()
        servo, S.reach, S.limited = ik(tip["x"], tip["y"], tip["z"], float(m["pitch"]), S.cfg)
        S.tgt[:4] = servo
    elif t in ("roll", "grip"):
        i = 4 if t == "roll" else 5
        if i == 5:
            # 360 servo needs the full 0-180 range for speed control
            S.tgt[i] = clamp(float(m["angle"]), 0.0, 180.0)
            if S.tgt[i] > 95.0: S.held = None      # opening lets go of whatever a pick was holding
        else:
            J = S.cfg["joints"][i]
            S.tgt[i] = clamp(float(m["angle"]), J["min"], J["max"])
    elif t == "raw":
        i = int(m["servo"]); lo, hi = lims(i); S.tgt[i] = clamp(float(m["angle"]), lo, hi)
    elif t == "nudge":
        i = int(m["servo"]); lo, hi = lims(i); d = float(m["delta"])
        if m.get("joint") and i < 4: d *= S.cfg["joints"][i]["sign"]
        S.tgt[i] = clamp(S.tgt[i] + d, lo, hi)
    elif t == "jointpos":
        i = int(m["joint"]); J = S.cfg["joints"][i]; lo, hi = lims(i)
        S.tgt[i] = clamp(J["zero"] + J["sign"] * float(m["angle"]), lo, hi)
    elif t == "unlock":
        S.unlock = bool(m["on"]); S.creep = None; push_limits()
    elif t == "creep":
        i, d = int(m["servo"]), int(m["dir"])
        if d != 0: S.creep = (i, d, time.time() + 0.4)
        elif S.creep and S.creep[0] == i:
            dd = S.creep[1]; S.creep = None; J = S.cfg["joints"][i]; back = 8.0
            if dd < 0: J["min"] = round(clamp(S.cur[i] + back, 0, 180), 1); S.tgt[i] = J["min"]
            else:      J["max"] = round(clamp(S.cur[i] - back, 0, 180), 1); S.tgt[i] = J["max"]
            if J["min"] > J["max"] - 10: J["min"], J["max"] = min(J["min"], J["max"] - 10), J["max"]
            save_cfg(); push_limits(); await broadcast({"type": "cfg", "cfg": S.cfg})
    elif t == "resync":
        S.tool = tool_from_tgt(); await ws.send_json(S.tool)
    elif t == "rest":
        # a sequence now, not a target: it parks on the desk (park()), which takes a moving arm
        if not S.live: log("Rest pose needs Live on: it comes down onto the desk slowly, so the arm has to be moving.", "warn")
        else:
            voice_cancel(); S.voice_task = asyncio.create_task(rest_seq())
            if LIFE is not None: LIFE.told_to_rest()      # Awake stays down until he is spoken to again
    elif t == "relax":
        S.limp = int(m["mask"]) & 63
        if S.limp & 0x20: S.held = None    # a limp gripper may let go
        if ser_write(f"R {S.limp}\n".encode()): S.engaged = True
        if not S.limp:
            # Wake all: every servo engages where it was last told to be (where a parked arm really is,
            # so nothing jumps), then the arm travels to the start pose under the speed limit, gripper braked
            S.tgt = list(START_POSE); S.tgt[5] = S.cur[5] = 90.0
            S.tool = tool_from_tgt(); await broadcast(S.tool)
    elif t == "debug":         # Personality > No limits {timing}: debugging life and Appy without the waits
        timing = bool(m.get("timing", S.debug_timing))
        if timing != S.debug_timing:
            S.debug_timing = timing
            if timing: log("Debug: No limits ON - no hush, no gaps, no quiet hours (off at restart)", "warn")
            else: log("Debug: No limits OFF - every limit is back", "ok")
    elif t == "live" and m.get("on") and link_down():
        # nothing to drive: Live on here would move a model of the arm, and Appy, life and gestures with it
        log("Live stays OFF: the arm isn't connected (reconnecting; turn Live on once it's back).", "warn")
    elif t == "live":
        S.live = bool(m["on"])
        log("Live " + ("ON" if S.live else "OFF"), "ok" if S.live else "warn")
        if S.live:
            S.limp = 0                  # R 0 below (with no arm there is nothing limp to model)
            S.tgt[5] = S.cur[5] = 90.0  # the firmware boots with the gripper at 100 (see START_POSE): engage it braked
        if S.live and ser_write(b"R 0\n"): S.engaged = True; push_limits()
    elif t == "speed": S.speed = clamp(float(m["dps"]), 5, 180)
    elif t == "home":
        S.tgt = list(START_POSE); S.tgt[5] = S.cur[5] = 90.0     # the joints' start pose, gripper braked
        S.tool = tool_from_tgt(); await broadcast(S.tool)
    elif t == "setperch" and not perch_ok():
        pass                       # perch_ok() said why
    elif t in ("setspot", "clearspot") and m.get("name") not in SPOTS:
        log(f"No such spot: {str(m.get('name'))[:40]!r}", "warn")
    elif t == "setspot" and S.limp & 0x0F:
        log("Spot not saved: an arm joint is relaxed, so its target is not where it is. Wake it and jog it there first.", "warn")
    elif t in ("setzero", "flip", "setlim", "links", "setrest", "setperch", "setspot", "clearspot"):
        if t == "setzero":
            i = int(m["joint"]); S.cfg["joints"][i]["zero"] = round(S.tgt[i], 1)
        elif t == "setrest":       # Calibrate > Set rest here: wherever the arm was jogged to park
            a = [round(v, 1) for v in joint_angles(S.tgt, S.cfg)]
            S.cfg["rest"] = dict(zip(("base", "shoulder", "elbow", "wrist"), a))
            x, y, z = fk(S.tgt, S.cfg)[0][-1]
            log(f"Rest pose set here: tool at ({x:.0f}, {y:.0f}, {z:.0f}), joints {a}", "ok")
        elif t == "setperch":      # Calibrate > Set perch here: the pose life holds and gestures from
            S.cfg["perch"] = [round(v, 1) for v in S.tgt[:5]]
            x, y, z = fk(S.tgt, S.cfg)[0][-1]
            log(f"Perch set here: tool at ({x:.0f}, {y:.0f}, {z:.0f})", "ok")
        elif t in ("setspot", "clearspot"):     # Personality > Save desk / Appy / bench / door direction
            if not isinstance(S.cfg.get("spots"), dict): S.cfg["spots"] = {}
            if t == "clearspot": S.cfg["spots"].pop(m["name"], None); log(f'Spot "{m["name"]}" cleared', "ok")
            else:
                a = joint_angles(S.tgt, S.cfg)
                S.cfg["spots"][m["name"]] = {"base": round(a[0], 1), "pitch": round(a[3], 1)}
                log(f'Spot "{m["name"]}" saved here: base {a[0]:.0f}°', "ok")
        elif t == "flip":
            i = int(m["joint"]); S.cfg["joints"][i]["sign"] *= -1
        elif t == "setlim":
            i = int(m["joint"]); S.cfg["joints"][i][m["which"]] = round(S.tgt[i], 1)
        else:
            for k, v in m["links"].items():
                if k in S.cfg["links"] and float(v) > 0: S.cfg["links"][k] = float(v)
        save_cfg(); push_limits()
        await broadcast({"type": "cfg", "cfg": S.cfg})

    # ---------- camera / vision / pick ----------
    elif t == "stop":
        do_stop()
        if ws is not VOICE: APPY.push("stopped", by="page", ago=0.0)    # (a spoken one, or Appy's, is told where it came in)
    elif t == "client": log("client: " + str(m.get("info", ""))[:300])
    elif t == "jog":
        tip = tool_state()
        move_tip(tip["x"] + float(m.get("dx", 0)), tip["y"] + float(m.get("dy", 0)), tip["z"] + float(m.get("dz", 0)),
                 lock=True, who="jog")
    elif t == "follow":
        if m.get("on"): follow_on()
        else: follow_off("switched off", "info")
    elif t in VOICE_MSGS: await voice_msg(t, m)
    elif t == "gesture":       # the Personality page's Try buttons
        if m.get("name") in gestures.GESTURES:
            r, ok = await voice_gesture(m["name"])
            log(f"Gesture: {r}", "ok" if ok else "warn")
    elif t == "handover": start_seq(handover_seq(), "a hand-over")    # needs no camera: it's a fixed point
    elif V is None and t in ("cam_click", "goto_click", "pick_click", "pick_detected", "put_down", "vset", "cam_auto", "detect", "pose_lock", "follow_z",
                             "marker_record", "marker_apply", "marker_reset", "marker_tape",
                             "roll_zero", "roll_flip", "jaws"):
        log("Vision is not running (no arm camera plugged in, camera files missing, --no-camera, or OpenCV not installed).", "err")
    elif t == "follow_z":
        if m.get("preset") in FOLLOW_PRESETS:
            S.follow_nudge = None; set_follow_hover(FOLLOW_PRESETS[m["preset"]])
            log(f"Follow height: {m['preset']} ({follow_hover():.0f} mm)", "info")
        elif int(m.get("dir", 0)):
            S.follow_nudge = (1 if int(m["dir"]) > 0 else -1, time.time() + 0.4)
        elif S.follow_nudge:
            S.follow_nudge = (S.follow_nudge[0], 0.0)    # released: the next tick saves and logs it
    elif t == "cam_click":
        r = V.click_at(float(m["u"]), float(m["v"]))
        if r:
            ok, why = V.pose_health()
            log(f"click -> table X={r['x']:.1f} Y={r['y']:.1f} (table z {r['z']:.1f})"
                + ("" if ok else f"  [UNRELIABLE: {why}]"), "info" if ok else "warn")
        else: log("click ignored: camera pose is not found yet (all 4 markers must be visible).", "warn")
    elif t == "goto_click":
        if V.click is None: log("Click a point on the video first.", "warn")
        else:
            # Deliberately only a warning: driving to where the software thinks a point is
            # is how you diagnose a bad pose. The descending, gripper-closing pick sequence
            # is the dangerous one, and start_pick refuses outright.
            ok, why = V.pose_health()
            if not ok: log(f"heads up: {why} - the arm is going where the software THINKS you "
                           "clicked, which may not be where you clicked.", "warn")
            x, y = V.click[0], V.click[1]; tz = V.table_z(x, y)
            if S.held and m.get("mode") == "hover": start_seq(carry_seq(x, y, tz + V.s["hover"]), "a carry")
            else:
                z = tz + V.s["hover"] if m.get("mode") == "hover" else max(V.s["z_floor"], tz + V.s["z_grasp_offset"])
                move_tip(x, y, z, pitch=V.s["pick_pitch"], who="go to click (" + str(m.get("mode")) + ")")
    elif t == "pick_click":
        if V.click is None: log("Click a point on the video first.", "warn")
        else: start_pick(V.click[0], V.click[1], None)
    elif t == "pick_detected":
        b = V.best_target()
        if not b: log("Nothing to pick: no object within reach has been seen steadily. Is Detect on and the object "
                      "in view, clear of the arm?", "warn")
        else:
            log(f"picking {b['name']} ({b['conf']:.2f}) at ({b['x']:.1f}, {b['y']:.1f})")
            start_pick(b["x"], b["y"], b["closing"], b["name"])
    elif t == "put_down": start_seq(place_seq(bool(m.get("back"))), "putting it back" if m.get("back") else "putting it down")
    elif t == "vset": V.set_setting(m["key"], m.get("value"))
    elif t == "cam_auto": V.start_auto_expose()
    elif t == "detect":
        V.detect_on = bool(m["on"])
        if m.get("prompt", "").strip():
            V.prompts = [p.strip() for p in m["prompt"].split(",") if p.strip()]; log("detect prompts: " + ", ".join(V.prompts))
    elif t == "pose_lock":
        V.pose_locked = bool(m["on"] and V.rvec is not None)
        if not V.pose_locked: V.hist.clear()
        log("Camera pose " + ("LOCKED (frozen)" if V.pose_locked else "live (re-solved every frame)"))
    elif t == "marker_record": record_marker(int(m["id"]))
    elif t == "marker_apply":
        ok, info = V.apply_touched(); log(("Markers updated. " if ok else "") + info, "ok" if ok else "err")
    elif t == "marker_tape":
        out, info = V.markers_from_tape(apply=True)
        if out is None:
            log(f"Rebuild from tape failed: {info}", "err")
        else:
            log(f"Markers rebuilt from the tape: {info}", "ok")
            log("the model now has the measured SHAPE; its placement still comes from the arm, "
                "so a residual here means forward kinematics needs re-measuring", "info")
    elif t == "marker_reset": V.reset_markers(); log("Markers reset to the old hand-measured defaults.", "warn")
    elif t == "roll_zero":
        V.roll["zero"] = round(S.cur[4], 1); V.save(); log(f"Roll zero set: servo {V.roll['zero']} = jaws close along the arm")
    elif t == "roll_flip":
        V.roll["sign"] *= -1; V.save(); log(f"Roll direction: servo up turns the jaws {'CCW' if V.roll['sign'] > 0 else 'CW'} seen from above")
    elif t == "jaws":
        r = world_to_servo_roll(float(m["angle"]), tip_azimuth()); S.tgt[4] = r
        log(f"jaws -> close along {float(m['angle']):.0f} deg (table), arm azimuth {tip_azimuth():.0f} -> roll servo {r:.0f}")
    else:
        # usually a page newer than this server: restart server.py after pulling UI changes
        log(f"unknown message type {t!r} - is server.py older than the page? restart it", "warn")

# ---------------- voice ----------------
# hearing.py turns speech into a command id; this is where a command becomes arm messages. Voice is
# one more client of handle(), so Live, the pose check, pick refusal and follow's allowlist apply to
# it exactly as to a button. Commands need a page open somewhere, the same presence check follow has.
VOICE_MSGS = ("voice_set", "voice_ptt", "voice_train", "voice_mics")
VOICE_PATH = HERE / "voice.json"
HEAR = None                              # hearing.Hearing, or None when hearing.py could not load
LIFE = None                              # life.Life (his mood, and his own moves), or None when life.py could not load
LIFE_PATH = HERE / "life_state.json"
LOOP = None                              # the server's event loop: spoken commands are handed over to it
VOICEQ = collections.deque(maxlen=30)    # recent voice events, replayed to a freshly opened page
_VOICE_BG = set()                        # running voice_event tasks (asyncio keeps only weak references)

class _VoiceClient:                      # what handle() gets as its `ws` for a spoken command
    async def send_json(self, msg): pass
VOICE = _VoiceClient()

def voice_mode_text():
    return {"off": "off", "ptt": "push to talk (hold the button, or V on a keyboard)",
            "wake": f'listening for "{HEAR.s["wake_word"].title()}"'}[HEAR.s["mode"]]

def voice_save(s):
    # called from the hearing threads too (calibration results), while the tab may change a setting
    try: VOICE_PATH.write_text(json.dumps(dict(s), indent=2) + "\n")
    except (OSError, RuntimeError, ValueError) as e: log(f"Voice: could not save voice.json: {e}", "err")

def voice_boot():
    """Make the Hearing object (cheap: nothing heavy loads until voice is on), and start it when
    voice.json says it was on."""
    global HEAR, LOOP, LIFE, APPY_ON_PRESENCE, APPY_ON_UNMATCHED
    LOOP = asyncio.get_running_loop()
    if life is not None and LIFE is None:       # built even when hearing can't load: the mood is not about the microphone
        try:
            LIFE = life.Life()
            try: LIFE.mood.load(json.loads(LIFE_PATH.read_text()))
            except (OSError, ValueError): pass
        except Exception as e: LIFE = None; print("Life disabled:", e)
    if LIFE is not None:        # where Tudor is, and what Appy says of him, reach his life (Parts B, C)
        APPY_ON_PRESENCE, APPY_ON_UNMATCHED = life_presence, life_appy_said
    try:
        from hearing import Hearing
        try: s = json.loads(VOICE_PATH.read_text())
        except (OSError, ValueError): s = {}
        HEAR = Hearing(s, log, voice_from_thread, voice_save, arm_tone=arm_play, leaves=voice_leaves, doubled=voice_doubled); HEAR.apply()
        if HEAR.s["mode"] != "off": log(f"Voice: {voice_mode_text()} (as it was left)")
    except Exception as e:
        HEAR = None; print("Voice disabled:", e)

def voice_from_thread(ev):
    """Hearing's callback, from its recognise thread: run voice_event on the server's loop."""
    def go():
        task = asyncio.ensure_future(voice_event(ev)); _VOICE_BG.add(task); task.add_done_callback(_VOICE_BG.discard)
    if LOOP is not None: LOOP.call_soon_threadsafe(go)

def voice_leaves(ev):
    """Whether what his own ear heard is left to Appy's (Hearing asks before it chimes, voice_event before it acts)."""
    return appy_link.ear_decision(ev, APPY.mode, APPY.routing(), APPY.ear) == "ignore"

def voice_doubled(ev):
    """Whether Appy's ear just made him do something: his name, or a phrase he doesn't know, is then that same line."""
    return APPY.alive() and APPY.other_did("dummy")

def voice_status():
    vs = HEAR.status(); vs["gesture"] = {"on": bool(S.gesture), "last": S.gesture_last}
    a = S.voice_ask
    vs["ask"] = {"what": a["what"], "left": round(max(0.0, a["until"] - time.time()), 1)} if a else None
    vs["life"] = None
    vs["debug"] = {"timing": S.debug_timing}
    if LIFE is not None:        # his mood, for the Personality page; why = what keeps him still ('' = he may move)
        try:
            vs["life"] = LIFE.snapshot(life_ctx(S.life_why)); vs["life"]["events"] = vs["life"]["events"][:5]; vs["life"]["why"] = S.life_why
            vs["life"]["appy"] = vs["life"]["appy"][:6]                     # the Appy page's log
            sp = S.cfg.get("spots"); vs["life"]["place"] = life_place()      # where Tudor is; the spots saved (their names)
            vs["life"]["spots"] = sorted(n for n in SPOTS if isinstance(sp, dict) and n in sp)
        except Exception as e: log(f"Life: status failed ({type(e).__name__}: {e})", "warn")
    return vs

def voice_replay():
    if HEAR is None: return []
    return [voice_status(), {"type": "voice_catalog", "groups": HEAR.catalog()}] + [{"type": "voice_heard", "ev": e} for e in VOICEQ]

def voice_cancel():
    """Cancel the running voice task (never the caller's own). A move of his own (life_owns()) or a spoken
    rise off the desk (S.rise_task) is held where it is first, here at the caller: nothing of it is left in
    S.tgt to drive on to at the slider's speed once its S.slow is gone. Every caller is safe by default."""
    try: me = asyncio.current_task()
    except RuntimeError: me = None
    t = S.voice_task
    if t and not t.done() and t is not me:
        if t is S.life_task or t is S.rise_task: hold_here()
        t.cancel()

async def voice_msg(t, m):
    if HEAR is None: log("Voice is not available: hearing.py did not load (see the server console).", "err"); return
    if t == "voice_set":
        if (m.get("key") == "mode" and m.get("value") == "off") or (m.get("key") == "dry_run" and m.get("value")):
            voice_cancel()      # "never act" includes a relax that is still folding
        err = HEAR.set(m.get("key"), m.get("value"))
        if err: log(f"Voice: {err}", "err")
        elif m.get("key") == "mode": log(f"Voice: {voice_mode_text()}", "ok" if HEAR.s["mode"] != "off" else "info")
    elif t == "voice_ptt":
        S.voice_ptt = time.time() + 0.4 if m.get("on") else 0.0
        HEAR.ptt(bool(m.get("on")))
    elif t == "voice_train":
        op = m.get("op")
        if op == "start": HEAR.train_start()
        elif op == "cancel": HEAR.train_cancel()
        elif op == "quiet": HEAR.quiet_start()
    elif t == "voice_mics": await asyncio.get_running_loop().run_in_executor(None, HEAR.refresh_mics)

# ---------- spoken commands ----------
# The operator stands in front of the arm, facing it: their left is the robot's right (-Y), toward them is +X.
TOWARD = {"up": (0, 0, 1), "down": (0, 0, -1), "left": (0, -1, 0), "right": (0, 1, 0), "toward": (1, 0, 0), "away": (-1, 0, 0)}
STEP_MM = (10.0, 20.0, 50.0)                 # a bit / plain / a lot; a number is capped at the last
STEP_DEG = {"turn": (5.0, 15.0, 45.0), "tilt": (5.0, 15.0, 45.0), "roll": (10.0, 30.0, 90.0)}
GRIP_S = {"open": (0.4, 1.0, 2.5), "close": (0.4, 1.5, 2.5)}   # seconds of drive, then the brake
SPEEDS = (20.0, 60.0, 120.0, 180.0)          # the speed buttons
STEPS = frozenset(TOWARD) | {"turn_left", "turn_right", "tilt_up", "tilt_down", "roll_left", "roll_right", "open", "close"}
AFTER_STEP = STEPS | {"again", "undo", "stop", "slower", "faster"}   # all the no-name window after a step takes
AGAIN_S = 15.0                               # how long after a step "again" repeats it, and a line without his name counts
ASK_S = 8.0                                  # how long a spoken pick waits over the object for "yes"

def voice_amount(steps, arg, numbers=True):
    """(amount, note) for a step: plain, a bit or a lot, or the number said (cm -> mm), capped."""
    small, plain, most = steps
    if not arg: return plain, ""
    if numbers and arg.get("n") is not None:
        n = arg["n"] * (10.0 if arg.get("unit") == "cm" else 1.0)
        return (most, f" (asked {n:g}: {most:g} is the most per step)") if n > most else (n, "")
    return {"small": small, "big": most}.get(arg.get("size"), plain), ""

async def voice_react(name):
    """A nod or a shake that goes with an answer, when one can run (never in dry run)."""
    if HEAR.s["personality"] and not HEAR.s["dry_run"]: await voice_gesture(name, spoken=True)

async def voice_note(ev, text, ok):
    """A spoken command that finishes later (find, a pick) reports how it went in place of its first result."""
    log(f"Voice: {text}", "ok" if ok else "warn")
    if ev is None: return
    ev["result"], ev["ok"] = text, ok
    await broadcast({"type": "voice_heard", "ev": ev})

def voice_answer(yes):
    """Yes or no to a pick waiting over its object."""
    a = S.voice_ask
    if a is None or a["fut"].done(): return "nothing to confirm", False
    a["fut"].set_result(yes)
    return ("picking it up" if yes else "not picking it up"), True

async def voice_ask(what):
    """Wait ASK_S for a spoken yes: True for yes; False for no, silence, or anything else said meanwhile.
    "Yes", "no" and "stop" need no name while it waits."""
    secs = ASK_S; fut = asyncio.get_running_loop().create_future()
    S.voice_ask = {"what": what, "until": time.time() + secs, "fut": fut}
    HEAR.keep_awake(secs, {"confirm", "cancel", "stop"}); HEAR.sound("ask")
    try: return await asyncio.wait_for(fut, secs)
    except asyncio.TimeoutError: return False
    finally:
        if S.voice_ask and S.voice_ask["fut"] is fut: S.voice_ask = None; HEAR.keep_awake(0)

async def voice_sight(obj, secs=8.0):
    """The detection to act on, once it has been seen in 3 frames running (and is `obj`, if named), or None."""
    t0 = time.time()
    while time.time() - t0 < secs:
        b = V.best_target() if V is not None else None
        if b and (obj is None or b["name"] == obj): return b       # the target has been seen steadily already
        await asyncio.sleep(0.1)
    return None

def voice_snapshot(): S.voice_undo.append(list(S.tgt[:5]))

async def v_follow(cmd, say, arg, ev):
    if S.follow: return "already following", True
    why = follow_on()
    return ("following your finger", True) if S.follow else (f"refused: {why}", False)

async def v_pose_cmd(cmd, say, arg, ev):
    if cmd == "relax":
        S.voice_task = asyncio.create_task(voice_relax(appy=bool(ev and ev.get("source") == "appy")))
        return "parking on the desk, then relaxing", True
    if cmd == "rest": await handle(VOICE, {"type": "rest"}); return "parking on the desk", True
    if cmd == "wake": await handle(VOICE, {"type": "relax", "mask": 0})
    await handle(VOICE, {"type": "home"}); return ("awake: " if cmd == "wake" else "") + "going to the start pose", True

async def v_step(cmd, say, arg, ev):
    """A bounded move of the tool, in the operator's frame. While following, up / down are the hover height."""
    mm, note = voice_amount(STEP_MM, arg)
    if S.follow and cmd in ("up", "down") and V is not None:
        set_follow_hover(follow_hover() + (mm if cmd == "up" else -mm))
        return f"follow height {follow_hover():.0f} mm{note}", True
    if S.limp & 0x0F: return "refused: the arm is relaxed (say wake up first)", False
    follow_off(f'you said "{say}"', "info")
    x, y, z = fk(S.tgt, S.cfg)[0][-1]; d = TOWARD[cmd]
    x, y, z = x + d[0] * mm, y + d[1] * mm, z + d[2] * mm
    p = aim(x, y, z)            # hitting the point matters more than holding the wrist angle, as in follow
    voice_snapshot()
    if p is None or not move_tip(x, y, z, lock=True, pitch=p, who=f"voice: {say}", strict=True):
        S.voice_undo.pop(); await voice_react("shake")
        return f"can't go {say} {mm:g} mm from here (reach or a joint limit)", False
    return f"moved {say} {mm:g} mm{note}", True

async def v_turn(cmd, say, arg, ev):
    if S.limp & 0x0F: return "refused: the arm is relaxed (say wake up first)", False
    deg, note = voice_amount(STEP_DEG["turn"], arg)
    J = S.cfg["joints"][0]
    v = S.tgt[0] + J["sign"] * (-deg if cmd == "turn_left" else deg) / (J.get("gain", 1.0) or 1.0)   # your left: -yaw
    if not min(J["min"], J["max"]) <= v <= max(J["min"], J["max"]):
        await voice_react("shake"); return f"can't {say} {deg:g}\u00b0: the base limit", False
    voice_snapshot(); S.tgt[0] = v
    return f"turned {say[5:]} {deg:g}\u00b0{note}", True

async def v_tilt(cmd, say, arg, ev):
    if S.limp & 0x0F: return "refused: the arm is relaxed (say wake up first)", False
    pts, p = fk(S.tgt, S.cfg); x, y, z = pts[-1]
    deg, note = voice_amount(STEP_DEG["tilt"], arg)
    q = -90.0 if cmd == "point_down" else p + (deg if cmd == "tilt_up" else -deg)
    voice_snapshot()
    if not move_tip(x, y, z, lock=True, pitch=q, who=f"voice: {say}", strict=True):
        S.voice_undo.pop(); await voice_react("shake")
        return f"can't {say} here (reach or a joint limit)", False
    return ("pointing straight down" if cmd == "point_down" else f"tilted {say[5:]} {deg:g}\u00b0{note}"), True

async def v_roll(cmd, say, arg, ev):
    """Wrist roll as the operator sees it: a positive roll tips the top of the tool toward +Y (tool_offset),
    which is their right."""
    if S.limp & 0x0F: return "refused: the arm is relaxed (say wake up first)", False
    J = S.cfg["joints"][4]; deg, note = voice_amount(STEP_DEG["roll"], arg)
    v = J["zero"] if cmd == "roll_center" else S.tgt[4] + J["sign"] * (-deg if cmd == "roll_left" else deg) / (J.get("gain", 1.0) or 1.0)
    if not min(J["min"], J["max"]) <= v <= max(J["min"], J["max"]):
        await voice_react("shake"); return f"can't {say} {deg:g}\u00b0: the roll limit", False
    voice_snapshot(); S.tgt[4] = v
    return ("wrist straight" if cmd == "roll_center" else f"rolled {say[5:]} {deg:g}\u00b0{note}"), True

async def v_grip(cmd, say, arg, ev):
    secs, _ = voice_amount(GRIP_S[cmd], arg, numbers=False)
    S.voice_task = asyncio.create_task(voice_grip(cmd == "open", secs))
    return f"{'opening' if cmd == 'open' else 'closing'} for {secs:g} s", True

async def voice_grip(opening, secs):
    """One timed pulse of the 360 gripper, then the brake: STOP, another command or the end of it."""
    s = V.s if V is not None else {}
    try:
        if S.limp & 0x20: S.tgt[5] = S.cur[5] = 90.0     # braked first: relaxed mid-drive, it must not wake up driving
        grip_now(s.get("grip_open", 130.0) if opening else s.get("grip_close", 50.0))
        if opening: S.held = None
        await asyncio.sleep(secs)
    finally:
        S.tgt[5] = S.cur[5] = 90.0

async def v_undo(cmd, say, arg, ev):
    if not S.voice_undo: return "nothing to undo", False
    if S.limp & 0x0F: return "refused: the arm is relaxed (say wake up first)", False
    S.tgt[:5] = S.voice_undo.pop(); S.tool = tool_from_tgt()
    return "back to where it was", True

def step_recent():
    """Whether a spoken step (or an "again") was done within AGAIN_S."""
    return bool(S.voice_again) and time.monotonic() - S.voice_again_at <= AGAIN_S

async def v_again(cmd, say, arg, ev):
    if not step_recent(): return "nothing to repeat", False
    from hearing import SAY
    c, a = S.voice_again
    return await voice_act(c, SAY.get(c, c), a, ev)

async def v_pick(cmd, say, arg, ev):
    """Pick (and with bring, hand over) the named object, or whatever Detect sees now."""
    if V is None: return "refused: picking needs the camera", False
    if S.held: return f"refused: already holding {S.held['name'] or 'something'} (put it down first)", False
    ok, why = V.pose_health()
    if not ok: return f"refused: {why}", False
    obj = (arg or {}).get("obj")
    if obj: await handle(VOICE, {"type": "detect", "on": True, "prompt": obj})
    elif not V.detect_on: return "refused: Detect is off (say pick up the ... and a name)", False
    S.voice_task = asyncio.create_task(voice_pick(obj, cmd == "bring", ev))
    return f"looking for {obj or 'it'}", True

async def voice_pick(obj, bring, ev):
    b = await voice_sight(obj)
    if not b: await voice_note(ev, f"no {obj or 'object'} in sight", False); await voice_react("shake"); return
    what = f"{b['name']} {b['conf']:.2f} at ({b['x']:.0f}, {b['y']:.0f})"
    if HEAR.s["pick_confirm"] and not (ev and ev.get("source") == "appy"):    # Tudor asking Appy was the yes
        s = V.s; z = V.table_z(b["x"], b["y"]) + s["hover"]
        p = aim(b["x"], b["y"], z, s["pick_pitch"])
        if p is None or not move_tip(b["x"], b["y"], z, lock=True, pitch=p, who="voice: over it", strict=True):
            await voice_note(ev, f"{what}: can't hover over it exactly", False); await voice_react("shake"); return
        if not await settle(): await voice_note(ev, f"{what}: stopped before it got there", False); return
        await voice_note(ev, f"{what}: say yes to pick it up", True)
        if not await voice_ask(f"pick up {b['name']}"): await voice_note(ev, f"{what}: not picked", False); return
    if start_pick(b["x"], b["y"], b["closing"], b["name"], bring):
        await voice_note(ev, f"picking up {what}" + (", then bringing it over" if bring else ""), True)
    else: await voice_note(ev, f"{what}: the pick was refused (see the log)", False)

async def v_find(cmd, say, arg, ev):
    if V is None: return "refused: no camera", False
    obj = (arg or {}).get("obj")
    if obj: await handle(VOICE, {"type": "detect", "on": True, "prompt": obj})
    elif not V.detect_on: return "Detect is off (say find the ... and a name)", False
    task = asyncio.create_task(voice_find(obj, ev, HEAR.gen)); _VOICE_BG.add(task); task.add_done_callback(_VOICE_BG.discard)
    return f"looking for {obj or 'it'}", True

async def voice_find(obj, ev, gen):
    """Not the voice task: looking doesn't stop anything. The answer is a nod or a shake, unless STOP came first."""
    b = await voice_sight(obj)
    if gen != HEAR.gen: return
    if b: await voice_note(ev, f"found {b['name']} {b['conf']:.2f} at ({b['x']:.0f}, {b['y']:.0f})", True); await voice_react("nod")
    else: await voice_note(ev, f"no {obj or 'object'} in sight", False); await voice_react("shake")

async def v_seq(cmd, say, arg, ev):
    if cmd == "handover": return ("bringing it over", True) if start_seq(handover_seq(), "a hand-over") else ("busy", False)
    if V is None: return "refused: putting it down needs the camera (the table height)", False
    if cmd == "put_back" and not S.held: return "nothing to put back", False
    back = cmd == "put_back"
    ok = start_seq(place_seq(back), "putting it back" if back else "putting it down")
    return ("putting it back" if back else "putting it down", True) if ok else ("busy", False)

async def v_speed(cmd, say, arg, ev):
    v = {"full_speed": SPEEDS[-1], "normal_speed": 60.0}.get(cmd)
    if v is None and cmd == "faster": v = next((s for s in SPEEDS if s > S.speed + 0.5), SPEEDS[-1])
    if v is None: v = next((s for s in reversed(SPEEDS) if s < S.speed - 0.5), SPEEDS[0])
    await handle(VOICE, {"type": "speed", "dps": v})
    return f"speed {v:.0f}", True

async def v_camera(cmd, say, arg, ev):
    if V is None: return "refused: no camera", False
    if cmd == "detect_off": await handle(VOICE, {"type": "detect", "on": False}); return "Detect off", True
    preset = {"hover_low": "low", "hover_high": "high", "hover_normal": "hover"}[cmd]
    await handle(VOICE, {"type": "follow_z", "preset": preset})
    return f"follow height {preset} ({follow_hover():.0f} mm)", True

async def v_question(cmd, say, arg, ev):
    """The read-only ones: they answer in the Heard list, with a nod or a shake where it's a yes or a no."""
    if cmd == "where":
        t = tool_state()
        return (f"tool at ({t['x']:.0f}, {t['y']:.0f}, {t['z']:.0f}) mm, pitch {t['pitch']:.0f}\u00b0, roll {t['roll']:.0f}"
                f" \u00b7 Live {'on' if S.live else 'off'} \u00b7 speed {S.speed:.0f} \u00b7 follow {'on' if S.follow else 'off'}"
                + (f" \u00b7 holding {S.held['name'] or 'something'}" if S.held else "")), True
    if cmd == "help": return "every command is on Voice > Commands", True
    if V is None: return "no camera", False
    if cmd == "pose_ok":
        ok, why = V.pose_health(); await voice_react("nod" if ok else "shake")
        return ("the camera pose is OK" if ok else f"the camera pose is not OK: {why}"), ok
    names = [f"{d['name']} {d['conf']:.2f}" for d in V.dets[:5]] if V.detect_on else []
    await voice_react("nod" if names else "shake")
    return ("sees " + ", ".join(names)) if names else "Detect is off" if not V.detect_on else "nothing detected", bool(names)

async def v_voice(cmd, say, arg, ev):
    if cmd == "listen_off": await voice_msg("voice_set", {"key": "mode", "value": "off"}); return "voice off (the Voice tab turns it on again)", True
    HEAR.set("sounds", cmd == "unmute")
    return ("sounds on" if cmd == "unmute" else "sounds off"), True

# command -> (handler, flags). c: cancels the voice task (a gesture hands back its start pose first),
# p: cancels a running pick or hand-over, L: needs Live, F: ends follow, q: read-only (answers in dry
# run), s: a step (opens the no-name window, "again" repeats it, "undo" takes it back)
VOICE_DO = {"follow": (v_follow, "c"), "home": (v_pose_cmd, "cpLF"), "rest": (v_pose_cmd, "cpLF"),
            "wake": (v_pose_cmd, "cpLF"), "relax": (v_pose_cmd, "cpLF"),
            **{c: (v_step, "cpLs") for c in TOWARD},
            "turn_left": (v_turn, "cpLFs"), "turn_right": (v_turn, "cpLFs"),
            "tilt_up": (v_tilt, "cpLFs"), "tilt_down": (v_tilt, "cpLFs"), "point_down": (v_tilt, "cpLF"),
            "roll_left": (v_roll, "cpLs"), "roll_right": (v_roll, "cpLs"), "roll_center": (v_roll, "cpL"),
            "open": (v_grip, "cpLs"), "close": (v_grip, "cpLs"), "undo": (v_undo, "cpLF"), "again": (v_again, ""),
            "pick": (v_pick, "cpLF"), "bring": (v_pick, "cpLF"), "handover": (v_seq, "cpLF"),
            "put_down": (v_seq, "cpLF"), "put_back": (v_seq, "cpLF"),
            "slower": (v_speed, ""), "faster": (v_speed, ""), "full_speed": (v_speed, ""), "normal_speed": (v_speed, ""),
            "hover_low": (v_camera, ""), "hover_high": (v_camera, ""), "hover_normal": (v_camera, ""),
            "detect_off": (v_camera, ""), "find": (v_find, ""),
            "pose_ok": (v_question, "q"), "what_see": (v_question, "q"), "where": (v_question, "q"), "help": (v_question, "q"),
            "listen_off": (v_voice, "q"), "mute": (v_voice, "q"), "unmute": (v_voice, "q")}

async def voice_act(cmd, say, arg=None, ev=None):
    """Do a spoken command. Returns (what happened, ok). ev, when given, is the Heard entry a command
    that finishes later updates."""
    if cmd == "stop":       # stop never moves anything: it works in dry run and with no page open too
        voice_cancel(); await handle(VOICE, {"type": "stop"}); return "stopped", True
    if cmd in ("confirm", "cancel"): return voice_answer(cmd == "confirm")
    own = ev is not None and ev.get("intent") == "appy_own" and (cmd in GESTURE_FOR or cmd == "trick")
    if own and not HEAR.s["dry_run"]:   # Appy's own idea: only while life runs, as his own moves; checked before
        why = appy_own_gate(time.time())    # the "no" below, so it never answers Tudor's yes
        if why:
            if LIFE is not None:            # for the page's Appy log: his order, and what held him
                g = LIFE.mood.grudge_now(); LIFE.note_appy("appy_own", ev.get("text", ""), None, [why], g, g)
            S.gesture_last = f"didn't move: {why}"; return S.gesture_last, False
    if S.voice_ask: voice_answer(False)          # anything else said while a pick waits for yes is a no
    fn, flags = VOICE_DO.get(cmd, (None, ""))
    if HEAR.s["dry_run"] and "q" not in flags: return "dry run, not acted on", True
    if not S.clients: return "refused: no page is open", False
    # a reaction cancels what is running only if it will really move, and never a relax fold
    if cmd in GESTURE_FOR or cmd == "trick":
        if LIFE is None:
            return await voice_gesture(GESTURE_FOR.get(cmd) or random.choice(("nod", "shake", "wave", "bow", "dance")), spoken=True)
        before = S.voice_task
        r = await life_react(cmd, intent=ev.get("intent") if ev else None, text=ev.get("text", "") if ev else "")
        t = S.voice_task
        if own and r[1] and t is not before and t is not None and not t.done():
            S.life_task = t; S.life_move = True     # watched as his own: life_tick stops it if life goes off
        return r
    if fn is not None and LIFE is not None: LIFE.touch()   # any real command is company
    if fn is None: return f"unknown command {cmd!r}", False
    # refused rather than queued: with Live off the target would wait, and the arm would jump when Live goes on
    if "L" in flags and not S.live: return "refused: Live is off", False
    if "c" in flags:
        home = list(S.gesture_home) if S.gesture and S.gesture_home else None
        voice_cancel()                           # (his own move, or a spoken rise, is held where it is)
        S.life_placed = True                     # where this leaves the arm, a person put it
        if home: S.tgt[:5] = home[:5]            # a gesture cut short: what comes next starts where it began
    if "p" in flags and S.pick_task and not S.pick_task.done():
        S.pick_task.cancel(); await asyncio.wait([S.pick_task], timeout=2.0)
    if "F" in flags: follow_off(f'you said "{say}"', "info")
    r = await fn(cmd, say, arg, ev)
    if r[1] and "s" in flags: S.voice_again, S.voice_again_at = (cmd, arg), time.monotonic()
    if r[1] and cmd in ("point_down", "roll_center"): S.voice_undo_at = time.monotonic()
    return r

async def voice_relax(appy=False):
    """'Dummy, relax': fold to the rest pose and only then go limp, so the arm never drops from mid-air.
    STOP, any manual control or another spoken command cancels it while it folds. appy: Appy asked
    (DUMMY's own voice being off or in dry run doesn't stop it then: Appy isn't his ear)."""
    try:
        arrived = await park() and await still(); rest = rest_servos()[0]
        # Anything can happen during a fold (follow, a reconnect, Live off). Go limp only if the arm
        # is still headed for, and at, exactly the rest pose it was sent to.
        why = ("Live is off" if not S.live else "follow is on" if S.follow
               else "voice was switched off" if not appy and (HEAR.s["dry_run"] or HEAR.s["mode"] == "off")
               else "the target changed" if [round(v, 1) for v in S.tgt[:4]] != rest
               else "it did not reach the rest pose" if not arrived or max(abs(S.tgt[i] - S.cur[i]) for i in range(4)) > 1.0 else "")
        if why:
            log(f"Voice: not relaxing - {why}, so the arm stays engaged", "warn")
            HEAR.sound("no"); return
        await handle(VOICE, {"type": "relax", "mask": 63})
        log("Voice: relaxed in the rest pose" + ("" if S.ser else " (no arm connected, nothing to relax)"), "ok")
    except asyncio.CancelledError:
        log("Voice: relax cancelled while folding - the arm stays engaged", "warn"); raise

def name_busy():
    """Why his name gets no nod now, or '': never over a relax fold or another gesture."""
    return "personality is off" if not HEAR.s["personality"] else "busy" if S.voice_task and not S.voice_task.done() else ""

async def name_reaction(ev):
    """A bare "Dummy" gets a nod; a short phrase after it that isn't a command, a puzzled head tilt.
    From his own ear (Hearing already chimed) or Appy's; nothing if the other ear just made him act or react:
    that was this line, maybe written differently."""
    g = "nod" if ev["kind"] == "wake" else "huh"; ear = "appy" if ev.get("source") == "appy" else "dummy"
    if APPY.alive():
        if APPY.other_did(ear, take=True): return "already done: both ears heard it", ear == "dummy"
        APPY.duplicate(g, None, ear)        # (never one here: this notes it for the other ear)
    why = name_busy()
    if why: return f"didn't {gestures.VERB[g]}: {why}", False
    if HEAR.s["dry_run"]: return f"dry run: would {gestures.VERB[g]}", True
    if not S.clients: return "no page is open", False
    return await (life_react("wake" if g == "nod" else g) if LIFE is not None else voice_gesture(g))

async def voice_event(ev):
    if ev.get("cmd") != "stop" and ev.get("source") != "ptt" and APPY.alive() and APPY.echo():
        # Appy is talking ("Dummy, put it down" in his reply): his voice, not an order. A stop still acts.
        ev["result"], ev["ok"] = "dropped: Appy was talking (his voice, not Tudor's)", False
        VOICEQ.append(ev); await broadcast({"type": "voice_heard", "ev": ev}); return
    if voice_leaves(ev):        # Appy's mic array hears the room and sends him what is his: this ear only stops
        ev["result"], ev["ok"], ev["left"] = "left to Appy's ear", True, True      # (left: for the page's line)
        VOICEQ.append(ev); await broadcast({"type": "voice_heard", "ev": ev}); return
    if appy_link.ear_decision(ev, APPY.mode, APPY.routing()) == "forward":
        # Appy routes what is said in the lab (banter), or it wasn't for DUMMY (focus): Appy decides
        APPY.push("heard", text=ev.get("text", ""), heard_id=ev.get("id"), source=ev.get("source", "vad"))
        if LIFE is not None and ev.get("kind") == "command" and ev.get("cmd") in life.FEEDS and life_feeds(ev["cmd"], "ear"):
            # "good boy" said in the lab lifts his mood whether or not Appy relays it (once: life_feeds)
            LIFE.mood.feed(life.FEEDS[ev["cmd"]]); life_save()
        ev["result"], ev["ok"] = "passed to Appy", True
        log(f'Voice: "{ev.get("text", "")}" -> passed to Appy')
        VOICEQ.append(ev); await broadcast({"type": "voice_heard", "ev": ev}); return
    if ev.get("cmd") == "stop":
        APPY.note("stopped", "dummy")
        now = time.time()                       # Appy may not have heard it, and still have a request from before it
        APPY.push("stopped", by="dummy", ago=round(max(0.0, now - ev.get("began", now)), 2))
    if ev.get("kind") == "command" and ev.get("cmd") != "stop" and APPY.alive() \
            and APPY.duplicate(ev["cmd"], ev.get("arg"), "dummy"):
        ev["result"], ev["ok"] = "already done: Appy's mic heard it too", True
        VOICEQ.append(ev); await broadcast({"type": "voice_heard", "ev": ev}); return
    if ev.get("kind") == "command":
        if ev["cmd"] != "stop" and ev.get("gen") != HEAR.gen:   # STOP or a voice change since it was transcribed
            ev["result"], ev["ok"] = "dropped: STOP or a voice change came first", False
        else:
            ev["result"], ev["ok"] = await voice_act(ev["cmd"], ev["say"], ev.get("arg"), ev)
            # a reaction makes its own sound whether or not the arm could move with it
            snd = REACTION_SOUND.get(ev["cmd"]) if HEAR.s["personality"] else None
            if snd and LIFE is not None and life_mode() != "off":      # his mood is in the beep
                q = life_quiet(); HEAR.sound(snd, LIFE.mood.pitch(q), LIFE.mood.tempo_mult(q))
            else: HEAR.sound(snd or ("ok" if ev["ok"] else "no"))
            if ev["ok"] and (ev["cmd"] in STEPS or ev["cmd"] == "again") and not HEAR.s["dry_run"]:
                HEAR.keep_awake(HEAR.s["awake_window"], AFTER_STEP)    # "up ... up ... left" without the name each time
        log(f'Voice: "{ev.get("text", "")}" -> {ev["say"]}: {ev["result"]}', "ok" if ev["ok"] else "warn")
    elif ev.get("kind") in ("wake", "unknown") and ev.get("gen") == HEAR.gen and not name_busy() \
            and (ev.get("source") == "vad" if ev.get("kind") == "wake" else (ev.get("wake") or ev.get("source") == "ptt") and ev.get("words", 9) <= 4):
        ev["result"], ev["ok"] = await name_reaction(ev)
    VOICEQ.append(ev)
    await broadcast({"type": "voice_heard", "ev": ev})

# ---------------- personality: nod, shake, dance, wave, bow, huh, sad ----------------
# gestures.py has the choreography; here it meets the arm. A gesture is small, planned from wherever
# the arm is, checked against the joint limits and the table before it moves, and comes back to where
# it started. It runs as S.voice_task, so STOP, manual control, another spoken command, follow
# switching on and voice going off all cancel it, like a spoken relax.
GESTURE_FOR = {"yes": "nod", "no": "shake", "praise": "dance", "dance": "dance", "hello": "wave",   # spoken reaction -> gesture
               "thanks": "bow", "scold": "sad"}                                                       # ("trick": any of them)
REACTION_SOUND = {"yes": "ok", "no": "nope", "praise": "happy", "dance": "happy", "hello": "hello", "thanks": "bow",
                  "scold": "sad", "trick": "happy"}
# A move of his own (life: idle moves, place greetings, his answers to Appy) makes its gesture's sound as it starts
# (life_sound). What he is told already beeps where it is heard (voice_event, appy_say), so only by_life ones do.
LIFE_SOUND = {"wave": "hello", "nod": "ok", "shake": "nope", "dance": "happy", "perk": "perk", "bow": "bow", "sad": "sad",
              "huh": "huh", "mock": "mock", "turn_back": "hmph", "yawn": "yawn", "wake": "perk",
              "glance": "glance", "fidget": "fidget", "breathe": "breathe"}

def life_sound(name):
    """His gesture's sound, pitched and paced by his mood (as the spoken reactions' are). Off with the sounds setting."""
    snd = LIFE_SOUND.get(name)
    if not snd or HEAR is None: return
    if LIFE is None: HEAR.sound(snd); return
    q = life_quiet(); HEAR.sound(snd, LIFE.mood.pitch(q), LIFE.mood.tempo_mult(q))

# ---- life: the mood behind the reactions (life.py) ----
def life_mode():
    """Off without hearing (no Personality page to turn him on or off); a hand-edited bad value is the default."""
    if HEAR is None: return "off"
    m = HEAR.s.get("life_mode", "dozing")
    return m if m in ("off", "dozing", "awake") else "dozing"
def life_setting(key, default, lo, hi):
    """A number from voice.json, which may be edited by hand: anything not a number in lo..hi is the default."""
    v = HEAR.s.get(key, default) if HEAR is not None else default
    try: v = float(v)
    except (TypeError, ValueError): return default
    return v if lo <= v <= hi else default
def life_quiet(): return (int(life_setting("quiet_from", 23, 0, 23)), int(life_setting("quiet_to", 8, 0, 23)))
def life_chatty():
    """The chatty test mode (Voice -> Personality, voice.json "chatty"): only the gap between his own
    moves changes (life.CHATTY_IDLE_S); every gate, the hush and quiet hours stay as they are."""
    return HEAR is not None and HEAR.s.get("chatty") is True

# ---- life: moving on his own ----
# Life (life.py) decides; the server decides whether it may. A move of his own starts only when every gate in
# life_gates() holds, and runs as S.voice_task (so STOP, manual control, another command, follow, voice off, the
# link, the last page going or life going off cancel it). None of it needs the camera: working on or with him,
# Tudor turns life off.
LIFE_HUSH_S = 30.0       # no moves of his own this long after someone used the controls
_LIFE_ERR = ""

def life_hush():
    """A page took the arm over: no moves of his own for LIFE_HUSH_S, and it is company.
    Where it leaves the arm, a person put it: Dozing won't settle from there (life_placed)."""
    S.manual_at = time.time(); S.life_placed = True
    if LIFE is not None: LIFE.touch()

def life_owns():
    """True while the running voice task is a move of his own."""
    t = S.voice_task
    return t is not None and t is S.life_task and not t.done()

def life_pose():
    if S.limp & 0x0F: return "limp"
    if max(abs(a - b) for a, b in zip(S.tgt[:4], rest_servos()[0])) <= 1.0: return "rest"
    if max(abs(a - b) for a, b in zip(S.tgt[:5], perch_servos())) <= 1.0: return "perch"
    return "other"

def life_gates(now):
    """'' when he may start a move of his own, else the first reason he may not."""
    why = gesture_check()      # personality, Live, a pick, a relaxed arm joint
    if why: return why
    if not S.clients: return "no page is open"
    if S.follow: return "follow is on"
    if S.voice_ask: return "waiting for yes"
    if S.held: return "holding something"
    if S.voice_task and not S.voice_task.done(): return "busy"
    if S.creep or max(abs(S.tgt[i] - S.cur[i]) for i in range(5)) > 1.0: return "the arm is moving"
    return life_hushed(now)

def life_hushed(now):
    """The hush after the controls (LIFE_HUSH_S; never in debug "No limits"): its reason, or ''."""
    return "you touched the controls" if now - S.manual_at < LIFE_HUSH_S and not S.debug_timing else ""

def appy_own_gate(now):
    """Why a move of Appy's own idea (appy_own) may not start now, or ''. As with his own moves: only while life
    runs (Tudor turns it off to work on or with him) and not in the hush after the controls. Never while he
    holds something (a dance or a mock opens the gripper), while a pick waits for Tudor's yes (Appy's joke must
    not answer it), from a pose a person put him in (life_placed, off the perch: it stays set), while follow is on
    (Tudor drives him by hand), or down at rest after Tudor told him to rest (his rest wins)."""
    if LIFE is None or life_mode() == "off": return "life is off"
    if S.life_why == "life crashed": return "life crashed"
    if S.follow: return "follow is on"
    if S.held: return "holding something"
    if S.voice_ask: return "waiting for yes"
    pose = life_pose()
    if LIFE.resting(pose): return "resting: you told him to rest"
    if S.life_placed and pose == "other": return "he's been put somewhere by hand"
    return life_hushed(now)

def life_place():
    """Where Tudor is, as Appy last said (POST /appy/presence); "unknown" when it never did or that is stale."""
    body, at = APPY.presence()
    if not body or at is None or APPY.clock() - at > appy_link.PRESENCE_STALE_S: return "unknown"
    return body.get("place") or "unknown"

def life_ctx(why=None):
    """What Life needs to know now: may he move on his own (the gates), where the arm is, where Tudor is, and
    whether Appy's focus mode means calm."""
    if why is None: why = life_gates(time.time())
    return life.Ctx(mode=life_mode(), can_move=not why, pose=life_pose(), quiet=life_quiet(),
                    idle_every=life_setting("idle_every", 120.0, 30.0, 600.0), placed=S.life_placed,
                    chatty=life_chatty(), place=life_place(), calm=APPY.alive() and APPY.mode == "focus",
                    no_gaps=S.debug_timing)

def life_start(b):
    if b.kind != "gesture":     # a pose change of his own (his gestures end where they began)
        S.life_placed = False; S.voice_undo.clear()     # "undo" must not jump back to a pose from before it
    S.voice_task = S.life_task = life_task(life_run(b), b); S.life_move = True

def life_task(coro, b):
    """b's task. One with a report for Appy reports once however it ends (R3): life_seq sends it, but a task
    cancelled before it first ran (a STOP in the same loop turn) never gets there, so its done-callback does."""
    t = asyncio.create_task(coro)
    if b.report: t.add_done_callback(lambda _: life_report(b, False))     # (a no-op once life_seq has reported)
    return t

async def life_run(b):
    """One move of his own, as S.voice_task. A gesture is handed to voice_gesture (its checks, its plan);
    a settle yawns and then parks, engaged; a rise gets up off the desk; "back" eases back to the perch."""
    me = asyncio.current_task()
    try:
        if b.kind == "gesture":
            r, ok = await voice_gesture(b.names[0], size=b.size, tempo=b.tempo, frames=b.frames, by_life=True)
            if ok: S.life_task = S.voice_task              # the gesture runs on as his own
            log(f"Life: {r} ({b.why})", "info" if ok else "warn")
            return
        if b.kind == "seq":
            out = await life_seq(b)
            log(f"Life: {out.text} ({b.why})", "info" if out.ok else "warn")
            if out.ok: await broadcast(S.tool)
            return out
        if b.kind == "settle":
            r, ok = await voice_gesture("yawn", size=b.size, tempo=b.tempo, frames=b.frames, by_life=True)
            if ok:
                g = S.life_task = S.voice_task
                await g                                     # cancelled (STOP, life off, ...): so is this, no park
                if S.voice_task is not g: return            # something else started meanwhile
                S.voice_task = S.life_task = me; S.life_move = True
            ok, what = await park(slow_all=True), "settled down to rest"
            if not ok: hold_here()
        elif b.kind == "rise": ok, what = await rise(), "got up"
        elif b.kind == "back": ok, what = await ease_back(), "went back to the perch"
        else: return
        if ok: log(f"Life: {what} ({b.why})", "info"); await broadcast(S.tool)
        else: log(f"Life: stopped before he {what}", "warn")
    finally:
        if S.voice_task is me: S.life_move = False

def life_report(b, ok):
    """Tell Appy how a behaviour aimed at it went (b.report, from life.py): one "report" event, when it has ended.
    Cut short (STOP, anything that cancelled it), it says so. Only the first call for b sends it."""
    r = b.report
    if not r or b.reported: return
    b.reported = True
    did = r.get("did", "") if ok else f"{r.get('did', '')}, but was stopped partway"
    rally = {k: r[k] for k in ("round", "ended") if k in r}     # an answer to Appy's talk: the exchange's round
    ev = APPY.push("report", did=did, why=r.get("why", ""), at=r.get("at", "appy"),
                   mood=LIFE.mood_brief() if LIFE is not None else None, ok=bool(ok), interrupted=not ok,
                   **({"refused": True} if r.get("refused") else {}), **rally)
    if rally: S.appy_rally = {"seq": ev["seq"], "round": r["round"], "ended": bool(r["ended"]) or not ok, "t": time.time()}

async def life_seq(b):
    """life_seq_steps(b), and then its report for Appy (R3: here, once, however it ends: a cancel in the rise or
    the look arrives as CancelledError, reported and re-raised). A refusal of Appy's order (report "refused")
    that played out is not a success for Appy's job: Outcome("refused: <did>", False) (R2)."""
    try: out = await life_seq_steps(b)
    except asyncio.CancelledError:
        life_report(b, False); raise
    life_report(b, out.ok)
    if out.ok and b.report and b.report.get("refused"): return Outcome(f"refused: {b.report.get('did', '')}", False)
    return out

async def life_seq_steps(b):
    """A "seq": up off the desk first if he is down, the look toward b.spot (turn_back: from the perch, aimed
    away from Appy), then b.names one by one, each jittered on its own; with b.look_last the look comes
    before the last name. He stays facing the spot. Runs as the voice task; as his own move (S.life_task)
    each gesture is his own too, so life going off stops it. Outcome(text, ok), not ok when cut short."""
    me = asyncio.current_task(); mine = S.life_task is me
    done = []
    def short(why): return Outcome(why + (f" (after he {' and '.join(done)})" if done else ""), False)
    def held():                 # between two steps (no move of his own running), what life_tick would stop him for
        why = gesture_check()   # and what cancels any voice task: Live off, a pick, ..., the last page gone (in the
        if why: return why      # gap after a gesture voice_cancel() finds only the finished one to cancel)
        if not S.clients: return "no page is open"
        return life_hushed(time.time()) if mine else ""
    why = gesture_check()
    if why: return Outcome(f"didn't move: {why}", False)
    if life_pose() == "rest" or low_over_rest():
        try: up = await rise()
        except asyncio.CancelledError:      # as turn_to: held unless the target is no longer one of rise()'s
            ups = [wp + [90.0] for wp in rest_approach(rest_servos()[0])] + [perch_servos()]
            if any(max(abs(a - b) for a, b in zip(S.tgt[:5], u)) < 1e-6 for u in ups): hold_here()
            raise
        if not up: return short("stopped getting up")
        done.append("got up")
    turn = "turn_back" in b.names

    async def face():
        if turn:                                # turn_back swings from the perch
            if life_pose() == "perch": return ""
            dest, what = perch_servos(), ""
        elif not b.spot: return ""
        else: dest, what = spot_servos(b.spot, b.away), f"looked {'away from' if b.away else 'toward'} {SPOT_WORDS.get(b.spot, b.spot)}"
        if dest is None or not look_clear(dest):
            log(f"Life: skipped {'turning back to the perch' if turn else f'the look toward {b.spot!r}'}"
                " (not saved, past a joint limit, or too near the table)", "info")
            return ""
        why = held()
        if why: return why
        if not await (turn_to(dest) if turn else look(b.spot, b.away)): return "stopped while turning"
        if what: done.append(what)
        return ""

    rng = LIFE.rng if LIFE is not None else random
    async def gesture(name):
        why = held()
        if why: return why
        frames = gestures.vary((name,), rng)
        if name == "turn_back": frames = gestures.facing(frames, away_sign())
        r, ok = await voice_gesture(name, size=b.size, tempo=b.tempo, frames=frames, by_life=mine)
        if not ok: return r
        g = S.voice_task
        if mine: S.life_task = g                # the gesture runs as his own: life going off stops it
        await asyncio.wait([g])
        if g.cancelled() or not S.live or S.gesture_last.startswith("stopped"): return f"stopped while trying to {gestures.VERB[name]}"
        if S.voice_task is not g: return "something else started"
        S.voice_task = me
        if mine: S.life_task = me; S.life_move = True
        done.append(gestures.DONE[name])
        return ""

    names = list(b.names); last = names.pop() if b.look_last and names else None
    for step in ([] if b.look_last else [face]) + [lambda n=n: gesture(n) for n in names] \
            + ([face] if b.look_last else []) + ([lambda: gesture(last)] if last else []):
        why = await step()
        if why: return short(why)
    if mine: S.life_placed = False              # a pose he got to himself
    return Outcome(b.report["did"] if b.report and b.report.get("did") else " and ".join(done) or "kept still", True)

def life_tick(now):
    """Every 10th control-loop tick: the gates, and Life's next move."""
    mode = life_mode()
    if life_owns() and (mode == "off" or gesture_check()):    # life or personality off, Live off, limp, a pick
        voice_cancel()
        log(f"Life: stopped ({'life is off' if mode == 'off' else gesture_check()})", "warn")
    S.life_move = life_owns()
    why = "life is off" if mode == "off" else life_gates(now)
    S.life_why = why
    if HEAR is not None and HEAR.s["dry_run"]:
        LIFE.drop_place()           # dry run: nothing Appy causes moves him, no place reaction either (idle moves go on)
    greeted = LIFE.mood.greeted
    b = LIFE.step(life_ctx(why))
    if LIFE.mood.greeted != greeted: life_save()       # a place greeting: a restart the same day won't greet again
    if b is not None and not why: life_start(b)

def life_tick_safe(now):
    global _LIFE_ERR
    try: life_tick(now)
    except Exception as e:
        if life_owns(): voice_cancel()      # never a move of his own unchecked (held where it is)
        S.life_why = "life crashed"
        msg = f"{type(e).__name__}: {e}"
        if msg != _LIFE_ERR: _LIFE_ERR = msg; log(f"Life crashed: {msg} (no moves of his own)", "err")

def life_save():
    """Write the mood down (atomically). Called after a reaction changed it, never per tick."""
    if LIFE is None: return
    tmp = LIFE_PATH.with_suffix(".tmp")
    try: tmp.write_text(json.dumps(LIFE.mood.dump())); os.replace(tmp, LIFE_PATH)
    except (OSError, ValueError) as e: log(f"Life: could not save the mood: {e}", "err")

FED_PAIR_S = 30.0       # Appy's relay of what DUMMY's ear heard comes after a model turn (or before the ear)

def life_feeds(cmd, by):
    """Whether this hearing of cmd feeds the mood: by "ear" (DUMMY's own, passed to Appy in banter) or "relay" (Appy's
    tudor_asked). One "good boy" heard by both counts once, in either order: a hearing that feeds leaves a stamp,
    and the other's hearing within FED_PAIR_S uses one up and feeds nothing. Paired one to one, so the hearings
    count, not the window: "good boy" said twice and heard by both ears is two lifts, however close together."""
    now = time.time(); other = "relay" if by == "ear" else "ear"
    for k in ((by, cmd), (other, cmd)):
        S.life_fed[k] = [t for t in S.life_fed.get(k, ()) if now - t <= FED_PAIR_S]
    if S.life_fed[(other, cmd)]:
        S.life_fed[(other, cmd)].pop(0); return False
    S.life_fed[(by, cmd)].append(now); return True

async def life_react(reaction, intent=None, text=""):
    """A spoken reaction through Life: it feeds the mood and picks the variant, size and tempo. Down at
    the rest pose, or low over it where a STOP left a rise or settle (life on), he gets up first. intent: Appy's,
    when Appy sent it (None: his own ear). Appy relaying what DUMMY's ear already fed the mood with (in banter)
    doesn't feed it again (life_feeds); Appy's own order may come back as a "seq" with attitude."""
    feed = life_feeds(reaction, "relay") if intent == "tudor_asked" and reaction in life.FEEDS else True
    b = LIFE.react(reaction, life_ctx(), intent=intent or "tudor_asked", feed=feed, text=text); life_save()
    S.life_placed = False               # spoken to: Dozing may settle again later, wherever he is
    if b.kind == "seq": return life_answer(b)
    if life_mode() != "off" and (life_pose() == "rest" or low_over_rest()): return life_rise_and(b)
    return await voice_gesture(b.names[0], spoken=True, size=b.size, tempo=b.tempo, frames=b.frames)

def life_answer(b):
    """Appy's own order answered with attitude (Life.react's "seq"): life_seq as the voice task, so appy_watch
    reports its Outcome (voice_act then has life_tick watch it for hands, as his own moves). Checked first, as
    voice_gesture checks: never over a relax fold or another gesture, never while the arm is still moving; his own
    move gives way (held where it is)."""
    def no(text): S.gesture_last = text; return text, False
    why = gesture_check()
    if why: return no(f"didn't answer: {why}")
    mine = life_owns()
    if S.voice_task and not S.voice_task.done() and not mine: return no("didn't answer: busy")
    if not mine and max(abs(S.tgt[i] - S.cur[i]) for i in range(5)) > 1.0: return no("didn't answer: the arm is still moving")
    voice_cancel()                      # (his own move is held where it is)
    S.voice_undo.clear()                # "undo" must not jump back to a pose from before the look
    S.voice_task = life_task(life_seq(b), b)
    S.gesture_last = "answering Appy"
    return S.gesture_last, True

async def life_presence(body):
    """APPY_ON_PRESENCE: where Tudor is reaches Life, which keeps a place event for its next step (life_tick)."""
    if LIFE is not None: LIFE.presence(body)

RALLY_REPLY_S = 45.0     # Appy's reply_to counts as the same exchange this long after his report

def rally_round(reply_to):
    """The round this line from Appy is: the next one when it answers his latest report (reply_to = its seq), soon
    enough and not ended; else 1, a fresh line (its gap applies). An old reply_to, a wrong one or none: fresh."""
    r = S.appy_rally
    if r is None or reply_to != r["seq"] or r["ended"] or time.time() - r["t"] > RALLY_REPLY_S: return 1
    return r["round"] + 1

async def life_appy_said(text, intent, m):
    """APPY_ON_UNMATCHED: Appy's dig, praise or line about him (never an order, whatever it says). Life decides the
    answer; it moves only as a move of his own, through life_gates(): with a gate closed it is dropped, not queued."""
    if LIFE is None or intent not in APPY_TALK_INTENTS: return None
    why = "life crashed" if S.life_why == "life crashed" else life_gates(time.time())   # no move of his own then
    b = LIFE.appy(intent, life_ctx(why), round=rally_round(m.get("reply_to")), text=text, gate=why); life_save()   # the mood hears it, dry run or not
    if HEAR is not None and HEAR.s["dry_run"]:               # Tudor testing the link: nothing moves, as for orders
        if LIFE.appy_log: LIFE.appy_log[-1]["why"].append("dry run: nothing moved")
        log(f'Appy ({intent}): "{text}" -> not done: dry run')
        return "not done: DUMMY's voice is in dry run (his voice settings)", False
    if b is not None and not why:
        life_start(b)
        r = b.report["did"] if b.report else b.why
    else:                                                   # why he only noted it (the gate, a gap, focus...)
        e = LIFE.appy_log[-1] if LIFE.appy_log else {}
        held = f", didn't answer: {e['why'][0]}" if e.get("did") is None and e.get("why") else ""
        r = f"noted (grudge now {LIFE.mood.grudge_now():.2f}){held}"
    rr = b.report if b is not None and not why and b.report else {}
    tag = f" [rally round {rr['round']}{', he ends it' if rr.get('ended') else ''}]" if rr.get("round", 1) > 1 else ""
    log(f'Appy ({intent}): "{text}" -> {r}{tag}')
    return r, True

def life_rise_and(b):
    """Start rise() and then the reaction, as one S.voice_task (STOP or manual control cancels the lot).
    Checked first, as voice_gesture checks: never over a relax fold, and only if it fits at the perch."""
    name = b.names[0]; verb = gestures.VERB[name]
    def no(text): S.gesture_last = text; return text, False
    why = gesture_check()
    if why: return no(f"didn't {verb}: {why}")
    mine = life_owns()                  # his own settle coming down onto the desk gives way
    if S.voice_task and not S.voice_task.done() and not mine: return no(f"didn't {verb}: busy")
    if not mine and max(abs(S.tgt[i] - S.cur[i]) for i in range(5)) > 1.0: return no(f"didn't {verb}: the arm is still moving")
    (steps, _, why), _ = plan_gesture(name, perch_servos() + [S.tgt[5]], b.size, b.frames)
    if steps is None: return no(f"no room to {verb} at the perch ({why})")
    voice_cancel()                      # (his own settle is held where it is)
    S.voice_undo.clear()                # "undo" must not jump back down, or to a pose from before
    S.voice_task = S.rise_task = asyncio.create_task(life_rise_then(b))
    S.gesture_last = f"getting up to {verb}"
    return S.gesture_last, True

class Outcome(typing.NamedTuple):
    """What a task that Appy may be waiting on reports as its result (appy_watch uses it for "done")."""
    text: str
    ok: bool

async def life_rise_then(b):
    """Get up, then react; ends when the reaction has (not when it starts), with its Outcome."""
    try:
        if not await rise():
            log("Voice: stopped getting up, so no reaction", "warn"); return Outcome("stopped getting up, so no reaction", False)
        r, ok = await voice_gesture(b.names[0], spoken=True, size=b.size, tempo=b.tempo, frames=b.frames)
        log(f"Voice: got up and {r}" if ok else f"Voice: got up, but {r}", "ok" if ok else "warn")
        if not ok: return Outcome(f"got up, but {r}", False)
        g = S.voice_task
        if S.life_task is asyncio.current_task(): S.life_task = g       # Appy's own order: its gesture is watched too
        if g is not None and g is not asyncio.current_task(): await asyncio.wait([g])
        if g is not None and g.cancelled() or not S.live:
            return Outcome(f"got up, but was stopped before he could {gestures.VERB[b.names[0]]}", False)
        return Outcome(f"got up and {r}", True)
    except asyncio.CancelledError:
        log("Voice: cancelled while getting up - the arm holds where it is", "warn"); raise

GESTURE_SPEED_MAX = 180.0               # the top of Hearing.set's gesture_speed range: his mood never pushes past it

def gesture_check():
    """Why no gesture can move the arm now, or ''."""
    if HEAR is not None and not HEAR.s["personality"]: return "personality is off"
    if not S.live: return "Live is off"
    if S.pick_task and not S.pick_task.done(): return "a pick is running"
    # A limp arm joint: a gesture would wake only the ones it moves and wag them on a limp arm.
    if S.limp & 0x0F: return "the arm is relaxed (Start pose or Wake all first)"
    return ""

def plan_gesture(name, home, size=1.0, frames=None):
    tip = fk(home, S.cfg)[0][-1]
    floor = (V.table_z(tip[0], tip[1]) if V is not None else 5.0) + gestures.FLOOR_MM
    size = (HEAR.s["gesture_size"] if HEAR is not None else 1.0) * size
    clap = HEAR.s["dance_clap"] if HEAR is not None else True
    return gestures.plan(name, home, S.cfg["joints"], lambda s: fk(s, S.cfg)[0][-1][2], floor,
                         size=size, clap=clap, frames=frames), size

async def voice_gesture(name, spoken=False, size=1.0, tempo=1.0, frames=None, by_life=False):
    """Plan one gesture and start it as the voice task. Returns (what happened, ok). Everything is
    checked and planned first: what is running is cancelled only if the new gesture will really move.
    A spoken one never interrupts a relax fold (the Try buttons, being manual control, do)."""
    verb = gestures.VERB[name]
    def no(text): S.gesture_last = text; return text, False
    why = gesture_check()
    if why: return no(f"didn't {verb}: {why}")
    # His own rise, settle or ease-back gives way to what he is told: planned from where the arm is now,
    # and frozen there only if the gesture fits (otherwise his move carries on).
    over_life = life_owns() and not S.gesture and S.voice_task is not asyncio.current_task()
    if spoken and S.voice_task and not S.voice_task.done() and not S.gesture and S.voice_task is not asyncio.current_task() \
            and not over_life:
        return no(f"didn't {verb}: busy relaxing")
    # Planned from the target, so the arm must be there: the rest of an unfinished move would run at
    # gesture speed along a path nobody checked. Mid-gesture is fine: it hands over its start pose.
    if not S.gesture and not over_life and max(abs(S.tgt[i] - S.cur[i]) for i in range(5)) > 1.0:
        return no(f"didn't {verb}: the arm is still moving")
    home = list(S.gesture_home) if S.gesture and S.gesture_home else list(S.cur) if over_life else list(S.tgt)   # so both end where the first began
    (steps, scale, why), size = plan_gesture(name, home, size, frames)
    if steps is None: return no(f"no room to {verb} here ({why})")
    voice_cancel()                      # (his own move is held where it is: the gesture was planned from there)
    S.gesture_speed = min(GESTURE_SPEED_MAX, (HEAR.s["gesture_speed"] if HEAR is not None else 120.0) * gestures.TEMPO.get(name, 1.0) * tempo)
    # Wake what this gesture moves of roll and gripper (they hold nothing up, and a start pose after a
    # relax never moves them), nothing else; the 360 gripper braked first, so it can't wake up driving.
    used = {i for _, t in steps for i in (4,) if abs(t[i] - home[i]) > 1e-6} | ({5} if steps[0][1][5] is not None else set())
    wake = S.limp & sum(1 << i for i in used)
    if wake:
        if wake & 0x20: S.tgt[5] = S.cur[5] = 90.0
        S.limp &= ~wake
        ser_write(f"R {S.limp}\n".encode())
    S.voice_task = asyncio.create_task(run_gesture(steps, home, by_life))
    if by_life: life_sound(name)        # his own: nothing else beeps for it
    S.gesture_last = gestures.DONE[name] + ("" if scale >= size - 1e-6 else f" (at {round(100 * scale / size)}%: {why or 'tight here'})")
    return S.gesture_last, True

async def run_gesture(steps, home, by_life=False):
    token = object(); S.gesture, S.gesture_home, S.life_move = token, list(home), by_life
    grips = any(t[5] is not None for _, t in steps)
    try:
        for secs, tgt in steps:
            S.tgt[:5] = tgt[:5]
            if tgt[5] is not None: S.tgt[5] = tgt[5]
            t0 = time.time()    # the seconds are a minimum: wait for the keyframe to arrive too (capped)
            while True:
                await asyncio.sleep(0.02)
                if not S.live:      # Live off or the serial link lost: stop here, never queue the rest
                    S.gesture_last = "stopped: Live went off"; return
                el = time.time() - t0
                if el >= secs and (max(abs(S.tgt[i] - S.cur[i]) for i in range(5)) < 1.0 or el > 3 * secs + 0.5): break
    finally:
        # The dead-man rule for the 360 gripper, however this ends: braked, like pick_seq. Cancelled
        # (STOP, another command), the arm stays where it is; finished, the last keyframe was home.
        if grips: S.tgt[5] = S.cur[5] = 90.0
        if S.gesture is token: S.gesture, S.gesture_home, S.life_move = None, None, False

async def voice_clip(req):
    try: b = HEAR.clip_wav(int(req.query.get("id", ""))) if HEAR is not None else None
    except ValueError: b = None
    return web.Response(body=b, content_type="audio/wav", headers=NOCACHE) if b else web.Response(status=404)

def client_gone(c):
    S.clients.discard(c)
    if not S.clients:
        S.unlock = False; S.creep = None; push_limits(); follow_off("no browser connected")
        voice_cancel()                             # his own move (or a spoken rise) stops where it is, and stays there
        S.voice_ptt = 0.0
        if HEAR is not None: HEAR.ptt(False)

async def ws_handler(req):
    ws = web.WebSocketResponse(); await ws.prepare(req); S.clients.add(ws)
    await ws.send_json({"type": "hello"})   # the log replay follows: the page drops what it already shows
    await ws.send_json({"type": "cfg", "cfg": S.cfg}); await ws.send_json(tool_from_tgt())
    for e in list(LOGQ): await ws.send_json(e)
    for e in voice_replay(): await ws.send_json(e)
    async for msg in ws:
        if msg.type == WSMsgType.TEXT:
            try: await handle(ws, json.loads(msg.data))
            except Exception as e: log(f"bad message {msg.data[:80]}: {e}", "err")
    client_gone(ws)
    return ws

# ---------- HTTP long-poll transport ----------
# For browsers without WebSocket (e.g. the Android 4.2 WebView on a Galaxy Tab 3 Lite). A poll
# client sits in S.clients next to the websockets, so broadcast() and handle() treat both alike.
POLL_WAIT, POLL_TIMEOUT = 5.0, 12.0
POLL = {}

class PollClient:
    def __init__(self):
        self.q = collections.deque(maxlen=1000); self.ev = asyncio.Event(); self.seen = time.time(); self.last = {}
    def push(self, msg):
        t = msg.get("type")
        if t in ("state", "vision", "voice"):   # snapshots: a slow client only needs the newest, changed one
            snap = json.dumps(msg, default=str)   # a string: msg may hold lists that are later mutated in place
            if self.last.get(t) == snap: return   # unchanged: the long poll keeps waiting, nothing to re-render
            self.last[t] = snap
            for old in [m for m in self.q if m.get("type") == t]: self.q.remove(old)
        self.q.append(msg); self.ev.set()
    async def send_json(self, msg): self.push(msg)

def poll_client(req):
    cid = req.query.get("id", "")[:40]
    c = POLL.get(cid)
    if c is None:
        c = POLL[cid] = PollClient(); S.clients.add(c)
        c.push({"type": "hello"}); c.push({"type": "cfg", "cfg": S.cfg}); c.push(tool_from_tgt())
        for e in list(LOGQ): c.push(e)
        for e in voice_replay(): c.push(e)
    c.seen = time.time()
    return c

async def poll_handler(req):
    c = poll_client(req)
    if not c.q:
        c.ev.clear()
        try: await asyncio.wait_for(c.ev.wait(), POLL_WAIT)
        except asyncio.TimeoutError: pass
    out = list(c.q); c.q.clear(); c.seen = time.time()
    return web.json_response(out, headers={"Cache-Control": "no-store"})

async def send_handler(req):
    c = poll_client(req); body = await req.text()
    try: msgs = json.loads(body)
    except ValueError: return web.Response(status=400, text="bad json")
    for m in (msgs if isinstance(msgs, list) else [msgs]):
        try: await handle(c, m)
        except Exception as e: log(f"bad message {json.dumps(m)[:80]}: {e}", "err")
    return web.json_response({"ok": True}, headers={"Cache-Control": "no-store"})

def reap_polls():
    now = time.time()
    for cid, c in list(POLL.items()):
        if now - c.seen > POLL_TIMEOUT: del POLL[cid]; client_gone(c)

NOCACHE = {"Cache-Control": "no-cache"}   # a kiosk browser that is never restarted would otherwise keep stale UI code

async def index(req):
    html = (HERE / "index.html").read_text(encoding="utf-8")
    html = html.replace("</body>", '<script src="/cam_panel.js"></script><script src="/voice_panel.js"></script></body>')
    return web.Response(text=html, content_type="text/html", headers=NOCACHE)

async def video(req):
    resp = web.StreamResponse(headers={"Content-Type": "multipart/x-mixed-replace; boundary=frame", "Cache-Control": "no-cache"})
    await resp.prepare(req); last = -1
    try:
        while V is not None:
            if V.jpg is not None and V.seq != last:
                last = V.seq; jpg = V.jpg
                await resp.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n" % len(jpg) + jpg + b"\r\n")
            await asyncio.sleep(0.03)
    except Exception:
        pass
    return resp

async def frame(req):
    # single JPEG, for browsers that cannot show the multipart MJPEG stream in an <img>
    # ?w=640&h=360 asks for a downscaled, lower-quality copy (the tablet shows the feed at exactly that size)
    # ?raw=1 is the camera frame without the drawings, 640 wide (Appy's presence: is Tudor at the bench?)
    # ?raw=1&full=1 is the same at the camera's full size, quality 92 (Appy reads the whiteboard from it)
    if req.query.get("raw") == "1":
        full = req.query.get("full") == "1"
        raw = None if V is None else V.full_jpg() if full else V.raw_jpg()
        if raw is None: return web.Response(status=503, text="no frame")
        return web.Response(body=raw, content_type="image/jpeg", headers={"Cache-Control": "no-store"})
    if V is None or V.jpg is None: return web.Response(status=503, text="no frame")
    jpg = V.jpg
    try: w, h = int(req.query.get("w", 0)), int(req.query.get("h", 0))
    except ValueError: w = h = 0
    if 80 <= w <= 1920 and 60 <= h <= 1080: jpg = V.small_jpg(w, h) or jpg
    return web.Response(body=jpg, content_type="image/jpeg", headers={"Cache-Control": "no-store"})

async def vocab(req):
    # word list for the in-app detect keyboard; editable as "vocab" in vision.json
    return web.json_response({"vocab": V.vocab if V is not None else []}, headers=NOCACHE)

# "S a0 .. a5 E0|E1" from the firmware, newline-terminated (a cut-off line must not parse as a short angle)
STATE_RE = re.compile(rb"S (-?\d+(?:\.\d+)?) (-?\d+(?:\.\d+)?) (-?\d+(?:\.\d+)?) (-?\d+(?:\.\d+)?) "
                      rb"(-?\d+(?:\.\d+)?) (-?\d+(?:\.\d+)?)(?: E([01]))?\r?\n")
HANDSHAKE_S = 10.0   # how long a freshly opened port gets to answer GET (it resets the ESP32, which then boots)
CAPS_RE = re.compile(rb"(?:^|\n)K((?: [a-z]+)*)\r?\n")   # the answer to CAPS, a line of its own: "K tone" = a speaker
CAPS_S = 0.6         # firmware older than CAPS doesn't answer it: wait this long, then assume nothing

def parse_state(buf):
    """The last complete state reply anywhere in buf, as (pose, engaged), or None.
    Anything around it (boot banner, watchdog lines, junk on a just-opened port) is skipped."""
    m = None
    for m in STATE_RE.finditer(buf): pass
    if m is None: return None
    return [float(g) for g in m.groups()[:6]], m.group(7) == b"1"

def resolves(host, wait=6.0):
    """True when the name resolves within `wait` s. mDNS names that don't exist can take a while
    to fail, and getaddrinfo can't be given a timeout, so it runs in a thread."""
    found = []
    def look():
        try: socket.getaddrinfo(host, WIFI_PORT, type=socket.SOCK_STREAM); found.append(True)
        except OSError: pass
    t = threading.Thread(target=look, daemon=True); t.start(); t.join(wait)
    return bool(found)

def connect_serial(port, wait=HANDSHAKE_S):
    """Open the port and wait until the firmware answers GET. Returns (ser, pose), or (None, None)
    when it never answers: the caller then treats the link as lost and retries, rather than driving
    an arm it can't hear on a guessed pose.
    No fixed sleep: opening the port resets the ESP32, and for the first seconds the line can carry
    megabytes of junk with the reply buried in it, so GET is resent and everything read is searched.
    Over WiFi (socket://) connecting resets nothing, so the reply comes at once, and the arm may
    still be engaged from before: the reply says so. (Over USB too, with firmware that holds the
    servos through a restart: see pca_resume in src/main.c.)"""
    ser = open_link(port)
    t0 = time.time(); buf = b""; next_get = t0 + 0.3
    while time.time() - t0 < wait:
        if time.time() >= next_get:
            ser.write(b"GET\n"); next_get = time.time() + 0.5
        buf = (buf + ser.read(4096))[-4096:]
        st = parse_state(buf)
        if st:
            S.engaged = st[1]
            try:
                S.arm_caps = read_caps(ser)
                S.arm_boot = read_boot(ser) if "boot" in S.arm_caps else None
            except Exception:                   # the link died between GET and CAPS: don't leave it open
                try: ser.close()
                except Exception: pass
                raise
            S.last_write = time.time()          # CAPS or BOOT was the last write
            start_reader(ser)
            return ser, st[0]
    try: ser.close()
    except Exception: pass
    return None, None

BOOT_RE = re.compile(rb"(?:^|\n)B ([a-z]+) (\d+) (held|limp)\r?\n")

def read_boot(ser, wait=CAPS_S):
    """Why the arm last started, how long ago, and whether it kept holding the servos through it:
    (reason, seconds, held), or None if it doesn't answer."""
    ser.write(b"BOOT\n"); t0 = time.time(); buf = b""
    while time.time() - t0 < wait:
        buf = (buf + ser.read(4096))[-4096:]
        m = BOOT_RE.search(buf)
        if m: return m.group(1).decode(), int(m.group(2)), m.group(3) == b"held"
    return None

def read_caps(ser, wait=CAPS_S):
    """Ask the firmware what it can do beyond the basics. Old firmware ignores CAPS: an empty set."""
    ser.write(b"CAPS\n"); t0 = time.time(); buf = b""
    while time.time() - t0 < wait:
        buf = (buf + ser.read(4096))[-4096:]
        m = CAPS_RE.search(buf)
        if m: return set(m.group(1).decode().split())
    return set()

def start_reader(ser):
    """Keep reading the port for as long as it is open. Nothing else reads it after the handshake;
    this keeps the input from backing up, and puts anything that isn't a state reply (a firmware
    watchdog report, a reset banner) in the log, at most once a minute.
    It has to stay cheap: some USB-serial adapters re-deliver the last bytes they got over and over,
    hundreds of KB/s (far more than 115200 baud can carry), so between log lines a chunk is dropped
    unread."""
    def run():
        last = 0.0
        while True:
            try: chunk = ser.read(65536)
            except Exception as e:              # unplugged, or the arm hung up: check_link gives it up
                S.hung_up = (ser, e); return
            if not chunk or time.time() - last < 60: continue
            for ln in chunk.split(b"\n")[1:-1]:  # whole lines only: the ends may be cut
                txt = ln.decode(errors="replace").strip()
                if len(txt) > 3 and not txt.startswith("S ") and not txt.startswith("K ") and not txt.startswith("E0") and not txt.startswith("E1"):
                    last = time.time()
                    log(f"ESP32 says: {txt[:160]}" + (" - reflash the firmware (./flash.sh)" if "task_wdt" in txt else ""), "warn")
                    break
    threading.Thread(target=run, name="serial-reader", daemon=True).start()

# ---------------- Appy: the desk assistant drives the arm (docs/APPY.md) ----------------
# Appy is a voice, not a page: it talks plain HTTP here and is never one of S.clients, so "a page
# with a STOP button is open" stays true only when one really is. What Appy asks goes through the
# same voice layer as DUMMY's own ear (the matcher, voice_act and all its checks), with two rules
# of its own: with Live off only questions and stop are taken (Tudor switching Live off locks Appy
# out), and the only thing that turns Live on is /appy/wake. appy_link.py keeps the bookkeeping.
APPY_POLL_MAX_S = 5.0
APPY_HOSTS = ("127.0.0.1", "::1")      # Appy runs on this computer; the tablet has the page, not this
_APPY_BG = set()
# async (text, intent, match) -> (result, ok) or None: a phrase from Appy that isn't a command, with an
# intent other than "tudor_asked" ("appy_tease", "appy_praise", "appy_about", ...). None: answered as before.
# Set at boot to life_appy_said when life is on (voice_boot), as APPY_ON_PRESENCE to life_presence.
APPY_ON_UNMATCHED = None
# async (body) -> None: where Tudor is, from Appy's cameras (POST /appy/presence). None: only stored.
APPY_ON_PRESENCE = None
APPY_TALK_INTENTS = ("appy_tease", "appy_praise", "appy_about")   # Appy's own words about DUMMY: never orders
APPY_OWN_CMDS = tuple(GESTURE_FOR) + ("trick",)   # Appy's own orders: the spoken reactions (gestures) only

def appy_bg(coro):
    t = asyncio.ensure_future(coro); _APPY_BG.add(t); t.add_done_callback(_APPY_BG.discard); return t

def appy_live_tick():
    """Live switching (by hand, by Appy's wake, or a lost link) is news for Appy: it may drive only while on."""
    if APPY.live_was is not None and S.live != APPY.live_was:
        if not S.live: APPY.interrupted("Live went off before it finished")
        why = {"why": S.live_off_why} if not S.live and S.live_off_why else {}
        APPY.push("live", on=S.live, **why)    # why="link_lost": the arm's link took it down (never turned back on)
    APPY.live_was = S.live; S.live_off_why = None

def arm_link():
    """How the arm is linked now: "sim" (--sim: no port at all), None while a real arm's link is lost,
    else "wifi" for a socket:// URL (armlink.open_link logs in over TCP) and "usb" for a serial device
    (the ESP32's USB cable): the same "://" test open_link and link_heartbeat go by."""
    if S.port is None: return "sim"
    if S.ser is None: return None
    return "wifi" if "://" in S.port else "usb"     # any URL-style port is WiFi: only --wifi (or auto-detect's wifi_url) makes one

def appy_arm_tick():
    """The arm's link changing (lost, back, USB <-> WiFi) is news for Appy: an "arm" event, so it reads
    /appy/state again (arm, arm_link, arm_up_s). The control loop's first look at it says nothing."""
    now = arm_link()
    if APPY.arm_was is not appy_link.UNSEEN and now != APPY.arm_was: APPY.push("arm", link=now)
    APPY.arm_was = now

def appy_state():
    # His own moves (life) are neither busy nor moving for Appy: anything Appy asks cuts them short at
    # once, so there is nothing to wait for. own_move says one is running.
    own = life_owns()
    busy = bool((S.pick_task and not S.pick_task.done()) or (S.voice_task and not S.voice_task.done() and not own))
    try: pose = life_pose()
    except Exception: pose = "unknown"
    link = arm_link()
    return {"live": S.live, "awake": not (S.limp & 0x0F) and not link_down(), "limp": (S.limp & 0x0F) == 0x0F,
            "arm": "sim" if S.port is None else "up" if S.ser else "lost",
            "page_open": bool(S.clients), "busy": busy, "follow": S.follow,
            "moving": not own and max(abs(S.tgt[i] - S.cur[i]) for i in range(5)) > 1.0,
            "life_mode": life_mode(), "pose": pose, "own_move": own, "life_chatty": life_chatty(),
            "held": (S.held["name"] or "something") if S.held else None,
            "voice_mode": HEAR.s["mode"] if HEAR is not None else "unavailable",
            "appy_mode": APPY.mode, "seq": APPY.seq, "boot": APPY.boot,
            "uptime_s": int(time.monotonic() - STARTED), "arm_link": link,
            "arm_up_s": int(time.monotonic() - S.up_at) if link in ("usb", "wifi") and S.up_at is not None else None,
            "talk_intents": list(APPY_TALK_INTENTS),
            "follow_up": True,          # /appy/say knows follow_up
            "debug": S.debug_timing}   # the page's debug "No limits" (Appy can't set it)     # Appy's words he takes as talk, never as orders

def _appy_json(d, status=200): return web.json_response(d, status=status, headers={"Cache-Control": "no-store"})

def _appy_local(req): return req.remote in APPY_HOSTS

async def _appy_body(req):
    try: b = await req.json()
    except ValueError: b = None
    return b if isinstance(b, dict) else {}

async def appy_watch(jid, ev, tasks, before_pick):
    """Wait for what an Appy command started (a gesture, a relax, a spoken pick and the pick it starts),
    then report how it went as a "done" event."""
    await asyncio.wait(tasks)
    more = [S.pick_task] if S.pick_task is not None and S.pick_task is not before_pick and S.pick_task not in tasks else []
    if more: await asyncio.wait(more)
    line, lvl = APPY.outcome(jid)
    cancelled = any(t.cancelled() for t in tasks + more)
    raised = next((t.exception() for t in tasks + more if t.done() and not t.cancelled() and t.exception() is not None), None)
    out = next((t.result() for t in tasks if t.done() and not t.cancelled() and t.exception() is None
                and isinstance(t.result(), Outcome)), None)      # a rise then a reaction says how it ended
    ok = not cancelled and raised is None and ev.get("ok", True) and lvl != "err" and (out is None or out.ok)
    cmd = ev.get("cmd")
    if cmd in ("pick", "bring"): ok = ok and S.held is not None
    if cmd in ("put_down", "put_back"): ok = ok and S.held is None
    if cmd == "relax": ok = ok and (S.limp & 0x0F) == 0x0F
    text = "stopped before it finished" if cancelled else f"failed: {type(raised).__name__}: {raised}" if raised is not None \
        else out.text if out else line or ev.get("result") or S.gesture_last
    APPY.finish(jid, ok, text, held=(S.held["name"] or "something") if S.held else None)

async def appy_say(req):
    """POST {text, need_wake, intent, follow_up}: a phrase for DUMMY, as Tudor would say it ("pick up the pliers",
    "up 3 cm"). need_wake: Appy's mic heard it in focus mode, so it counts only if it names DUMMY.
    follow_up: said without his name soon after a line to him, so only what his own no-name window takes counts,
    and only within AGAIN_S of a step (a stop always).
    Answers at once; a command that takes a while ("pending") reports with a "done" event."""
    if not _appy_local(req): return _appy_json({"ok": False, "result": "Appy only, from this computer"}, 403)
    b = await _appy_body(req)
    text = str(b.get("text", ""))[:300]; need_wake = bool(b.get("need_wake")); follow_up = bool(b.get("follow_up"))
    intent = b.get("intent")
    if intent is not None and not isinstance(intent, str):      # (0 or false: not something Appy meant, nor Tudor)
        return _appy_json({"ok": False, "kind": "error", "id": None, "pending": False, "result": "intent must be a string"}, 400)
    intent = (intent or "tudor_asked")[:40]                     # none, null or "": Tudor's request relayed
    reply_to = b.get("reply_to")                                # the seq of his report this answers (a rally)
    if isinstance(reply_to, bool) or not isinstance(reply_to, int): reply_to = None   # anything else: a fresh line
    try: (text + intent).encode("utf-8")
    except UnicodeEncodeError:                                  # a lone surrogate: turned away before anything starts
        return _appy_json({"ok": False, "kind": "error", "id": None, "pending": False, "result": "text and intent must be valid Unicode"}, 400)
    if HEAR is None: return _appy_json({"ok": False, "kind": "error", "result": "DUMMY's voice module didn't load"})
    m = HEAR.matcher.match(text, need_wake=need_wake)
    base = {"kind": m["kind"], "cmd": m.get("cmd"), "id": None, "pending": False}
    if follow_up and m.get("cmd") not in AFTER_STEP:            # maybe talk that wasn't for him: he does nothing at all
        return _appy_json({**base, "ok": False, "result": "not without his name: only steps, again, undo, slower, faster and stop"})
    undoes = m.get("cmd") == "undo" and time.monotonic() - S.voice_undo_at <= AGAIN_S     # "point down" ... "undo"
    if follow_up and m["cmd"] != "stop" and not step_recent() and not undoes:  # "Right." after a wave isn't "go right"
        return _appy_json({**base, "ok": False, "result": "not without his name: no step just now to go on from"})
    if m["kind"] == "command" and m.get("cmd") != "stop" and (
            intent != "tudor_asked" and (intent != "appy_own" or m.get("cmd") not in APPY_OWN_CMDS)):
        # a dig or a compliment is talk, never an order ("he could pick up the pliers if he weren't
        # such a puppy"); Appy's own orders are gestures only, never a pick, a carry or a move. Fail-closed:
        # an intent it doesn't know (a typo, a newer Appy) is talk too, never Tudor's order
        m = {**m, "kind": "unknown", "cmd": None, "refused_cmd": m.get("cmd")}
    if m["kind"] != "command" and intent != "tudor_asked" and APPY_ON_UNMATCHED is not None:
        # not a command, but Appy meant something by it (a tease, praise): DUMMY's personality answers
        r = await APPY_ON_UNMATCHED(text, intent, {**m, "reply_to": reply_to})
        if r is not None: return _appy_json({**base, "ok": bool(r[1]), "result": r[0]})
    if m.get("refused_cmd"):
        return _appy_json({**base, "ok": False, "result": "not an order: Appy's own words"
                           + (" (Appy may only ask for gestures)" if intent == "appy_own" else "")})
    if need_wake and intent == "tudor_asked" and (m["kind"] == "wake" or m["kind"] == "unknown" and m["words"] <= 4):
        r, ok = await name_reaction({"kind": m["kind"], "source": "appy"})     # just his name, or a short miss after it
        return _appy_json({**base, "ok": ok and not HEAR.s["dry_run"], "result": r})
    if m["kind"] != "command":
        why = {"nowake": "not for DUMMY (his name wasn't said)", "wake": "only his name", "empty": "nothing to do"}.get(
            m["kind"], "DUMMY doesn't know that command" + (f" ({m['hint']})" if m.get("hint") else ""))
        return _appy_json({**base, "ok": False, "result": why})
    cmd, arg = m["cmd"], m.get("arg")
    if (need_wake or follow_up) and APPY.duplicate(cmd, arg, "appy"):
        return _appy_json({**base, "ok": False, "result": "already done: both ears heard it"})
    if cmd != "stop" and not S.live and "q" not in VOICE_DO.get(cmd, (None, ""))[1]:
        return _appy_json({**base, "ok": False, "result": "refused: Live is off"})
    from hearing import said
    jid = APPY.new_job(cmd)
    ev = {"id": f"appy-{jid}", "t": time.strftime("%H:%M:%S"), "source": "appy", "text": text, "intent": intent,
          "gen": HEAR.gen, **m, "say": said(m)}
    before_pick, before_voice = S.pick_task, S.voice_task
    result, ok = await voice_act(cmd, ev["say"], arg, ev)
    if ok and HEAR.s["dry_run"] and str(result).startswith("dry run"):
        result, ok = "not done: DUMMY's voice is in dry run (his voice settings)", False
    ev["result"], ev["ok"] = result, ok
    snd = REACTION_SOUND.get(cmd) if HEAR.s["personality"] else None
    HEAR.sound(snd or ("ok" if ok else "no"))      # DUMMY beeps: he heard Appy
    log(f'Appy: "{text}" -> {ev["say"]}: {result}', "info")
    VOICEQ.append(ev); await broadcast({"type": "voice_heard", "ev": ev})
    started = [t for t in (S.voice_task if S.voice_task is not before_voice else None,
                           S.pick_task if S.pick_task is not before_pick else None) if t is not None and not t.done()]
    moving = ok and not started and max(abs(S.tgt[i] - S.cur[i]) for i in range(6)) > 0.8
    if ok and started: appy_bg(appy_watch(jid, ev, started, before_pick))
    elif moving: appy_bg(appy_arrive(jid, result))          # a step: done once the arm is there
    else: APPY.finish(jid, ok, result)
    return _appy_json({**base, "id": jid, "ok": ok, "result": result, "pending": bool(ok and (started or moving))})

async def appy_arrive(jid, result):
    """A step Appy asked for is done when the arm has got there (so the next one starts from there)."""
    arrived = await settle(15.0)
    APPY.finish(jid, arrived, result if arrived else f"{result}, but it {'stopped: Live went off' if not S.live else 'did not get there'}")

async def appy_wake_seq(jid):
    """After Live went on: to the perch (Calibrate > Set perch here; the start pose if none is saved),
    then the wake-up stretch. STOP, Live off or the arm's link going cut it short."""
    lost = "the arm link was lost while waking up"
    try:
        if "perch" in S.cfg:
            where = "his perch"
            S.tgt[:5] = perch_servos(); S.tgt[5] = S.cur[5] = 90.0     # the gripper braked, as "home" does
            S.tool = tool_from_tgt(); await broadcast(S.tool)
        else:
            where = "the start pose"
            await handle(VOICE, {"type": "home"})
        if not await settle(25.0) or link_down():
            APPY.finish(jid, False, lost if link_down() else f"Live went off on the way to {where}" if not S.live
                        else f"didn't reach {where}"); return
        r, ok = await voice_gesture("wake")
        if ok and S.voice_task is not None: await asyncio.wait([S.voice_task])
        if link_down(): APPY.finish(jid, False, lost); return
        APPY.finish(jid, S.live, f"awake, at {where}" + (f", {S.gesture_last}" if ok else f" ({r})")
                    if S.live else "Live went off while waking up")
    except asyncio.CancelledError:
        APPY.finish(jid, False, lost if link_down() else "stopped while waking up"); raise

async def appy_wake(req):
    """POST: Live on, every servo engaged where it is, then the start pose and a stretch. The one way
    Appy turns Live on, and only with a page (a STOP button) open, the arm connected, nothing held and,
    with Live on, the arm not where a person put it (he would be driven off it)."""
    if not _appy_local(req): return _appy_json({"ok": False, "result": "Appy only, from this computer"}, 403)
    def no(why): return _appy_json({"ok": False, "id": None, "pending": False, "result": why})
    if not S.clients: return no("refused: no page is open (open the DUMMY app first)")
    if link_down(): return no("refused: the arm isn't connected")
    if S.pick_task and not S.pick_task.done(): return no("busy: a pick is running")
    if S.held: return no(f"refused: holding {S.held['name'] or 'something'}")
    if S.live and S.life_placed and life_pose() == "other":
        return no("refused: someone put the arm where it is (turn Live off to hand him back)")
    jid = APPY.new_job("wake")
    voice_cancel()
    if not S.live: await handle(VOICE, {"type": "live", "on": True})
    else: await handle(VOICE, {"type": "relax", "mask": 0})      # Live was on: Wake all
    log("Appy: waking DUMMY up (Live on, start pose, a stretch)", "ok")
    S.voice_task = asyncio.create_task(appy_wake_seq(jid))
    return _appy_json({"ok": True, "id": jid, "pending": True, "result": "waking up"})

async def appy_sleep(req):
    """POST: park on the desk, then go limp (the spoken relax). Reported with a "done" event."""
    if not _appy_local(req): return _appy_json({"ok": False, "result": "Appy only, from this computer"}, 403)
    if not S.live: return _appy_json({"ok": False, "id": None, "pending": False, "result": "refused: Live is off"})
    if not S.clients: return _appy_json({"ok": False, "id": None, "pending": False, "result": "refused: no page is open"})
    if S.pick_task and not S.pick_task.done(): S.pick_task.cancel(); await asyncio.wait([S.pick_task], timeout=2.0)
    follow_off("Appy is putting DUMMY to bed", "info"); voice_cancel()
    jid = APPY.new_job("relax")
    ev = {"cmd": "relax", "ok": True, "result": ""}
    S.voice_task = asyncio.create_task(voice_relax(appy=True))
    appy_bg(appy_watch(jid, ev, [S.voice_task], S.pick_task))
    return _appy_json({"ok": True, "id": jid, "pending": True, "result": "parking on the desk, then relaxing"})

async def appy_stop(req):
    """POST: STOP, as the button. Always taken: no Live, page or anything else needed."""
    if not _appy_local(req): return _appy_json({"ok": False, "result": "Appy only, from this computer"}, 403)
    voice_cancel(); await handle(VOICE, {"type": "stop"})
    if HEAR is not None: HEAR.sound("ok")
    APPY.push("stopped", by="appy"); APPY.note("stopped", "appy")
    return _appy_json({"ok": True, "result": "stopped"})

async def appy_talking(req):
    """POST {on}: Appy started or stopped talking. Meanwhile (and ECHO_S after) DUMMY's ear ignores
    what it hears, a stop apart: it's Appy's voice."""
    if not _appy_local(req): return _appy_json({"ok": False, "result": "Appy only, from this computer"}, 403)
    APPY.talking(bool((await _appy_body(req)).get("on")))
    return _appy_json({"ok": True})

async def appy_presence(req):
    """POST {place, first_today, away_s, t}: where Tudor is, in Appy's place names (desk, workbench,
    doorway, corner, out, unknown), on every change, every arrival, and every 60 s. Stored for DUMMY's
    personality (APPY.presence()), then handed to APPY_ON_PRESENCE if set."""
    if not _appy_local(req): return _appy_json({"ok": False, "result": "Appy only, from this computer"}, 403)
    b = await _appy_body(req)
    if b.get("place") not in appy_link.PLACES:
        return _appy_json({"ok": False, "result": f"place must be one of {', '.join(appy_link.PLACES)}"}, 400)
    def num(v):                 # a finite float, or None (not a number, NaN, inf, or an integer too big for a float)
        try: v = float(v) if isinstance(v, (int, float)) else None
        except OverflowError: return None
        return v if v is not None and math.isfinite(v) else None
    t = num(b.get("t"))
    body = {"place": b["place"], "first_today": bool(b.get("first_today")), "away_s": num(b.get("away_s")),
            "t": time.time() if t is None else t}
    APPY.set_presence(body)
    if APPY_ON_PRESENCE is not None:
        try: await APPY_ON_PRESENCE(body)
        except Exception as e: log(f"Appy: the presence hook failed: {type(e).__name__}: {e}", "warn")
    return _appy_json({"ok": True})

async def appy_state_handler(req):
    if not _appy_local(req): return _appy_json({"ok": False, "result": "Appy only, from this computer"}, 403)
    return _appy_json(appy_state())

async def appy_events(req):
    """GET ?since=N&mode=banter|focus&wait=S&ear=1: the long poll. Each poll also says Appy is there, in
    which mode, and whether its mic array works (they decide what DUMMY's own ear does)."""
    if not _appy_local(req): return _appy_json({"ok": False, "result": "Appy only, from this computer"}, 403)
    q = req.query
    try: since = int(q.get("since", 0)); wait = max(0.0, min(float(q.get("wait", APPY_POLL_MAX_S)), APPY_POLL_MAX_S))
    except ValueError: return _appy_json({"ok": False, "result": "bad since/wait"}, 400)
    mode = q.get("mode", "")
    APPY.seen(mode, ear=q.get("ear") == "1")
    if since > APPY.seq: since = 0                 # DUMMY restarted since Appy last read: start over
    got = await APPY.wait(since, wait)
    APPY.seen(mode, ear=APPY.ear)                  # as the newest poll said, which may not be this one
    return _appy_json({"seq": APPY.seq, "boot": APPY.boot, "events": got})

def add_appy_routes(app):
    app.router.add_get("/appy/state", appy_state_handler)
    app.router.add_get("/appy/events", appy_events)
    app.router.add_post("/appy/say", appy_say)
    app.router.add_post("/appy/wake", appy_wake)
    app.router.add_post("/appy/sleep", appy_sleep)
    app.router.add_post("/appy/stop", appy_stop)
    app.router.add_post("/appy/talking", appy_talking)
    app.router.add_post("/appy/presence", appy_presence)


def main():
    global V
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", help="serial port, e.g. COM5 or /dev/ttyUSB0")
    ap.add_argument("--wifi", nargs="?", const=WIFI_HOST, metavar="HOST",
                    help=f"the arm over WiFi, default {WIFI_HOST} (set it up once with wifi_setup.py)")
    ap.add_argument("--sim", action="store_true", help="no arm hardware (camera still runs)")
    ap.add_argument("--http", type=int, default=8080)
    ap.add_argument("--camera", type=int, default=None,
                    help="camera index (default: 0 on Windows; on Linux, the first USB camera that isn't built in)")
    ap.add_argument("--no-camera", action="store_true")
    a = ap.parse_args()
    if not a.sim:
        if serial is None: raise SystemExit("pip install pyserial")
        port = wifi_url(a.wifi) if a.wifi else a.port
        if not port:
            ports = list(serial.tools.list_ports.comports())
            print("Serial ports:", [p.device for p in ports])
            hits = [p.device for p in ports if any(k in (p.description or "").upper() for k in ("CP210", "CH340", "USB", "UART"))]
            if hits: port = hits[0]
            elif resolves(WIFI_HOST): print(f"No ESP32 on USB; {WIFI_HOST} is on the network"); port = wifi_url(WIFI_HOST)
            else: raise SystemExit(f"No ESP32 found on USB, nor {WIFI_HOST} on WiFi. Use --port COMx, --wifi HOST or --sim")
        print("Connecting to", port); S.port = port
        try: S.ser, pose = connect_serial(port)
        except serial.SerialException as e:
            if "://" not in port:
                raise SystemExit(f"\nCannot open {port}: {e}\n-> Another program is probably using it (idf monitor, another server.py, serial monitor).\n   Close it, or unplug/replug the ESP32's USB, then try again.")
            S.ser, pose = None, None    # the arm off, or not on the network yet: keep trying, like a pulled cable
            print(f"WARNING: can't reach the arm at {port} ({e}) - retrying in the background (the arm shows as lost until it answers)")
        else:
            if S.ser is None: print(f"WARNING: {port} opened but the ESP32 didn't answer GET within {HANDSHAKE_S:.0f} s - retrying in the background (the arm shows as lost until it answers)")
        if S.ser is not None:
            S.up_at = time.monotonic(); S.cur = pose; S.tgt = list(pose); print("Arm reports pose:", pose); push_limits()
    if not a.no_camera:
        try:
            from vision import Vision, find_camera
            cam = a.camera
            if cam is None:
                cam = 0
                if sys.platform.startswith("linux"):
                    cam, name, why = find_camera()
                    if cam is None: print(f"Vision disabled: {why}. Plug in the arm's camera and restart.")
                    else: print(f"Camera {cam} ({name or 'unnamed'}): {why}. Override with --camera N")
            if cam is not None: V = Vision(HERE, cam, log); V.can_pick = can_pick
        except Exception as e:
            print("Vision disabled:", e)
    S.tool = tool_from_tgt()
    app = web.Application()
    app.router.add_get("/", index)
    app.router.add_get("/cam_panel.js", lambda r: web.FileResponse(HERE / "cam_panel.js", headers=NOCACHE))
    app.router.add_get("/video", video)
    app.router.add_get("/frame.jpg", frame)
    app.router.add_get("/vocab.json", vocab)
    app.router.add_get("/voice_panel.js", lambda r: web.FileResponse(HERE / "voice_panel.js", headers=NOCACHE))
    app.router.add_get("/voice_clip", voice_clip)
    app.router.add_get("/ws", ws_handler)
    app.router.add_get("/poll", poll_handler)
    app.router.add_post("/send", send_handler)
    add_appy_routes(app)
    async def start(app):
        app["loop"] = asyncio.create_task(control_loop())
        if S.port: app["rc"] = asyncio.create_task(reconnect_loop())
        if V is not None: V.start()
        voice_boot()
    async def stop(app):
        if HEAR is not None: HEAR.shutdown()
    app.on_startup.append(start); app.on_cleanup.append(stop)
    print(f"Open http://localhost:{a.http}")
    web.run_app(app, host="0.0.0.0", port=a.http, print=None)

if __name__ == "__main__":
    main()